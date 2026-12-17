"""The app's side of the container wall: hand a PDF to the wall runner and collect the result (docs/HOSTILE_PDF_INTAKE_PLAN.md, the container wall).

Standard library only. The app never touches Docker. It writes a job into a spool folder shared with the runner (`deploy/wall_runner.py`) and waits for the runner to
publish the result. Set `REQBOT_SEALED_WALL_DIR=<spool folder>` to use it; leave it unset and the wall is off (the sealed reader then runs as a separate process, or
in-process if the sealed reader is off too).

Fail closed: if the wall is switched on and the runner is not running, the read fails with a plain message. It never quietly falls back to reading the PDF in the app.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Optional

ENV_WALL_DIR = "REQBOT_SEALED_WALL_DIR"
PROTOCOL_VERSION = 1                      # must match deploy/wall_runner.py (a test checks)
INPUT_NAME = "document.pdf"
REQUEST_NAME = "request.json"
RESULT_NAME = "result.json"
OUTPUT_NAMES = ("document.json", "hidden_text.json")
HEARTBEAT_NAME = "runner.heartbeat"
HEARTBEAT_MAX_AGE_SECONDS = 60
POLL_SECONDS = 0.5
RESULT_GRACE_SECONDS = 90                 # the runner's own timeout plus time to publish
MAX_RESULT_BYTES = 8192
_ID = re.compile(r"^[0-9a-f]{32}$")


def wall_dir() -> Optional[Path]:
    value = os.environ.get(ENV_WALL_DIR, "").strip()
    return Path(value) if value else None


def enabled() -> bool:
    return wall_dir() is not None


def runner_alive(spool: Path, now: Optional[float] = None) -> bool:
    try:
        return ((now or time.time()) - (spool / HEARTBEAT_NAME).stat().st_mtime) <= HEARTBEAT_MAX_AGE_SECONDS
    except OSError:
        return False


def _result(spool: Path, job_id: str) -> Optional[dict]:
    path = spool / "done" / job_id / RESULT_NAME
    try:
        if not path.is_file() or path.stat().st_size > MAX_RESULT_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") != PROTOCOL_VERSION or not isinstance(data.get("ok"), bool) or not isinstance(data.get("returncode"), int):
            return None
        return {"ok": data["ok"], "returncode": data["returncode"], "stderr_tail": str(data.get("stderr_tail", ""))[:2000]}
    except (OSError, ValueError):
        return None


def run(pdf: Path, out_json: Path, max_pages: Optional[int], timeout: float) -> subprocess.CompletedProcess:
    """Run one PDF through the wall. Places document.json at `out_json` and hidden_text.json beside it. Same shape as a local child's result.

    Raises RuntimeError if the runner is not running, subprocess.TimeoutExpired if no result arrives in time."""
    spool = wall_dir()
    if spool is None:
        raise RuntimeError("The container wall is not configured.")
    if not runner_alive(spool):
        raise RuntimeError(f"The container wall is switched on but its runner is not running (no recent heartbeat in {spool}). Start the wall runner, "
                           f"or unset {ENV_WALL_DIR} to read without it.")
    job_id = uuid.uuid4().hex
    staging = spool / "incoming" / f".{job_id}.tmp"
    staging.mkdir(parents=True)
    try:
        shutil.copyfile(pdf, staging / INPUT_NAME)
        (staging / REQUEST_NAME).write_text(json.dumps({"version": PROTOCOL_VERSION, "max_pages": max_pages, "timeout_seconds": int(timeout)}), encoding="utf-8")
        os.chmod(staging, 0o775)                               # the runner may run as another user in the same group (see docs/UNTRUSTED_UPLOADS.md)
        for name in (INPUT_NAME, REQUEST_NAME):
            os.chmod(staging / name, 0o664)
        os.rename(staging, spool / "incoming" / job_id)       # appears complete or not at all
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    deadline = time.monotonic() + timeout + RESULT_GRACE_SECONDS
    try:
        while True:
            res = _result(spool, job_id)
            if res is not None:
                break
            if time.monotonic() > deadline:
                raise subprocess.TimeoutExpired("wall", timeout)
            time.sleep(POLL_SECONDS)
        done = spool / "done" / job_id / "out"
        if res["ok"]:
            for name in OUTPUT_NAMES:
                src = done / name
                if src.is_file() and not src.is_symlink():
                    shutil.copyfile(src, out_json if name == "document.json" else out_json.with_name(name))
        return subprocess.CompletedProcess(["wall", job_id], 0 if res["ok"] else (res["returncode"] or 1), stdout="", stderr=res["stderr_tail"])
    finally:
        shutil.rmtree(spool / "done" / job_id, ignore_errors=True)
        shutil.rmtree(spool / "incoming" / job_id, ignore_errors=True)    # if the runner never claimed it, do not leave a hostile PDF lying around
