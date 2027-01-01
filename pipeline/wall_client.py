"""The app's side of the container wall: hand a PDF to the wall runner and collect the result (docs/plans/HOSTILE_PDF_INTAKE_PLAN.md, the container wall).

Standard library only. The app never touches Docker. It writes a job into a spool folder shared with the runner (`deploy/wall_runner.py`) and waits for the runner to
publish the result. Set `REQBOT_SEALED_WALL_DIR=<spool folder>` to use it; leave it unset and the wall is off (the sealed reader then runs as a separate process, or
in-process if the sealed reader is off too).

Fail closed: if the wall is switched on and the runner is not running, the read fails with a plain message. It never quietly falls back to reading the PDF in the app.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

ENV_WALL_DIR = "REQBOT_SEALED_WALL_DIR"
PROTOCOL_VERSION = 1                      # must match deploy/wall_runner.py (a test checks)
INPUT_NAME = "document.pdf"
REQUEST_NAME = "request.json"
RESULT_NAME = "result.json"
OUTPUT_NAMES = ("document.json", "hidden_text.json", "pages.json")
MODES = ("read", "pages")
ALIVE_DIR = "alive"
ALIVE_TOUCH_SECONDS = 2.0
HEARTBEAT_NAME = "runner.heartbeat"
HEARTBEAT_MAX_AGE_SECONDS = 60
STARTUP_GRACE_SECONDS = 15.0   # a runner whose heartbeat is missing or old (the stack just started or restarted) gets this long to report before it is called down
POLL_SECONDS = 0.5
RESULT_GRACE_SECONDS = 90                 # the runner's own timeout plus time to publish
ENV_QUEUE_SECONDS = "REQBOT_SEALED_WALL_QUEUE_SECONDS"
DEFAULT_QUEUE_SECONDS = 6 * 3600          # how long a job may wait its turn behind other reads before the app gives up on it
MAX_RESULT_BYTES = 8192
_ID = re.compile(r"^[0-9a-f]{32}$")


def wall_dir() -> Optional[Path]:
    value = os.environ.get(ENV_WALL_DIR, "").strip()
    return Path(value) if value else None


def enabled() -> bool:
    return wall_dir() is not None


def _queue_seconds() -> float:
    try:
        value = int(os.environ.get(ENV_QUEUE_SECONDS, ""))
        return float(value) if value > 0 else float(DEFAULT_QUEUE_SECONDS)
    except ValueError:
        return float(DEFAULT_QUEUE_SECONDS)


def runner_alive(spool: Path, now: Optional[float] = None) -> bool:
    try:
        return ((now or time.time()) - (spool / HEARTBEAT_NAME).stat().st_mtime) <= HEARTBEAT_MAX_AGE_SECONDS
    except OSError:
        return False


def _wait_for_first_heartbeat(spool: Path, grace: float) -> bool:
    """True when the runner is alive. A heartbeat that is missing (the stack has only just come up) or old (a restart: the file of the previous run is still there) is given up to `grace`
    seconds to appear or be refreshed; one that is still missing or old after that means the runner is down. Existence and age come from one look at the file each time."""
    deadline = time.monotonic() + grace
    while True:
        try:
            alive = (time.time() - (spool / HEARTBEAT_NAME).stat().st_mtime) <= HEARTBEAT_MAX_AGE_SECONDS
        except OSError:
            alive = False
        if alive:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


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


@contextmanager
def _job(pdf: Path, max_pages: Optional[int], timeout: float, mode: str) -> Iterator[tuple[dict, Path]]:
    """Submit one job and wait for its result. Yields (result, the done/<id>/out folder); everything is removed afterwards.

    While waiting, a thread touches spool/alive/<id> every couple of seconds. If this process is stopped (the admin cancels the ingest, the host restarts), the mark goes
    stale and the runner kills the container instead of finishing a read nobody will collect.

    Raises RuntimeError if the runner is not running, subprocess.TimeoutExpired if no result arrives in time."""
    spool = wall_dir()
    if spool is None:
        raise RuntimeError("The container wall is not configured.")
    if not _wait_for_first_heartbeat(spool, STARTUP_GRACE_SECONDS):
        raise RuntimeError(f"The container wall is switched on but its runner is not running (no recent heartbeat in {spool}). Start the wall runner, "
                           f"or unset {ENV_WALL_DIR} to read without it.")
    job_id = uuid.uuid4().hex
    alive = spool / ALIVE_DIR / job_id
    (spool / ALIVE_DIR).mkdir(exist_ok=True)
    alive.touch()
    staging = spool / "incoming" / f".{job_id}.tmp"
    staging.mkdir(parents=True)
    stop = threading.Event()

    def keep_alive() -> None:
        while not stop.wait(ALIVE_TOUCH_SECONDS):
            try:
                alive.touch()
            except OSError:
                pass

    try:
        os.chmod(staging, 0o2770)                              # before anything goes in: the runner (another user in the same group) must be able to clear it away, and
                                                             # the setgid bit keeps the files in that group even when an administrator's shell submits the job
        shutil.copyfile(pdf, staging / INPUT_NAME)
        (staging / REQUEST_NAME).write_text(json.dumps({"version": PROTOCOL_VERSION, "mode": mode, "max_pages": max_pages, "timeout_seconds": max(1, math.ceil(timeout))}), encoding="utf-8")
        for name in (INPUT_NAME, REQUEST_NAME):
            os.chmod(staging / name, 0o660)
        threading.Thread(target=keep_alive, daemon=True).start()
        os.rename(staging, spool / "incoming" / job_id)       # appears complete or not at all
    except BaseException:
        stop.set()
        shutil.rmtree(staging, ignore_errors=True)
        alive.unlink(missing_ok=True)
        raise
    queued_until = time.monotonic() + _queue_seconds()
    run_deadline: Optional[float] = None
    try:
        while True:
            res = _result(spool, job_id)
            if res is not None:
                break
            now = time.monotonic()
            if not runner_alive(spool):
                # The runner stopped after taking our job, or before it could. Waiting longer would hold an upload for hours (or until the queue limit) for a
                # service that is down, and report a valid PDF as unreadable. Fail the way a missing runner fails at the start.
                raise RuntimeError(f"The container wall's runner stopped while this file was waiting (no recent heartbeat in {spool}). Start the wall runner and try again.")
            if (spool / "incoming" / job_id).exists():
                # Still waiting its turn behind other jobs (reads run one at a time and can take an hour). Waiting is not running: the execution timeout starts only
                # when the runner takes the job, so a queued upload is never refused for time it spent waiting.
                if now > queued_until:
                    raise subprocess.TimeoutExpired("wall (queued)", _queue_seconds())
            else:
                if run_deadline is None:
                    run_deadline = now + timeout + RESULT_GRACE_SECONDS
                if now > run_deadline:
                    raise subprocess.TimeoutExpired("wall", timeout)
            time.sleep(POLL_SECONDS)
        yield res, spool / "done" / job_id / "out"
    finally:
        stop.set()
        alive.unlink(missing_ok=True)
        shutil.rmtree(spool / "done" / job_id, ignore_errors=True)
        shutil.rmtree(spool / "incoming" / job_id, ignore_errors=True)    # if the runner never claimed it, do not leave a hostile PDF lying around


def run(pdf: Path, out_json: Path, max_pages: Optional[int], timeout: float) -> subprocess.CompletedProcess:
    """Run one PDF through the wall. Places document.json at `out_json` and hidden_text.json beside it. Same shape as a local child's result."""
    with _job(pdf, max_pages, timeout, "read") as (res, out):
        if res["ok"]:
            for name in ("document.json", "hidden_text.json"):
                src = out / name
                if src.is_file() and not src.is_symlink():
                    shutil.copyfile(src, out_json if name == "document.json" else out_json.with_name(name))
        return subprocess.CompletedProcess(["wall", "read"], 0 if res["ok"] else (res["returncode"] or 1), stdout="", stderr=res["stderr_tail"])


def count_pages(pdf: Path, timeout: float = 120) -> int:
    """The page count of a PDF, read inside the wall (the upload check). Raises ValueError with a plain reason if it cannot be read,
    RuntimeError if the runner is not running, subprocess.TimeoutExpired if no answer arrives in time."""
    with _job(pdf, None, timeout, "pages") as (res, out):
        src = out / "pages.json"
        if not res["ok"] or not src.is_file() or src.is_symlink() or src.stat().st_size > 256:
            raise ValueError("The file could not be read as a PDF.")
        try:
            pages = json.loads(src.read_text(encoding="utf-8"))["pages"]
        except (OSError, ValueError, KeyError, TypeError):
            raise ValueError("The file could not be read as a PDF.") from None
        if not isinstance(pages, int) or isinstance(pages, bool) or pages < 0:
            raise ValueError("The file could not be read as a PDF.")
        return pages
