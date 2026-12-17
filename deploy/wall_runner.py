#!/usr/bin/env python3
"""The wall runner: reads untrusted PDFs inside a sealed container (docs/HOSTILE_PDF_INTAKE_PLAN.md, the container wall).

Standalone on purpose: Python standard library only, one file, so it can run on the host (a systemd service, or a tiny container) without any of ReqBot's libraries.
It is the only thing that talks to Docker. The ReqBot app never gets the Docker socket; it only drops files in a spool folder:

    <spool>/incoming/<id>/   the app writes request.json and document.pdf here (renamed into place when complete)
    <spool>/work/<id>/       the runner moves a job here and runs the container on it
    <spool>/done/<id>/       result.json plus out/document.json and out/hidden_text.json; the app reads and deletes it

Everything in a job came from the side that might be compromised, so the runner trusts none of it: ids are checked against a fixed pattern, the PDF must be a plain file
of a bounded size, the request is read as a few bounded integers, and the Docker command is a fixed template with nothing from the request in it except numbers. The
container has no network, a read-only filesystem, no capabilities, no secrets, a memory/CPU/process cap, and runs as an unprivileged user. Only two named output files
come back, size-capped.

    python3 deploy/wall_runner.py --spool /var/lib/reqbot/wall --models /var/lib/reqbot/models --image reqbot:latest
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

PROTOCOL_VERSION = 1
ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
INPUT_NAME = "document.pdf"
REQUEST_NAME = "request.json"
RESULT_NAME = "result.json"
OUTPUT_NAMES = ("document.json", "hidden_text.json")
MAX_REQUEST_BYTES = 4096
MAX_STDERR_CHARS = 2000


@dataclass
class Config:
    spool: Path
    models: Path
    image: str = "reqbot:latest"
    memory: str = "8g"
    cpus: str = "4"
    pids: int = 512
    tmp_mb: int = 2048
    max_pdf_bytes: int = 100 * 1024 * 1024
    max_output_bytes: int = 300 * 1024 * 1024
    default_timeout: int = 3600
    max_timeout: int = 7200
    retention_seconds: int = 6 * 3600
    docker: str = "docker"


# --------------------------------------------------------------------------- the container command

def container_name(job_id: str) -> str:
    return f"reqbot-wall-{job_id}"


def build_command(cfg: Config, job_id: str, in_dir: Path, out_dir: Path, max_pages: Optional[int]) -> list[str]:
    """The one Docker command, a fixed template. Only the job id (pattern-checked), two folders the runner made, and integers vary."""
    if not ID_PATTERN.match(job_id):
        raise ValueError("bad job id")
    cmd = [
        cfg.docker, "run", "--rm", "--name", container_name(job_id),
        "--network", "none",
        "--read-only", "--tmpfs", f"/tmp:rw,noexec,nosuid,size={int(cfg.tmp_mb)}m",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", str(int(cfg.pids)),
        "--memory", cfg.memory, "--memory-swap", cfg.memory, "--cpus", cfg.cpus,
        "--user", "65534:65534",
        "-e", "HOME=/tmp", "-e", "HF_HOME=/tmp/hf", "-e", "HF_HUB_OFFLINE=1", "-e", "TRANSFORMERS_OFFLINE=1",
        "-e", "HF_HUB_DISABLE_TELEMETRY=1", "-e", "DO_NOT_TRACK=1", "-e", "DOCLING_ARTIFACTS_PATH=/models",
        "-v", f"{cfg.models}:/models:ro",
        "-v", f"{in_dir}:/in:ro",
        "-v", f"{out_dir}:/out:rw",
        "--entrypoint", "python", cfg.image,
        "-m", "pipeline.sealed_read", f"/in/{INPUT_NAME}", "/out/document.json",
    ]
    if max_pages:
        cmd += ["--max-pages", str(int(max_pages))]
    return cmd


# --------------------------------------------------------------------------- checking a job

def _plain_file_size(path: Path) -> Optional[int]:
    """Size of a regular file that is not a symbolic link, or None."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return st.st_size if stat.S_ISREG(st.st_mode) else None


