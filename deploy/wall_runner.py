#!/usr/bin/env python3
"""The wall runner: reads untrusted PDFs inside a sealed container (docs/plans/HOSTILE_PDF_INTAKE_PLAN.md, the container wall).

Standalone on purpose: Python standard library only, one file, so it can run on the host (a systemd service, or a tiny container) without any of ReqBot's libraries.
It is the only thing that talks to Docker. The ReqBot app never gets the Docker socket; it only drops files in a spool folder:

    <spool>/incoming/<id>/   the app writes request.json and document.pdf here (renamed into place when complete)
    <spool>/work/<id>/       the runner moves a job here and runs the container on it
    <spool>/done/<id>/       result.json plus out/document.json and out/hidden_text.json; the app reads and deletes it

Everything in a job came from the side that might be compromised, so the runner trusts none of it: ids are checked against a fixed pattern, the PDF must be a plain file
of a bounded size, the request is read as a few bounded integers, and the Docker command is a fixed template with nothing from the request in it except numbers. The
container has no network, a read-only filesystem, no capabilities, no secrets, a memory/CPU/process cap, runs as an unprivileged user, and has **no writable host
folder at all**: the reader streams its two named outputs over a pipe, which the runner reads with a hard byte cap, so nothing the reader does can fill the host's disk.

    python3 deploy/wall_runner.py --spool /var/lib/reqbot/wall --image reqbot:latest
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
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

PROTOCOL_VERSION = 1
ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
INPUT_NAME = "document.pdf"
REQUEST_NAME = "request.json"
RESULT_NAME = "result.json"
OUTPUT_NAMES = ("document.json", "hidden_text.json", "pages.json")
MODES = ("read", "pages")             # read: convert to a document; pages: only count the pages (the upload check)
ALIVE_DIR = "alive"
ALIVE_MAX_AGE_SECONDS = 20.0
MAX_REQUEST_BYTES = 4096
MAX_STDERR_CHARS = 2000
STDERR_KEEP_BYTES = 8192
FRAME_MAGIC = b"REQBOT-WALL-1\n"
MAX_FRAME_HEADER = 1024
COPY_CHUNK = 1 << 20
HEARTBEAT_NAME = "runner.heartbeat"
HEARTBEAT_SECONDS = 5.0


@dataclass
class Config:
    spool: Path
    models: Path | None = None   # a folder to mount read-only; None uses the models baked into the image (the Docker image has them)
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
    gid: Optional[int] = None    # the group the app runs as; the shared folders and published results are handed to it (the app image runs as a non-root user)


# --------------------------------------------------------------------------- the container command

# Every reader container carries this label, and the cleanup of a crashed run's leftovers finds them by it, never by name: under Compose the runner's own container is called
# "reqbot-wall-runner-1" (project "reqbot"), which a name match on "reqbot-wall-" would have found and killed, so the runner killed itself the moment it started.
WALL_LABEL = "reqbot.wall-reader=1"


def container_name(job_id: str) -> str:
    return f"reqbot-wall-{job_id}"


def build_command(cfg: Config, job_id: str, in_dir: Path, max_pages: Optional[int], mode: str = "read") -> list[str]:
    """The one Docker command, a fixed template. Only the job id (pattern-checked), one folder the runner made, and integers vary."""
    if not ID_PATTERN.match(job_id):
        raise ValueError("bad job id")
    cmd = [
        cfg.docker, "run", "--rm", "--name", container_name(job_id), "--label", WALL_LABEL,
        "--network", "none",
        "--log-driver", "none",                          # Docker's own log store has no size limit; the reader's output is read from the pipe instead
        "--read-only", "--tmpfs", f"/tmp:rw,noexec,nosuid,size={int(cfg.tmp_mb)}m",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", str(int(cfg.pids)),
        "--memory", cfg.memory, "--memory-swap", cfg.memory, "--cpus", cfg.cpus,
        "--user", "65534:65534",
        "-e", "HOME=/tmp", "-e", "HF_HOME=/tmp/hf", "-e", "HF_HUB_OFFLINE=1", "-e", "TRANSFORMERS_OFFLINE=1",
        "-e", "HF_HUB_DISABLE_TELEMETRY=1", "-e", "DO_NOT_TRACK=1",
        *(["-e", "DOCLING_ARTIFACTS_PATH=/models", "-v", f"{cfg.models}:/models:ro"] if cfg.models else []),   # otherwise the image's own DOCLING_ARTIFACTS_PATH applies
        "-v", f"{in_dir}:/in:ro",
        "--entrypoint", "python", cfg.image,
        "-m", "pipeline.sealed_read", f"/in/{INPUT_NAME}", "-",
    ]
    if mode == "pages":
        cmd += ["--pages-only"]
    elif mode != "read":
        raise ValueError("bad mode")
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


def _open_regular(path: Path) -> int:
    """Open a plain file for reading without following a symbolic link at the last step, and refuse anything that is not a regular file (a named pipe or device would
    hang or leak). The check is on the open descriptor, so swapping the file afterwards changes nothing about what we read."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not a plain file")
    except BaseException:
        os.close(fd)
        raise
    return fd