def read_request(job_dir: Path) -> Optional[dict]:
    """The request as {max_pages, timeout}, or None if anything about it is wrong. Only bounded integers are accepted."""
    size = _plain_file_size(job_dir / REQUEST_NAME)
    if size is None or size > MAX_REQUEST_BYTES:
        return None
    try:
        data = json.loads((job_dir / REQUEST_NAME).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != PROTOCOL_VERSION:
            return None
        max_pages, timeout = data.get("max_pages"), data.get("timeout_seconds")
        if max_pages is not None and not (isinstance(max_pages, int) and not isinstance(max_pages, bool) and 1 <= max_pages <= 100000):
            return None
        if timeout is not None and not (isinstance(timeout, int) and not isinstance(timeout, bool) and 1 <= timeout <= 10 ** 6):
            return None
        return {"max_pages": max_pages, "timeout": timeout}
    except (OSError, ValueError):
        return None


def reject_reason(cfg: Config, job_dir: Path) -> Optional[str]:
    """Why a job cannot be run, in plain words, or None if it is acceptable."""
    entries = {p.name for p in job_dir.iterdir()} if job_dir.is_dir() and not job_dir.is_symlink() else None
    if entries is None or entries != {INPUT_NAME, REQUEST_NAME}:
        return "The job folder must contain exactly request.json and document.pdf."
    size = _plain_file_size(job_dir / INPUT_NAME)
    if size is None:
        return "document.pdf is not a plain file."
    if size > cfg.max_pdf_bytes:
        return f"document.pdf is over the {cfg.max_pdf_bytes // (1024 * 1024)} MB limit."
    if read_request(job_dir) is None:
        return "request.json is missing or invalid."
    return None


# --------------------------------------------------------------------------- running a job

def _tidy(text: str, limit: int = MAX_STDERR_CHARS) -> str:
    """Container output is hostile text: printable characters only, bounded."""
    return "".join(c if (c.isprintable() or c == "\n") else "?" for c in text)[-limit:]


def default_executor(cmd: list[str], timeout: float, kill: Callable[[], None]) -> tuple[int, str]:
    """Run the container; on timeout kill the container itself (killing the docker client alone would leave it running)."""
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace")
    try:
        _out, err = proc.communicate(timeout=timeout)
        return proc.returncode, err or ""
    except subprocess.TimeoutExpired:
        kill()
        proc.kill()
        proc.communicate()
        return 124, "The sealed reader ran too long and was stopped."


def _finish(cfg: Config, job_id: str, ok: bool, returncode: int, message: str, out_dir: Optional[Path]) -> None:
    """Publish the result: done/<id>/result.json, plus only the two named output files, size-capped, regular files only."""
    done = cfg.spool / "done" / job_id
    tmp = cfg.spool / "done" / f".{job_id}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "out").mkdir(parents=True)
    if out_dir is not None:
        for name in OUTPUT_NAMES:
            size = _plain_file_size(out_dir / name)
            if size is not None and size <= cfg.max_output_bytes:
                shutil.copyfile(out_dir / name, tmp / "out" / name)
    (tmp / RESULT_NAME).write_text(json.dumps({"version": PROTOCOL_VERSION, "ok": ok, "returncode": returncode, "stderr_tail": _tidy(message)}), encoding="utf-8")
    shutil.rmtree(done, ignore_errors=True)
    os.rename(tmp, done)


def run_job(cfg: Config, job_id: str, executor: Callable = default_executor) -> None:
    incoming = cfg.spool / "incoming" / job_id
    work = cfg.spool / "work" / job_id
    work.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(incoming, work)                       # claim it; atomic, so two runners never take the same job
    except OSError:
        return
    try:
        reason = reject_reason(cfg, work)
        if reason:
            _finish(cfg, job_id, False, 2, reason, None)
            return
        request = read_request(work)
        in_dir, out_dir = work / "in", work / "out"
        in_dir.mkdir()
        out_dir.mkdir()
        os.rename(work / INPUT_NAME, in_dir / INPUT_NAME)
        os.chmod(in_dir, 0o755)
        os.chmod(in_dir / INPUT_NAME, 0o644)
        os.chmod(out_dir, 0o777)                         # the container's unprivileged user writes here, and only here
        timeout = min(request["timeout"] or cfg.default_timeout, cfg.max_timeout)
        cmd = build_command(cfg, job_id, in_dir, out_dir, request["max_pages"])
        kill = lambda: subprocess.run([cfg.docker, "kill", container_name(job_id)], capture_output=True, timeout=30)   # noqa: E731
        rc, err = executor(cmd, timeout + 30, kill)
        ok = rc == 0 and _plain_file_size(out_dir / "document.json") is not None
        _finish(cfg, job_id, ok, rc, err if not ok else "", out_dir if ok else None)
    except Exception as e:                               # a runner that dies on one bad job would starve every later one
        try:
            _finish(cfg, job_id, False, 1, f"The runner could not run this job ({type(e).__name__}).", None)
        except Exception:
            pass
    finally:
        shutil.rmtree(work, ignore_errors=True)


def collect_garbage(cfg: Config, now: Optional[float] = None) -> int:
    """Remove folders older than the retention time (abandoned uploads, results nobody collected). Returns how many."""
    now = now or time.time()
    removed = 0
    for sub in ("incoming", "work", "done"):
        base = cfg.spool / sub
        if not base.is_dir():
            continue
        for p in base.iterdir():
            try:
                if now - p.lstat().st_mtime > cfg.retention_seconds:
                    shutil.rmtree(p, ignore_errors=True) if p.is_dir() and not p.is_symlink() else p.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                continue
    return removed


def pending_jobs(cfg: Config) -> list[str]:
    base = cfg.spool / "incoming"
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if ID_PATTERN.match(p.name) and p.is_dir() and not p.is_symlink())


def serve(cfg: Config, interval: float = 1.0, once: bool = False, executor: Callable = default_executor) -> None:
    for sub in ("incoming", "work", "done"):
        (cfg.spool / sub).mkdir(parents=True, exist_ok=True)
    last_gc = 0.0
    while True:
        for job_id in pending_jobs(cfg):
            run_job(cfg, job_id, executor)
        if time.time() - last_gc > 600:
            collect_garbage(cfg)
            last_gc = time.time()
        if once:
            return
        time.sleep(interval)


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="Run untrusted PDFs through the sealed Docling reader, one container per file.")
    p.add_argument("--spool", type=Path, required=True)
    p.add_argument("--models", type=Path, required=True, help="folder from `docling-tools models download -o <folder>`")
    p.add_argument("--image", default="reqbot:latest")
    p.add_argument("--memory", default="8g")
    p.add_argument("--cpus", default="4")
    p.add_argument("--pids", type=int, default=512)
    p.add_argument("--interval", type=float, default=1.0)
    p.add_argument("--once", action="store_true", help="handle what is waiting, then exit")
    a = p.parse_args(argv)
    cfg = Config(spool=a.spool.resolve(), models=a.models.resolve(), image=a.image, memory=a.memory, cpus=a.cpus, pids=a.pids)
    if not cfg.models.is_dir():
        print(f"models folder not found: {cfg.models}", file=sys.stderr)
        return 2
    print(f"wall runner watching {cfg.spool} (image {cfg.image}, memory {cfg.memory}, cpus {cfg.cpus})", flush=True)
    serve(cfg, a.interval, a.once)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