def read_bounded(path: Path, cap: int) -> Optional[bytes]:
    """The whole file if it is a plain file of at most `cap` bytes, else None."""
    try:
        fd = _open_regular(path)
    except (OSError, ValueError):
        return None
    with os.fdopen(fd, "rb") as f:
        data = f.read(cap + 1)
    return data if len(data) <= cap else None


def copy_regular(src: Path, dst: Path, cap: int) -> int:
    """Copy a plain file of at most `cap` bytes to a new file `dst` (which must not exist) and return its size. Raises ValueError if it is not a plain file or is too big.
    Bytes are counted as they are read, so a file that grows while being copied cannot exceed the cap."""
    try:
        fd = _open_regular(src)
    except OSError as e:
        raise ValueError("not a plain file") from e
    total = 0
    with os.fdopen(fd, "rb") as fin:
        out_fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0), 0o644)   # if this raises, the with block closes `fin`
        with os.fdopen(out_fd, "wb") as fout:
            while True:
                chunk = fin.read(COPY_CHUNK)
                if not chunk:
                    return total
                total += len(chunk)
                if total > cap:
                    raise ValueError("too large")
                fout.write(chunk)


def read_request(job_dir: Path) -> Optional[dict]:
    """The request as {max_pages, timeout}, or None if anything about it is wrong. Only bounded integers are accepted."""
    raw = read_bounded(job_dir / REQUEST_NAME, MAX_REQUEST_BYTES)
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or data.get("version") != PROTOCOL_VERSION:
            return None
        max_pages, timeout, mode = data.get("max_pages"), data.get("timeout_seconds"), data.get("mode", "read")
        if mode not in MODES:
            return None
        if max_pages is not None and not (isinstance(max_pages, int) and not isinstance(max_pages, bool) and 1 <= max_pages <= 100000):
            return None
        if timeout is not None and not (isinstance(timeout, int) and not isinstance(timeout, bool) and 1 <= timeout <= 10 ** 6):
            return None
        return {"max_pages": max_pages, "timeout": timeout, "mode": mode}
    except (ValueError, UnicodeDecodeError):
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


def default_executor(cmd: list[str], timeout: float, kill: Callable[[], None], stdout_file: Path, stdout_cap: int, should_abort: Optional[Callable[[], bool]] = None) -> tuple[int, str]:
    """Run the container; on timeout kill the container itself (killing the docker client alone would leave it running).

    Everything the reader says is hostile and unbounded. Its standard output is written to `stdout_file` up to `stdout_cap` bytes (past that the container is killed),
    and its error output is drained into a bounded tail, so neither the runner's memory nor the host's disk depends on what the reader does."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    tail: deque = deque()
    kept = [0]
    over = threading.Event()

    def drain_err() -> None:
        while True:
            chunk = proc.stderr.read(65536)
            if not chunk:
                return
            tail.append(chunk)
            kept[0] += len(chunk)
            while kept[0] - len(tail[0]) >= STDERR_KEEP_BYTES:
                kept[0] -= len(tail.popleft())

    def drain_out() -> None:
        written = 0
        with open(stdout_file, "wb") as f:
            while True:
                chunk = proc.stdout.read(1 << 20)
                if not chunk:
                    return
                written += len(chunk)
                if written > stdout_cap:
                    over.set()
                    _stop()
                    return
                f.write(chunk)

    def _stop() -> None:
        try:
            kill()
        except Exception:
            pass
        proc.kill()

    threads = [threading.Thread(target=drain_err, daemon=True), threading.Thread(target=drain_out, daemon=True)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + timeout
    aborted = False
    while True:
        try:
            proc.wait(timeout=1.0)
            break
        except subprocess.TimeoutExpired:
            if should_abort is not None and should_abort():
                aborted = True                           # the app that asked for this read has gone away (cancelled, crashed): do not keep the machine busy for it
            elif time.monotonic() < deadline:
                continue
            _stop()                                      # a failing kill must never leave the client process unreaped
            proc.wait()
            for t in threads:
                t.join(timeout=10)
            return (126, "The requesting application went away; the sealed reader was stopped.") if aborted else (124, "The sealed reader ran too long and was stopped.")
    for t in threads:
        t.join(timeout=10)
    if over.is_set():
        return 125, "The sealed reader produced more output than the limit and was stopped."
    return proc.returncode, b"".join(tail).decode("utf-8", errors="replace")[-STDERR_KEEP_BYTES:]


def extract_frame(frame_file: Path, dest_dir: Path, cap_each: int) -> list[str]:
    """Split the reader's output stream into its named files under `dest_dir` and return their names. Raises ValueError if the stream is not exactly what the
    protocol allows: the magic line, a small JSON header naming only the allowed files with sizes, then exactly those bytes and nothing more."""
    total = os.path.getsize(frame_file)
    with open(frame_file, "rb") as f:
        if f.read(len(FRAME_MAGIC)) != FRAME_MAGIC:
            raise ValueError("bad stream")
        header_line = f.readline(MAX_FRAME_HEADER + 1)
        if not header_line.endswith(b"\n") or len(header_line) > MAX_FRAME_HEADER:
            raise ValueError("bad header")
        try:
            files = json.loads(header_line.decode("utf-8"))["files"]
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            raise ValueError("bad header") from None
        if not isinstance(files, list) or not 1 <= len(files) <= len(OUTPUT_NAMES):
            raise ValueError("bad header")
        names = []
        for entry in files:
            name, size = entry.get("name") if isinstance(entry, dict) else None, entry.get("size") if isinstance(entry, dict) else None
            if name not in OUTPUT_NAMES or name in names or not isinstance(size, int) or isinstance(size, bool) or not 0 <= size <= cap_each:
                raise ValueError("bad header")
            names.append(name)
        if f.tell() + sum(e["size"] for e in files) != total:
            raise ValueError("size mismatch")
        for entry in files:
            remaining = entry["size"]
            with open(dest_dir / entry["name"], "wb") as out:
                while remaining:
                    chunk = f.read(min(COPY_CHUNK, remaining))
                    if not chunk:
                        raise ValueError("short stream")
                    out.write(chunk)
                    remaining -= len(chunk)
    return names


def _share(cfg: Config, path: Path) -> None:
    """Hand a folder or file to the app's group, so the non-root app can read, write and delete it. A failure (the runner is not allowed to) is not fatal: the app simply
    will not be able to use that item, which shows up as a plain job error rather than a crash."""
    if cfg.gid is None:
        return
    try:
        os.chown(path, -1, cfg.gid, follow_symlinks=False)
    except OSError:
        pass


def _finish(cfg: Config, job_id: str, ok: bool, returncode: int, message: str, frame_file: Optional[Path], required: str = "document.json") -> None:
    """Publish the result: done/<id>/result.json, plus only the named output files taken from the reader's stream, each size-capped.

    Everything is built and given its final modes inside a folder only the runner can reach (spool/run is private), and only then moved into done/ with one atomic
    rename. The folder the app can write to is never touched until the result is complete, so a compromised app cannot plant a link where the runner is about to write."""
    done = cfg.spool / "done" / job_id
    (cfg.spool / "run").mkdir(mode=0o700, exist_ok=True)
    stage = cfg.spool / "run" / f".{job_id}.publish"
    shutil.rmtree(stage, ignore_errors=True)
    (stage / "out").mkdir(parents=True, mode=0o700)
    if ok and frame_file is not None:
        try:
            names = extract_frame(frame_file, stage / "out", cfg.max_output_bytes)
            if required not in names:
                raise ValueError(f"no {required}")
        except (ValueError, OSError) as e:
            ok, returncode, message = False, 3, f"The sealed reader's output was refused ({e})."
            shutil.rmtree(stage / "out", ignore_errors=True)
            (stage / "out").mkdir(mode=0o700)
    elif ok:
        ok, returncode, message = False, 3, "The sealed reader produced no output."
    (stage / RESULT_NAME).write_text(json.dumps({"version": PROTOCOL_VERSION, "ok": ok, "returncode": returncode, "stderr_tail": _tidy(message)}), encoding="utf-8")
    for f in [stage / RESULT_NAME, *(stage / "out").iterdir()]:
        os.chmod(f, 0o660)                               # group-readable and -deletable once published, so the app (another user in the same group) can collect it
    os.chmod(stage / "out", 0o770)                       # nothing here is for other accounts: the files hold the document's text
    os.chmod(stage, 0o770)
    for f in [stage, stage / "out", stage / RESULT_NAME, *(stage / "out").iterdir()]:
        _share(cfg, f)
    shutil.rmtree(done, ignore_errors=True)
    os.rename(stage, done)


def submitter_alive(cfg: Config, job_id: str, now: Optional[float] = None) -> bool:
    """Whether the app that submitted this job is still there: it touches spool/alive/<id> every couple of seconds while it waits. Only the modification time is read."""
    try:
        return ((now or time.time()) - os.lstat(cfg.spool / ALIVE_DIR / job_id).st_mtime) <= ALIVE_MAX_AGE_SECONDS
    except OSError:
        return False


def run_job(cfg: Config, job_id: str, executor: Callable = default_executor) -> None:
    incoming = cfg.spool / "incoming" / job_id
    work = cfg.spool / "work" / job_id
    run = cfg.spool / "run" / job_id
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
        if not submitter_alive(cfg, job_id):
            _finish(cfg, job_id, False, 126, "The requesting application went away before the read started.", None)
            return
        # Everything the container touches lives under run/<id>, a folder only the runner can reach. The submitter may still hold an open handle on its own job folder
        # (a compromised app can keep one after the rename), so nothing privileged is ever done with a path inside it: the PDF is copied out through a no-follow
        # descriptor, then the submitter's folder is deleted.
        (cfg.spool / "run").mkdir(mode=0o700, exist_ok=True)
        run.mkdir(mode=0o700)
        in_dir = run / "in"
        in_dir.mkdir()
        try:
            copy_regular(work / INPUT_NAME, in_dir / INPUT_NAME, cfg.max_pdf_bytes)
        except ValueError as e:
            _finish(cfg, job_id, False, 2, f"document.pdf was refused: {e}.", None)
            return
        shutil.rmtree(work, ignore_errors=True)
        os.chmod(in_dir, 0o755)  # NOSONAR - the unprivileged reader must enter it; the folders above are private (0700)
        os.chmod(in_dir / INPUT_NAME, 0o644)  # NOSONAR - the unprivileged reader must read it; the folders above are private (0700)
        timeout = min(request["timeout"] or cfg.default_timeout, cfg.max_timeout)
        cmd = build_command(cfg, job_id, in_dir, request["max_pages"], request["mode"])
        kill = lambda: subprocess.run([cfg.docker, "kill", container_name(job_id)], capture_output=True, timeout=30)   # noqa: E731
        stream = run / "stream.bin"                      # the reader's standard output, written by the runner, read back only through extract_frame
        rc, err = executor(cmd, timeout + 30, kill, stream, 2 * cfg.max_output_bytes + MAX_FRAME_HEADER + 64, lambda: not submitter_alive(cfg, job_id))
        _finish(cfg, job_id, rc == 0, rc, err if rc != 0 else "", stream if rc == 0 and stream.is_file() else None, "pages.json" if request["mode"] == "pages" else "document.json")
    except Exception as e:                               # a runner that dies on one bad job would starve every later one
        try:
            _finish(cfg, job_id, False, 1, f"The runner could not run this job ({type(e).__name__}).", None)
        except Exception:
            pass
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(run, ignore_errors=True)


def collect_garbage(cfg: Config, now: Optional[float] = None) -> int:
    """Remove folders older than the retention time (abandoned uploads, results nobody collected). Returns how many."""
    now = now or time.time()
    removed = 0
    for sub in ("incoming", "work", "run", "done", ALIVE_DIR):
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


def peek_mode(cfg: Config, job_id: str) -> str:
    """The mode a waiting job asks for ('read' or 'pages'), looked at without claiming it. A job whose request is unreadable counts as 'read'; the read lane
    will reject it with a result like any other bad job."""
    request = read_request(cfg.spool / "incoming" / job_id)
    return request["mode"] if request else "read"


def pending_jobs(cfg: Config, mode: Optional[str] = None) -> list[str]:
    base = cfg.spool / "incoming"
    if not base.is_dir():
        return []
    ids = sorted(p.name for p in base.iterdir() if ID_PATTERN.match(p.name) and p.is_dir() and not p.is_symlink())
    return ids if mode is None else [j for j in ids if peek_mode(cfg, j) == mode]


def _beat(cfg: Config, stop: threading.Event) -> None:
    """Touch a file every few seconds so the app can tell the runner is alive even while one long container run blocks the main loop."""
    path = cfg.spool / HEARTBEAT_NAME
    said = False
    while not stop.is_set():
        try:
            path.touch()
        except OSError as e:
            if not said:  # once, so a heartbeat that cannot be written is visible in the runner's log instead of looking like a dead runner
                print(f"could not write the heartbeat {path}: {e}", file=sys.stderr, flush=True)
                said = True
        stop.wait(HEARTBEAT_SECONDS)


def kill_orphans(cfg: Config, runner: Callable = subprocess.run) -> int:
    """Stop wall containers left over from a previous runner that crashed or was stopped mid-read (a container has no clock of its own). One runner per host is assumed.
    Returns how many were stopped."""
    try:
        listed = runner([cfg.docker, "ps", "-q", "--filter", f"label={WALL_LABEL}"], capture_output=True, text=True, timeout=30)
        ids = [i for i in listed.stdout.split() if re.fullmatch(r"[0-9a-f]{6,64}", i)]
        for i in ids:
            runner([cfg.docker, "kill", i], capture_output=True, timeout=30)
        return len(ids)
    except (OSError, subprocess.SubprocessError):
        return 0


def serve(cfg: Config, interval: float = 1.0, once: bool = False, executor: Callable = default_executor) -> None:
    for sub in ("incoming", "work", "done", ALIVE_DIR):
        (cfg.spool / sub).mkdir(parents=True, exist_ok=True)
    if cfg.gid is not None:
        # The app reaches into the folders below and reads the heartbeat here, and must not be able to rename or replace work/ and run/.
        try:
            os.chmod(cfg.spool, 0o750)
            _share(cfg, cfg.spool)
        except OSError:
            pass                 # a spool the runner does not own is left as the administrator set it
    # Explicit modes, so the result does not depend on the starting shell's umask. The app (another user in the same group) writes jobs into incoming/, its liveness
    # marks into alive/, and collects and deletes results in done/. work/ and run/ are the runner's own.
    for sub, mode in (("incoming", 0o2770), ("done", 0o2770), (ALIVE_DIR, 0o2770), ("work", 0o700)):
        os.chmod(cfg.spool / sub, mode)
        if sub != "work":
            _share(cfg, cfg.spool / sub)
    stop = threading.Event()
    # The heartbeat starts first, so a job sent in the first moments after the runner starts is queued rather than refused; no job is picked up until the cleanup below is done.
    threading.Thread(target=_beat, args=(cfg, stop), daemon=True).start()
    if not once:
        stopped = kill_orphans(cfg)
        if stopped:
            print(f"stopped {stopped} wall container(s) left over from a previous run", flush=True)
    try:
        if once:
            _loop(cfg, interval, True, executor, None, stop)
        else:
            # Two lanes. A page count (the upload check, about a second) must never wait behind a conversion that can run for an hour, so it has its own worker.
            threading.Thread(target=_loop, args=(cfg, interval, False, executor, "pages", stop), daemon=True).start()
            _loop(cfg, interval, False, executor, "read", stop)
    finally:
        stop.set()


def _loop(cfg: Config, interval: float, once: bool, executor: Callable, mode: Optional[str], stop: threading.Event) -> None:
    last_gc = 0.0
    while not stop.is_set():
        for job_id in pending_jobs(cfg, mode):
            run_job(cfg, job_id, executor)
        if mode in (None, "read") and time.time() - last_gc > 600:
            collect_garbage(cfg)
            last_gc = time.time()
        if once:
            return
        stop.wait(interval)


def resolve_cpus(requested: str, runner: Callable = subprocess.run, docker: str = "docker") -> str:
    """The CPU limit for each reader container. "auto" (the default) is 4, or fewer on a host with fewer CPUs: Docker refuses a limit above the CPUs its host has, so a fixed 4 would
    stop every read on a small server. A number given by the operator is used as given, but never above what the host has either."""
    host = None
    try:
        out = runner([docker, "info", "--format", "{{.NCPU}}"], capture_output=True, text=True, timeout=15).stdout.strip()
        host = int(out) if out.isdigit() and int(out) > 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    host = host or os.cpu_count() or 1
    if requested.strip().lower() == "auto":
        return str(min(4, host))
    try:
        wanted = float(requested)
    except ValueError:
        return str(min(4, host))
    if wanted <= 0:
        return str(min(4, host))
    return f"{min(wanted, host):g}"


def wait_for_docker(timeout: float = 30.0) -> None:
    """When Docker is reached through the guard's socket file, wait for that file: the guard starts alongside the runner and needs a moment."""
    host = os.environ.get("DOCKER_HOST", "")
    if not host.startswith("unix://"):
        return
    path = Path(host[len("unix://"):])
    deadline = time.time() + timeout
    while not path.exists() and time.time() < deadline:
        time.sleep(0.25)


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="Run untrusted PDFs through the sealed Docling reader, one container per file.")
    p.add_argument("--spool", type=Path, required=True)
    p.add_argument("--models", type=Path, default=None, help="optional: a folder from `docling-tools models download -o <folder>` to mount instead of the models inside the image")
    p.add_argument("--image", default="reqbot:latest")
    p.add_argument("--memory", default="8g")
    p.add_argument("--cpus", default="auto", help="CPUs for each reader container: a number, or auto (4, or fewer on a host with fewer CPUs)")
    p.add_argument("--pids", type=int, default=512)
    p.add_argument("--app-gid", type=int, default=-1, help="the group id the app runs as (the Docker image uses 10001); shared folders and results are handed to it. -1 leaves them alone")
    p.add_argument("--interval", type=float, default=1.0)
    p.add_argument("--once", action="store_true", help="handle what is waiting, then exit")
    a = p.parse_args(argv)
    wait_for_docker()
    cfg = Config(spool=a.spool.resolve(), models=a.models.resolve() if a.models else None, image=a.image, memory=a.memory, cpus=resolve_cpus(a.cpus), pids=a.pids, gid=a.app_gid if a.app_gid >= 0 else None)
    if cfg.models is not None and not cfg.models.is_dir():
        print(f"models folder not found: {cfg.models}", file=sys.stderr)
        return 2
    print(f"wall runner watching {cfg.spool} (image {cfg.image}, memory {cfg.memory}, cpus {cfg.cpus})", flush=True)
    serve(cfg, a.interval, a.once)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
