"""Jobs: long-running ReqBot commands run in the background, one at a time (docs/plans/WEB_UI_PARITY_PLAN.md, section 5, stage 3).

A job is a saved command line plus its state. The runner executes it as a child process of its own (the same Python, `cli/reqbot.py ingest ...`), so the pipeline, Docling's memory
and any crash stay out of the web server, and cancelling is ending a process. Nothing here imports the pipeline.

Where things live: `<processed_dir>/.jobs/<id>.json` (state), `<id>.log` (the command's own log, written by the child itself, so it survives a server crash) and `.lock`. That is
inside the folder the Docker example already mounts, and the library scan (`core.artifact_resolver.find_run_files`) never enters a folder whose name starts with a dot.

The rules:
  - One job runs at a time, whichever runner started it. The queue is first in, first out and lives on disk.
  - A runner claims a job by writing a lease (runner, attempt, expiry) into the job file and renews it while the child runs. A runner that cannot renew stops its own child; an expired
    lease makes the job `interrupted`; the attempt number keeps a stale runner from writing over a newer one. The first runner is the local one (the server's thread, or `reqbot jobs worker`).
  - A child can outlive its server. Each job starts in its own process group; the job file records the group and the process start-time stamp (so a reused process number is never
    mistaken for it). Before the queue moves, a still-live group left by a dead runner is stopped (SIGTERM, then SIGKILL after a grace period) and waited for, and only then is the
    job marked `interrupted`. Reattaching to a live child is not done.
  - Before spawning, the runner checks that the model machine (and the model) and Qdrant answer, and fails the job at once, naming the one that does not.
  - Only allow-listed commands can be queued (`enqueue_ingest` builds the whole command line; nothing is run through a shell, and no caller supplies a command).
"""
import atexit
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import requests

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core import config as _config
from core import model_gateway, qdrant_access
from core import scratch as _scratch

log = logging.getLogger(__name__)

CLI_SCRIPT = _ROOT / "cli" / "reqbot.py"
JOB_ID = re.compile(r"^JOB-\d{8}-\d{6}-[0-9a-f]{6}$")  # the only shape this module makes
STATES = ("queued", "running", "succeeded", "failed", "cancelled", "interrupted")
RETRYABLE = ("failed", "cancelled", "interrupted")
LEASE_SECONDS = 60.0
HEARTBEAT_SECONDS = 1.0
TERM_GRACE_SECONDS = 15.0
KILL_WAIT_SECONDS = 5.0
POLL_SECONDS = 2.0
SWEEP_SECONDS = 300.0
LOG_TAIL_BYTES = 6000
HELD_EXIT_CODE = 20  # `reqbot ingest` exits with this when it stopped for a person to decide (hidden text); pipeline.sealed_read.HELD_EXIT_CODE must match (a test checks)
JOB_ENV_ALLOWED = frozenset({"REQBOT_EMBEDDING_MODEL", "REQBOT_HIDDEN_TEXT_APPROVED"})  # the only variables a job may set for its child


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Processes
# ---------------------------------------------------------------------------

def proc_start_stamp(pid: int) -> str | None:
    """A value that changes when a process number is reused: the process start time (/proc/<pid>/stat field 22, else `ps -o lstart=`); None when there is no such process."""
    try:
        data = Path(f"/proc/{pid}/stat").read_text()
        return data.rsplit(")", 1)[1].split()[19]  # fields after the command name start at field 3, so field 22 is index 19
    except (OSError, IndexError):
        pass
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
        return out or None
    except (OSError, subprocess.SubprocessError):
        return None


def pid_alive(pid: int | None, stamp: str | None = None) -> bool:
    """The process exists (and, when a stamp is given, is the same process that was recorded, not a reused number)."""
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    now = proc_start_stamp(pid)
    if now is None:
        return False  # a zombie, or gone between the two calls
    return stamp is None or now == stamp


def _live_members(pgid: int) -> int | None:
    """How many processes of the group are not zombies (a dead leader nobody has reaped yet is no reason to wait); None when /proc cannot be read."""
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    count = 0
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if fields and fields[0] != "Z" and len(fields) > 2 and fields[2] == str(pgid):  # state, ppid, pgrp
            count += 1
    return count


def _group_exists(pgid: int) -> bool:
    """Some process of the group is still running (zombies waiting to be reaped do not count)."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    members = _live_members(pgid)
    return True if members is None else members > 0


def _terminate_group(pgid: int, proc: subprocess.Popen | None = None, grace: float = TERM_GRACE_SECONDS) -> bool:
    """Stop a process group: SIGTERM, wait up to `grace`, then SIGKILL and wait a few seconds more. True when it is gone. `proc` is the leader when it is our own child, which has
    to be reaped (poll) before the group can look empty."""
    def gone() -> bool:
        if proc is not None:
            proc.poll()
        return not _group_exists(pgid)

    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except PermissionError:
        log.warning("Not allowed to signal process group %s", pgid)
        return False
    deadline = time.time() + grace
    while time.time() < deadline:
        if gone():
            return True
        time.sleep(0.1)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    deadline = time.time() + KILL_WAIT_SECONDS
    while time.time() < deadline:
        if gone():
            return True
        time.sleep(0.1)
    return False


def _stop_recorded_child(job: dict, grace: float = TERM_GRACE_SECONDS) -> bool:
    """Stop the process group a dead runner left behind. A live process that has the recorded number but not the recorded start time is a reused number, not our child: left alone."""
    pgid = job.get("pgid")
    if not pgid:
        return True
    stamp = job.get("pid_stamp")
    if pid_alive(pgid) and stamp and not pid_alive(pgid, stamp):
        return True
    return _terminate_group(int(pgid), None, grace)


# ---------------------------------------------------------------------------
# Reachability checks, before any work is spawned
# ---------------------------------------------------------------------------

def _get_json(url: str, timeout: float, headers: dict | None = None, verify: str | None = None) -> dict:
    if headers or verify:  # a key must not follow a redirect to another address, which urllib would do; a certificate of our own needs requests too
        reply = requests.get(url, timeout=timeout, allow_redirects=False, headers=headers, **({"verify": verify} if verify else {}))
        if reply.status_code >= 300:
            raise OSError(f"HTTP {reply.status_code}")
        return reply.json()
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 (the URLs are the operator's configured service addresses)
        return json.loads(resp.read().decode("utf-8") or "{}")


def preflight(requires: dict | None, timeout: float = 5.0) -> str | None:
    """None when everything the job needs answers; otherwise one sentence naming what does not (the model machine, a missing model, or Qdrant)."""
    if not requires:
        return None
    ollama = (requires.get("ollama_url") or "").rstrip("/")
    if ollama:
        try:
            data = _get_json(f"{ollama}/api/tags", timeout)
        except (OSError, ValueError, urllib.error.URLError) as e:
            return f"The model machine (Ollama) did not answer at {ollama}: {e}"
        # the same "is this model installed" rule the setup wizard uses
        from services import setup_service

        have = setup_service.installed_names(str(m.get("name", "")) for m in (data.get("models") or []) if isinstance(m, dict))
        missing = [m for m in (requires.get("ollama_models") or []) if m and not setup_service.has_model(m, have)]
        if missing:
            return f"The model machine at {ollama} does not have the model(s): {', '.join(missing)}."
    qdrant = (requires.get("qdrant_url") or "").rstrip("/")
    if qdrant:
        try:
            _get_json(f"{qdrant}/collections", timeout, **qdrant_access.headers(qdrant))
        except (OSError, ValueError, urllib.error.URLError) as e:
            return f"Qdrant (the search index) did not answer at {qdrant}: {e}"
    return None


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------

class JobAlreadyQueued(ValueError):
    """An exclusive enqueue found a queued or running job with the same key (for an ingest: the same document name)."""

    def __init__(self, job_id: str):
        super().__init__(f"already queued or running as {job_id}")
        self.job_id = job_id


class JobQueueFull(ValueError):
    """An enqueue found as many waiting jobs of its kind as the limit allows."""


class JobStore:
    """Jobs as small JSON files in one directory. Every read-modify-write happens under an advisory lock on `.lock`; a write goes to a temporary file and is renamed."""

    def __init__(self, directory: Path | str):
        self.dir = Path(directory)

    # -- files --
    def _path(self, job_id: str) -> Path:
        """The job file for an id. Only an id of the exact shape this module makes is accepted, and the normalized path must stay inside the jobs folder."""
        if not JOB_ID.match(job_id or ""):
            raise ValueError(f"not a job id: {job_id!r}")
        base = os.path.normpath(str(self.dir))
        full = os.path.normpath(os.path.join(base, f"{job_id}.json"))
        if not full.startswith(base + os.sep):
            raise ValueError(f"not a job id: {job_id!r}")
        return Path(full)

    def log_path(self, job_id: str) -> Path:
        return self._path(job_id).with_suffix(".log")

    @contextmanager
    def _locked(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / ".lock", "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def _read(self, path: Path) -> dict | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("id") else None

    def _write(self, job: dict) -> None:
        path = self._path(job["id"])
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(job, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)

    def _all(self) -> list[dict]:
        if not self.dir.exists():
            return []
        jobs = [j for j in (self._read(p) for p in self.dir.glob("JOB-*.json")) if j]
        return sorted(jobs, key=lambda j: (j.get("created_ts", 0), j["id"]))

    # -- reading --
    def get(self, job_id: str) -> dict | None:
        return self._read(self._path(job_id))

    def list_jobs(self, limit: int | None = None) -> list[dict]:
        """Newest first."""
        jobs = list(reversed(self._all()))
        return jobs[:limit] if limit else jobs

    def log_tail(self, job_id: str, nbytes: int = LOG_TAIL_BYTES) -> str:
        try:
            with open(self.log_path(job_id), "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - nbytes))
                return f.read().decode("utf-8", errors="replace")
        except OSError:
            return ""

    # -- queueing --
    def enqueue(self, kind: str, argv: list[str], *, title: str, run_dir: str = "", requires: dict | None = None,
                params: dict | None = None, requested_by: str = "", retry_of: str | None = None, env: dict | None = None,
                exclusive: tuple[str, str] | None = None, max_queued: int | None = None) -> dict:
        if any(not isinstance(a, (str, Path)) for a in argv):
            raise ValueError("a job's command line may hold only strings and paths")  # str(None) would become the argument "None"
        job_id = f"JOB-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        job = {
            "id": job_id, "kind": kind, "title": title, "argv": [str(a) for a in argv], "run_dir": run_dir, "requires": requires or {}, "params": params or {},
            "env": {k: str(v) for k, v in (env or {}).items() if k in JOB_ENV_ALLOWED},
            "exclusive": list(exclusive) if exclusive else None,  # kept so a retry is held to the same rule as the original
            "requested_by": requested_by, "retry_of": retry_of, "state": "queued", "attempt": 0, "created_at": _now_iso(), "created_ts": time.time(),
            "started_at": None, "finished_at": None, "lease": None, "pid": None, "pgid": None, "pid_stamp": None, "progress": None,
            "cancel_requested": False, "exit_code": None, "error": "",
        }
        with self._locked():
            if max_queued is not None and sum(1 for other in self._all() if other["kind"] == kind and other["state"] == "queued") >= max_queued:
                raise JobQueueFull(f"{max_queued} {kind} jobs are already waiting")  # counted under the same lock that writes the job
            if exclusive:  # checked under the same lock that writes the job, so two requests at once cannot both pass
                key, value = exclusive
                for other in self._all():
                    if other["state"] in ("queued", "running") and (other.get("params") or {}).get(key) == value:
                        raise JobAlreadyQueued(other["id"])
            self._write(job)
        return job

    def cancel(self, job_id: str) -> dict | None:
        """A queued job is cancelled at once; a running one is asked to stop (its runner ends the child within about a second); anything else is returned unchanged."""
        with self._locked():
            job = self.get(job_id)
            if job is None:
                return None
            if job["state"] == "queued":
                job.update(state="cancelled", finished_at=_now_iso())
                self._write(job)
                if job.get("run_dir"):
                    try:
                        Path(job["run_dir"]).rmdir()  # only an empty folder: what was reserved and never used
                    except OSError:
                        pass
                if job["kind"] == CHECKLIST_KIND and (job.get("params") or {}).get("job_dir"):
                    _scratch.wipe(job["params"]["job_dir"])  # a cancelled public checklist keeps nothing: not even the upload
                _notify_ended(dict(job))
            elif job["state"] == "running" and not job.get("cancel_requested"):
                job["cancel_requested"] = True
                self._write(job)
            return job

    def delete(self, job_id: str) -> None:
        """Remove a job's record and its log (a public checklist leaves no trace once it is downloaded or has expired)."""
        for path in (self._path(job_id), self.log_path(job_id)):
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    def retry(self, job_id: str, env_extra: dict | None = None) -> dict:
        """Queue a new job with the same command (and so the same run folder) as a failed, cancelled or interrupted one."""
        job = self.get(job_id)
        if job is None:
            raise ValueError(f"no such job: {job_id}")
        if job["kind"] == CHECKLIST_KIND:  # its upload is deleted when it ends, by design: there is nothing left to run again
            raise ValueError("a public checklist cannot be retried; submit the file again")
        if job["state"] not in RETRYABLE:
            raise ValueError(f"job {job_id} is {job['state']}; only a failed, cancelled or interrupted job can be retried")
        excl = job.get("exclusive")
        return self.enqueue(job["kind"], job["argv"], title=job["title"], run_dir=job.get("run_dir", ""), requires=job.get("requires"),
                            params=job.get("params"), requested_by=job.get("requested_by", ""), retry_of=job["id"], env={**(job.get("env") or {}), **(env_extra or {})},
                            exclusive=(excl[0], excl[1]) if excl else None)

    def approve_held(self, job_id: str) -> dict:
        """Queue the same job again with an admin's approval of the hidden-text warning. Only a job that stopped for that reason can be approved."""
        job = self.get(job_id)
        if job is None:
            raise ValueError(f"no such job: {job_id}")
        if job["state"] != "failed" or job.get("exit_code") != HELD_EXIT_CODE:
            raise ValueError(f"job {job_id} is not waiting for a decision about hidden text")
        digest = str(job.get("held_sha256") or "")  # recorded when this very job stopped; the approval is good for that content only
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"job {job_id} has no record of which file was held; queue the upload again")
        return self.retry(job_id, env_extra={"REQBOT_HIDDEN_TEXT_APPROVED": digest})

    # -- running --
    def claim_next(self, runner: dict, lease_seconds: float = LEASE_SECONDS) -> dict | None:
        """Take the oldest queued job, unless any job is running (one at a time, whichever runner started it)."""
        if not self.dir.exists():
            return None  # nothing has ever been queued: do not create the folder just by looking
        with self._locked():
            jobs = self._all()
            if any(j["state"] == "running" for j in jobs):
                return None  # a live one is being worked on; an expired one is dealt with by reconcile() first
            queued = [j for j in jobs if j["state"] == "queued"]
            if not queued:
                return None
            job = queued[0]
            job.update(
                state="running", attempt=job.get("attempt", 0) + 1, started_at=_now_iso(), finished_at=None, cancel_requested=False,
                exit_code=None, error="", progress=None, pid=None, pgid=None, pid_stamp=None,
                lease={"runner": runner["id"], "host": runner["host"], "runner_pid": runner["pid"], "runner_stamp": runner["stamp"],
                       "expires_at": time.time() + lease_seconds},
            )
            self._write(job)
            return job

    def _mine(self, job: dict | None, attempt: int, runner_id: str) -> bool:
        return bool(job and job["state"] == "running" and job.get("attempt") == attempt and (job.get("lease") or {}).get("runner") == runner_id)

    def heartbeat(self, job_id: str, attempt: int, runner_id: str, lease_seconds: float = LEASE_SECONDS) -> str:
        """Renew the lease. "ok", "cancel" (someone asked to cancel) or "lost" (the job is no longer this runner's: stop the child and write nothing)."""
        with self._locked():
            job = self.get(job_id)
            if not self._mine(job, attempt, runner_id):
                return "lost"
            if job["lease"].get("expires_at", 0) - time.time() < lease_seconds / 2:
                job["lease"]["expires_at"] = time.time() + lease_seconds
                self._write(job)
            return "cancel" if job.get("cancel_requested") else "ok"

    def record_process(self, job_id: str, attempt: int, runner_id: str, pid: int, pgid: int, stamp: str | None) -> bool:
        with self._locked():
            job = self.get(job_id)
            if not self._mine(job, attempt, runner_id):
                return False
            job.update(pid=pid, pgid=pgid, pid_stamp=stamp)
            self._write(job)
            return True

    def record_progress(self, job_id: str, attempt: int, runner_id: str, progress: dict) -> None:
        with self._locked():
            job = self.get(job_id)
            if self._mine(job, attempt, runner_id):
                job["progress"] = progress
                self._write(job)

    def finish(self, job_id: str, attempt: int, runner_id: str, state: str, *, exit_code: int | None = None, error: str = "", held_sha256: str = "") -> bool:
        """End a job this runner still owns. False (and nothing written) when a newer attempt or another runner has it."""
        with self._locked():
            job = self.get(job_id)
            if not self._mine(job, attempt, runner_id):
                return False
            job.update(state=state, exit_code=exit_code, error=error, finished_at=_now_iso(), lease=None)
            if held_sha256:
                job["held_sha256"] = held_sha256  # kept on this job, so a later run in the same folder cannot change what an approval of this job means
            self._write(job)
            _notify_ended(dict(job))
            return True

    def reconcile(self, runner: dict | None = None, grace: float = TERM_GRACE_SECONDS) -> list[str]:
        """Deal with jobs left `running` by a runner that is gone: stop any child group it left, then mark the job `interrupted` (`cancelled` if a cancel was asked for).

        A job is left alone when its lease is live and its runner is, as far as this host can tell, alive (another runner, or this one). Returns the ids it settled."""
        if not self.dir.exists():
            return []
        host = socket.gethostname()
        me = runner or {"id": f"reconciler:{host}:{os.getpid()}", "host": host, "pid": os.getpid(), "stamp": proc_start_stamp(os.getpid())}
        now = time.time()
        stale: list[dict] = []
        with self._locked():
            for job in self._all():
                if job["state"] != "running":
                    continue
                lease = job.get("lease") or {}
                if lease.get("runner") == me["id"]:
                    continue
                expired = float(lease.get("expires_at", 0)) <= now
                dead_here = lease.get("host") == host and not pid_alive(lease.get("runner_pid"), lease.get("runner_stamp"))
                if expired or dead_here or not lease:
                    # Fence it before the lock is released: a new attempt number and a lease of ours, so its former owner (perhaps only paused) can no longer renew,
                    # finish or write progress, and learns it has lost the job at its next heartbeat. If this process dies before settling it, the lease expires
                    # (or its runner pid is dead) and the next reconcile takes over.
                    job["attempt"] = job.get("attempt", 0) + 1
                    job["lease"] = {"runner": me["id"], "host": me["host"], "runner_pid": me["pid"], "runner_stamp": me["stamp"],
                                    "expires_at": now + grace + KILL_WAIT_SECONDS + 30}
                    self._write(job)
                    stale.append(job)
        settled = []
        for job in stale:  # the stops happen outside the lock: they can take seconds
            gone = _stop_recorded_child(job, grace)
            if not gone:
                log.error("Job %s: its process group could not be stopped; leaving it running", job["id"])
                continue
            with self._locked():
                current = self.get(job["id"])
                if not self._mine(current, job["attempt"], me["id"]):
                    continue
                cancelled = bool(current.get("cancel_requested"))
                current.update(state="cancelled" if cancelled else "interrupted", finished_at=_now_iso(), lease=None,
                               error="" if cancelled else "The runner stopped while this job was running; it can be retried.")
                self._write(current)
                settled.append(current["id"])
                _notify_ended(dict(current))
        return settled


# ---------------------------------------------------------------------------
# The runner
# ---------------------------------------------------------------------------

def make_runner_identity() -> dict:
    pid = os.getpid()
    host = socket.gethostname()
    return {"id": f"{host}:{pid}:{uuid.uuid4().hex[:6]}", "host": host, "pid": pid, "stamp": proc_start_stamp(pid)}


class JobRunner:
    """Claims queued jobs and runs each as a child process, one at a time."""

    def __init__(self, store: JobStore, *, lease_seconds: float = LEASE_SECONDS, term_grace: float = TERM_GRACE_SECONDS, popen=subprocess.Popen, cfg=None):
        self.store = store
        self.cfg = cfg  # used to queue a follow-up job; None means the current config at that moment
        self.identity = make_runner_identity()
        self.lease_seconds = lease_seconds
        self.term_grace = term_grace
        self._popen = popen
        self._shutdown = threading.Event()

    def shutdown(self) -> None:
        """Ask the runner to stop: a running job's child is ended and the job marked `interrupted` (it can be retried); nothing new is claimed."""
        self._shutdown.set()

    # -- one job --
    def run_pending_once(self) -> str | None:
        """Settle any job a dead runner left, then claim and run one job. Returns its id, or None when there was nothing to run."""
        self.store.reconcile(self.identity, self.term_grace)
        job = self.store.claim_next(self.identity, self.lease_seconds)
        if job is None:
            return None
        try:
            self._run(job)
        except Exception as e:  # a bug here must not leave the job running forever
            log.exception("Job %s: runner error", job["id"])
            self.store.finish(job["id"], job["attempt"], self.identity["id"], "failed", error=f"The runner failed: {e}")
        return job["id"]

    def _finish(self, job: dict, state: str, **kw) -> None:
        self.store.finish(job["id"], job["attempt"], self.identity["id"], state, **kw)   # the store tells a checklist's caller (every way a job can end goes through it)

    def _queue_followup(self, job: dict) -> None:
        """An ingest queued with `then_questions` queues the draft-questions job for its document once its command has exited cleanly (called just before the job is marked
        succeeded). What happens is written to the ingest job's log; a problem here never changes the ingest job's own result."""
        params = job.get("params") or {}
        if job.get("kind") != "ingest" or not params.get("then_questions"):
            return
        stem = params.get("stem") or ""
        try:
            queued = enqueue_questions(stem, store=self.store, cfg=self.cfg, requested_by=job.get("requested_by", ""))
            note = f"Queued {queued['id']} to write draft questions for {stem}."
        except JobAlreadyQueued as e:
            note = f"Draft questions for {stem} are already queued or running ({e.job_id})."
        except Exception as e:  # noqa: BLE001 - nothing here may take the runner down
            log.warning("Job %s: could not queue the draft-questions job: %s", job["id"], e)
            note = f"Could not queue the draft-questions job for {stem}: {e}"
        try:
            with open(self.store.log_path(job["id"]), "ab", buffering=0) as f:
                f.write(f"{note}\n".encode())
        except OSError:
            pass

    def _run(self, job: dict) -> None:
        job_id, attempt, rid = job["id"], job["attempt"], self.identity["id"]
        problem = preflight(job.get("requires"))
        if problem:
            self._finish(job, "failed", error=problem)
            return
        log_path = self.store.log_path(job_id)
        logf = open(log_path, "ab", buffering=0)
        try:
            logf.write(f"\n=== attempt {attempt} started {_now_iso()} on {self.identity['host']} ===\n{' '.join(job['argv'])}\n".encode())
            env = dict(os.environ, PYTHONUNBUFFERED="1", **{k: v for k, v in (job.get("env") or {}).items() if k in JOB_ENV_ALLOWED})
            try:
                proc = self._popen(job["argv"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=logf, cwd=str(_ROOT), env=env,
                                   start_new_session=True, text=True, bufsize=1)
            except OSError as e:
                self._finish(job, "failed", error=f"The command could not be started: {e}")
                return
            if not self.store.record_process(job_id, attempt, rid, proc.pid, proc.pid, proc_start_stamp(proc.pid)):
                _terminate_group(proc.pid, proc, self.term_grace)  # the job is no longer ours
                return

            def read_stdout() -> None:
                last_step, last_write = None, 0.0
                for line in proc.stdout:
                    text = line.strip()
                    if text.startswith("{"):
                        try:
                            data = json.loads(text)
                        except ValueError:
                            data = None
                        if isinstance(data, dict) and "step" in data:
                            now = time.time()
                            if data.get("step") != last_step or now - last_write >= 1.0:
                                last_step, last_write = data.get("step"), now
                                self.store.record_progress(job_id, attempt, rid, {**data, "at": _now_iso()})
                            continue
                    if text:
                        logf.write((text + "\n").encode("utf-8", errors="replace"))

            reader = threading.Thread(target=read_stdout, daemon=True)
            reader.start()
            outcome = None  # None while running; "cancel", "lost" or "shutdown" when we stop it
            last_beat = 0.0
            try:
                while proc.poll() is None:
                    if self._shutdown.is_set():
                        outcome = "shutdown"
                        _terminate_group(proc.pid, proc, self.term_grace)
                        break
                    now = time.time()
                    if now - last_beat >= HEARTBEAT_SECONDS:
                        last_beat = now
                        status = self.store.heartbeat(job_id, attempt, rid, self.lease_seconds)
                        if status != "ok":
                            outcome = status
                            _terminate_group(proc.pid, proc, self.term_grace)
                            break
                    time.sleep(0.2)
            except BaseException:  # Ctrl+C or an exit while a job runs: do not leave its child behind
                _terminate_group(proc.pid, proc, self.term_grace)
                self._finish(job, "interrupted", error="The runner was stopped while this job was running; it can be retried.")
                raise
            rc = proc.wait()
            reader.join(timeout=5)
            if outcome == "lost":
                return  # another runner or attempt owns the job now; write nothing
            if outcome == "shutdown":
                self._finish(job, "interrupted", exit_code=rc, error="The runner was stopped while this job was running; it can be retried.")
            elif outcome == "cancel":
                self._finish(job, "cancelled", exit_code=rc)
            elif rc == 0:
                # The follow-up is queued first: a crash between the two writes then leaves a spare questions job (its one-at-a-time rule absorbs a repeat) rather than losing
                # the follow-up for good, because a succeeded job is never looked at again.
                self._queue_followup(job)
                self._finish(job, "succeeded", exit_code=0)
            else:
                tail = [ln for ln in self.store.log_tail(job_id, 2000).splitlines() if ln.strip()]
                what = f"ended by signal {-rc}" if rc < 0 else f"exited with code {rc}"
                held = ""
                if rc == HELD_EXIT_CODE:  # the ingest command left the digest of the file it held in the run folder; copy it onto this job now
                    try:
                        held = str(json.loads((Path(job.get("run_dir") or "") / "hidden_text_hold.json").read_text(encoding="utf-8")).get("sha256", ""))
                    except (OSError, ValueError, AttributeError):
                        held = ""
                self._finish(job, "failed", exit_code=rc, error=f"The command {what}." + (f" Last line: {tail[-1][:300]}" if tail else ""), held_sha256=held)
        finally:
            logf.close()

    # -- a loop --
    def run_forever(self, stop: threading.Event, poll: float = POLL_SECONDS) -> None:
        # Public checklists nobody collected are deleted at start and then every few minutes, on a timer of their own: a job can run for an hour, and the retention time must hold
        # while it does.
        def sweeper() -> None:
            while not stop.is_set() and not self._shutdown.is_set():
                try:
                    sweep_checklists(self.store, self.cfg)
                except Exception:
                    log.exception("Checklist sweep error")
                stop.wait(SWEEP_SECONDS)

        threading.Thread(target=sweeper, name="checklist-sweep", daemon=True).start()
        while not stop.is_set() and not self._shutdown.is_set():
            try:
                ran = self.run_pending_once()
            except Exception:
                log.exception("Job runner loop error")
                ran = None
            if ran is None:
                stop.wait(poll)


def start_background_runner(store: JobStore | None = None) -> tuple[threading.Thread, threading.Event]:
    """Run the queue in a daemon thread of this process (what `reqbot serve` does). Returns the thread and the event that stops it."""
    runner = JobRunner(store or default_store())
    stop = threading.Event()
    thread = threading.Thread(target=runner.run_forever, args=(stop,), name="reqbot-job-runner", daemon=True)
    thread.start()

    def _stop_at_exit() -> None:  # a normal shutdown of the server must not leave a pipeline running behind it
        stop.set()
        runner.shutdown()
        thread.join(timeout=runner.term_grace + KILL_WAIT_SECONDS + 5)

    atexit.register(_stop_at_exit)
    return thread, stop


# ---------------------------------------------------------------------------
# Building jobs (the only commands that can be queued)
# ---------------------------------------------------------------------------

def default_store(processed_dir: Path | str | None = None) -> JobStore:
    base = Path(processed_dir) if processed_dir else _config.load().processed_dir_path()
    return JobStore(base / ".jobs")


def reserve_run_dir(base: Path, stem: str) -> Path:
    """Create and return `<base>/<stem>_<YYYYMMDD>_<HHMMSS>`, moving on a second at a time while that name is taken, so two jobs for PDFs with the same stem can never share a run
    folder (and so never reuse each other's chunks or cached answers). Creating the folder is the reservation (it is atomic); an explicit retry reuses its job's folder on purpose."""
    when = time.time()
    while True:
        candidate = base / f"{stem}_{time.strftime('%Y%m%d_%H%M%S', time.localtime(when))}"
        try:
            candidate.mkdir(parents=True)
            return candidate
        except FileExistsError:
            when += 1


def enqueue_ingest(pdf_path: str | Path, *, store: JobStore | None = None, cfg=None, no_index: bool = False, max_chunks: int | None = None,
                   requested_by: str = "", params_extra: dict | None = None, replace: bool = False, then_questions: bool = False) -> dict:
    """Queue `reqbot ingest` for one PDF. The job creates its run folder itself and passes it to the command, so a retry runs in the same folder and requirement finding reuses the
    answers it already has. With `then_questions`, the runner queues the document's draft-questions job when this one has succeeded (the same job `reqbot jobs add questions` makes)."""
    pdf = Path(pdf_path).expanduser().resolve()
    if pdf.suffix.lower() != ".pdf" or not pdf.is_file():
        raise ValueError(f"not a PDF file: {pdf_path}")
    if max_chunks is not None and max_chunks < 1:
        raise ValueError("max_chunks must be 1 or more")
    if replace and (no_index or max_chunks):
        raise ValueError("replace needs the whole document indexed: not with no_index or max_chunks")
    if then_questions and max_chunks:
        raise ValueError("draft questions need the whole document: not with max_chunks")
    cfg = cfg or _config.load()
    store = store or default_store(cfg.processed_dir_path())
    run_dir = reserve_run_dir(cfg.processed_dir_path(), pdf.stem)
    # Every choice the command depends on is fixed now, so what is checked before the run is what runs, however long the job waits and whatever config does meanwhile.
    argv = [sys.executable, str(CLI_SCRIPT), "ingest", str(pdf), "--output-dir", str(run_dir)]
    if cfg.extraction_model:  # an unset role is left to the command's own fallback; the string "None" must never reach it
        argv += ["--extraction-model", str(cfg.extraction_model)]
    argv += ["--ollama-url", cfg.ollama_url, "--qdrant-url", cfg.qdrant_url, "--progress-json"]
    if no_index:
        argv.append("--no-index")
    if max_chunks:
        argv += ["--max-chunks", str(max_chunks)]
    if replace:
        argv.append("--replace")
    models = ([] if _moved(cfg, "labeling") else [cfg.extraction_model]) + ([] if no_index or _moved(cfg, "embedding") else [cfg.embedding_model])
    requires = {"ollama_url": cfg.ollama_url if models else "", "ollama_models": [m for m in models if m],
                "qdrant_url": "" if no_index else cfg.qdrant_url}
    env = {} if no_index else {"REQBOT_EMBEDDING_MODEL": cfg.embedding_model}  # the ingest command has no flag for it; the environment overrides config
    try:
        title = f"Ingest {pdf.name}" + (", then write draft questions" if then_questions else "")
        return store.enqueue("ingest", argv, title=title, run_dir=str(run_dir), requires=requires, env=env,
                             params={"pdf": str(pdf), "stem": pdf.stem, "no_index": no_index, "max_chunks": max_chunks, "replace": replace,
                                     "then_questions": then_questions, **(params_extra or {})},
                             requested_by=requested_by, exclusive=("stem", pdf.stem))
    except JobAlreadyQueued:
        try:
            run_dir.rmdir()  # the folder reserved a moment ago was never used
        except OSError:
            pass
        raise


def _moved(cfg, role: str) -> bool:
    """True when the operator pointed this job at a model connection, so Ollama need not have its model. A wrong setting raises here, before the job is queued."""
    return model_gateway.connection_for(cfg, role).name != "ollama"


# -- the public checklist: a PDF in, a workbook out, nothing kept (docs/plans/PUBLIC_CHECKLIST_PLAN.md) --
CHECKLIST_KIND = "checklist"
DEFAULT_CHECKLIST_MAX_WAITING = 5


def checklist_max_waiting() -> int:
    try:
        value = int(os.environ.get("REQBOT_CHECKLIST_MAX_WAITING", ""))
    except ValueError:
        return DEFAULT_CHECKLIST_MAX_WAITING
    return value if value > 0 else DEFAULT_CHECKLIST_MAX_WAITING


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def enqueue_checklist(job_dir: Path | str, *, store: JobStore | None = None, cfg=None, submitter: str = "", requested_by: str = "", ticket: str = "", key_name: str = "",
                      callback_url: str = "", callback_ref: str = "", pages: int = 0) -> dict:
    """Queue `reqbot checklist-run` for the PDF already stored as `upload.pdf` in a scratch job folder (made by core.scratch.make_job_dir). Raises JobQueueFull when the waiting
    limit is reached and JobAlreadyQueued when this submitter already has a checklist waiting or running. The submitter is kept only as a short digest, to apply that rule; the
    file's name is not kept at all."""
    cfg = cfg or _config.load()
    store = store or default_store(cfg.processed_dir_path())
    root = _scratch.root(cfg.processed_dir_path()).resolve()
    job_dir = Path(job_dir).resolve()
    if job_dir.parent != root or not job_dir.name.startswith("job-") or not (job_dir / "upload.pdf").is_file():
        raise ValueError("not a checklist job folder")
    digest = _digest(f"{key_name}\0{submitter}")[:16] if submitter else ""   # per calling key: two integrators may both have a user "123"
    argv = [sys.executable, str(CLI_SCRIPT), "checklist-run", str(job_dir / "upload.pdf"), "--job-dir", str(job_dir), "--ollama-url", cfg.ollama_url, "--progress-json"]
    if cfg.extraction_model:
        argv += ["--extraction-model", str(cfg.extraction_model)]
    moved = _moved(cfg, "labeling")   # labeling on another model server: an uploaded PDF then needs nothing from Ollama
    requires = {"ollama_url": "" if moved else cfg.ollama_url, "ollama_models": [cfg.extraction_model] if cfg.extraction_model and not moved else [], "qdrant_url": ""}
    return store.enqueue(CHECKLIST_KIND, argv, title="Checklist from an uploaded PDF", run_dir="", requires=requires,
                         params={"job_dir": str(job_dir), "submitter": digest, "ticket_hash": _digest(ticket) if ticket else "", "key": key_name,
                                 "callback_url": callback_url, "callback_ref": callback_ref, "pages": max(0, int(pages))}, requested_by=requested_by,
                         exclusive=("submitter", digest) if digest else None, max_queued=checklist_max_waiting())


def find_checklist(ticket: str, key_name: str, *, store: JobStore | None = None, cfg=None) -> dict | None:
    """The checklist job a caller's ticket names, only if it was made with that caller's own key. Only a digest of the ticket is stored, so a ticket cannot be read back from the
    records; the ticket is long and random (the job id is not), so it cannot be guessed."""
    if not ticket or not key_name:
        return None
    cfg = cfg or _config.load()
    store = store or default_store(cfg.processed_dir_path())
    want = _digest(ticket)
    for job in store.list_jobs():
        params = job.get("params") or {}
        if job["kind"] == CHECKLIST_KIND and hmac.compare_digest(str(params.get("ticket_hash") or "-"), want) and params.get("key") == key_name:
            return job
    return None


CALLBACK_TIMEOUT_SECONDS = 5.0
MAX_CALLBACKS_IN_FLIGHT = 8
_callback_slots = threading.BoundedSemaphore(MAX_CALLBACKS_IN_FLIGHT)


def _post_callback(url: str, body: bytes, *, timeout: float = CALLBACK_TIMEOUT_SECONDS) -> bool:
    """One POST with an overall deadline of `timeout` seconds (not just per read: a server trickling bytes is cut off at the deadline). Redirects are not followed (any answer but
    2xx, a redirect included, is a failure), and the answer is ignored. True when the server answered 2xx."""
    import http.client
    import socket
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
        if not host or parts.scheme not in ("http", "https"):
            return False
        cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        conn = cls(host, port, timeout=timeout)
    except ValueError:
        return False

    def cut_off() -> None:
        try:
            if conn.sock is not None:
                conn.sock.shutdown(socket.SHUT_RDWR)  # wakes a read that is waiting
        except OSError:
            pass
        conn.close()

    timer = threading.Timer(timeout, cut_off)
    timer.daemon = True
    timer.start()
    try:
        conn.request("POST", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""), body=body,
                     headers={"Content-Type": "application/json", "User-Agent": "reqbot-callback"})
        return 200 <= conn.getresponse().status < 300
    except (OSError, http.client.HTTPException, ValueError):   # a refusal, a timeout, an unreachable host, a cut-off: the caller can still poll
        return False
    finally:
        timer.cancel()
        conn.close()


def send_checklist_callback(job: dict, *, post=None, timeout: float = CALLBACK_TIMEOUT_SECONDS) -> bool:
    """Tell the caller's server that a checklist job has ended. One attempt. The body is only {"ref", "state"}: the caller's own reference string and the state, never content, and
    never the ticket (only its digest is stored). The caller should treat it as a prompt to ask for the status, not as proof. The key and its listed hosts are checked again now, so
    a revoked key or a removed host stops callbacks at once. False when nothing was sent or it failed."""
    from core import service_keys
    params = job.get("params") or {}
    url = service_keys.check_callback_url(params.get("key") or "", params.get("callback_url") or "")
    if not url or job.get("kind") != CHECKLIST_KIND:
        return False
    body = json.dumps({"ref": params.get("callback_ref") or "", "state": checklist_status(job)["state"]}).encode("utf-8")
    return (post or _post_callback)(url, body, timeout=timeout)


def _notify_ended(job: dict) -> None:
    """Called by the store whenever a job reaches an end state (finished, cancelled, or settled after a crash). A public checklist that asked for a callback gets one, from a thread
    of its own so a slow server cannot hold anything up, and never more than MAX_CALLBACKS_IN_FLIGHT at once (the rest are dropped: the caller can still poll)."""
    if job.get("kind") != CHECKLIST_KIND or job.get("state") not in ("succeeded", "failed", "cancelled", "interrupted") or not (job.get("params") or {}).get("callback_url"):
        return
    if not _callback_slots.acquire(blocking=False):
        log.warning("Too many callbacks are in flight; one was skipped (the caller can still ask for the status)")
        return

    def run() -> None:
        try:
            send_checklist_callback(job)
        except Exception:
            log.exception("Checklist callback error")
        finally:
            _callback_slots.release()

    threading.Thread(target=run, name="checklist-callback", daemon=True).start()


# What a person is told while a checklist is being made. The step names come from the pipeline's own progress lines (names and counts, never text).
_STEP_LABELS = {"reading": "Reading the document", "chunking": "Splitting it into sections", "finding": "Finding the requirements", "checking": "Checking the results",
                "totals": "Finishing up", "building": "Building the checklist"}
_STEP_PERCENT = {"reading": 5, "chunking": 15, "checking": 85, "totals": 92, "building": 96}


def _seconds_setting(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value >= 0 else default


def checklist_estimate_seconds(pages: int) -> int:
    """A rough time for one checklist: a fixed start-up plus a time per page. The defaults (14 s and 3.5 s) were measured on a 16-core host with an 8-billion-parameter model (3 pages took
    24 s, 22 pages 89 s); a slower machine or a bigger model needs `REQBOT_CHECKLIST_SECONDS_FIXED` and `REQBOT_CHECKLIST_SECONDS_PER_PAGE` raised."""
    return int(round(_seconds_setting("REQBOT_CHECKLIST_SECONDS_FIXED", 14.0) + _seconds_setting("REQBOT_CHECKLIST_SECONDS_PER_PAGE", 3.5) * max(0, int(pages or 0))))


def _progress_percent(progress: dict | None) -> int:
    step = (progress or {}).get("step")
    if step == "finding":
        done, total = progress.get("done"), progress.get("total")
        if isinstance(done, int) and isinstance(total, int) and total > 0:
            return 20 + int(60 * min(done, total) / total)
        return 20
    return _STEP_PERCENT.get(step, 3)


def checklist_status(job: dict, *, now: float | None = None, store: JobStore | None = None) -> dict:
    """What a caller may be told about a public checklist job: its state, how it is going, and when it did not work a plain reason. Never the job's error text, log or command (those can
    name internal addresses). States: queued, running, ready, failed, expired.
    - queued: `position` (1 = next; counts everything waiting or running ahead of it) and, when only checklists are ahead, `estimate_seconds`.
    - running: `step` (plain words), `percent`, `estimate_seconds_left`.
    - ready: `expires_at`.   - failed / expired: `reason`."""
    now = time.time() if now is None else now
    params = job.get("params") or {}
    folder = Path(params.get("job_dir") or "")
    state = job.get("state")
    own = checklist_estimate_seconds(params.get("pages") or 0)
    if state == "queued":
        out = {"state": "queued"}
        if store is not None:
            ahead = [j for j in store.list_jobs() if j["state"] in ("queued", "running") and j["id"] != job["id"] and j.get("created_ts", 0) <= job.get("created_ts", 0)]
            out["position"] = len(ahead) + 1
            if all(j["kind"] == CHECKLIST_KIND for j in ahead):  # a job of another kind (an admin's ingest) has no estimate, so then there is none to give
                out["estimate_seconds"] = own + sum(checklist_estimate_seconds((j.get("params") or {}).get("pages") or 0) for j in ahead)
        return out
    if state == "running":
        progress = job.get("progress") or {}
        percent = _progress_percent(progress)
        return {"state": "running", "step": _STEP_LABELS.get(progress.get("step"), "Starting"), "percent": percent, "estimate_seconds_left": max(0, int(own * (100 - percent) / 100))}
    result = folder / "result.xlsx"
    if state == "succeeded":
        try:
            expires = result.stat().st_mtime + _scratch.result_seconds()
        except OSError:
            return {"state": "expired", "reason": "This checklist is no longer available."}
        if now > expires:
            return {"state": "expired", "reason": "This checklist is no longer available."}
        return {"state": "ready", "expires_at": int(expires)}
    try:
        reason = (folder / "reason.txt").read_text(encoding="utf-8").strip()[:400]
    except OSError:
        reason = ""
    if not reason:
        reason = {"cancelled": "This job was cancelled.", "interrupted": "The service restarted while this was running. Please submit the file again."}.get(
            state, "The service could not make this checklist right now. Please try again later.")
    return {"state": "failed", "reason": reason}


def take_checklist_result(job_id: str, *, store: JobStore | None = None, cfg=None) -> bytes | None:
    """The workbook of a finished checklist job, once. The folder and the job's record are deleted straight away, so a second request (or a request for any other job) gets None."""
    cfg = cfg or _config.load()
    store = store or default_store(cfg.processed_dir_path())
    try:
        job = store.get(job_id)
    except ValueError:
        return None
    if not job or job["kind"] != CHECKLIST_KIND or job["state"] != "succeeded" or checklist_status(job)["state"] != "ready":
        return None
    folder = Path((job.get("params") or {}).get("job_dir") or "")
    taken = folder / "result.taken"
    try:
        os.rename(folder / "result.xlsx", taken)  # only one of two simultaneous requests wins this
        data = taken.read_bytes()
    except OSError:
        return None
    _scratch.wipe(folder)
    store.delete(job_id)
    return data


def sweep_checklists(store: JobStore | None = None, cfg=None, *, now: float | None = None) -> int:
    """Delete public checklist jobs nobody collected: folders and records older than the result time, and records whose folder is already gone. Waiting and running jobs are left."""
    cfg = cfg or _config.load()
    store = store or default_store(cfg.processed_dir_path())
    now = time.time() if now is None else now
    jobs = [j for j in store.list_jobs() if j["kind"] == CHECKLIST_KIND]
    live = {Path((j.get("params") or {}).get("job_dir") or "").name for j in jobs if j["state"] in ("queued", "running")}
    removed = _scratch.sweep(_scratch.root(cfg.processed_dir_path()), now=now, keep=live)
    for j in jobs:
        if j["state"] in ("queued", "running"):
            continue
        if not os.path.lexists((j.get("params") or {}).get("job_dir") or "/nonexistent"):
            store.delete(j["id"])
    return removed


QUESTIONS_MODEL = "qwen2.5:14b"  # the model `reqbot questions` writes with by default (services.audit_questions.MODEL); fixed in the job's command when it is queued
_DOC_KEY_BAD = re.compile(r"[\\/\x00-\x1f*?\[\]]")


def enqueue_questions(doc_key: str, *, store: JobStore | None = None, cfg=None, requested_by: str = "", profile: str = "cybersecurity") -> dict:
    """Queue `reqbot questions --doc <doc_key>`: draft audit questions for one document's checklist rows. Only a document that is in the library can be named, and at most one
    such job per document is queued or running at a time. Rows whose input is unchanged are reused by the command, so running it again is cheap."""
    from core.artifact_resolver import resolve_requirement_file

    key = (doc_key or "").strip()
    if not key or _DOC_KEY_BAD.search(key) or key.startswith("."):
        raise ValueError(f"not a document key: {doc_key!r}")
    profile = (profile or "cybersecurity").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", profile):
        raise ValueError(f"not a profile name: {profile!r}")
    from core.profiles import load_profile

    try:
        load_profile(profile)  # the checklist the questions are written for is built with this profile, so it has to exist
    except (ValueError, FileNotFoundError, OSError):
        raise ValueError(f"unknown profile: {profile!r}") from None
    cfg = cfg or _config.load()
    store = store or default_store(cfg.processed_dir_path())
    try:
        resolve_requirement_file(cfg.processed_dir_path(), key)
    except (ValueError, FileNotFoundError, OSError):
        raise LookupError(f"No document {key!r} is in the library.") from None
    model = getattr(cfg, "questions_model", None) or QUESTIONS_MODEL
    argv = [sys.executable, str(CLI_SCRIPT), "questions", "--doc", key, "--profile", profile, "--model", model, "--ollama-url", cfg.ollama_url, "--progress-json"]
    needed = [] if _moved(cfg, "questions") else [model]
    if not _moved(cfg, "criticality"):
        needed.append(getattr(cfg, "criticality_model", None) or (model if not _moved(cfg, "questions") else QUESTIONS_MODEL))
    requires = {"ollama_url": cfg.ollama_url if needed else "", "ollama_models": sorted(set(needed)), "qdrant_url": ""}
    # one per document and profile: the checklist rows (and so the questions) depend on the profile
    return store.enqueue("questions", argv, title=f"Draft questions for {key}", requires=requires,
                         params={"doc_key": key, "profile": profile, "model": model, "questions_key": f"{key}|{profile}"},
                         requested_by=requested_by, exclusive=("questions_key", f"{key}|{profile}"))


def enqueue_reindex(*, store: JobStore | None = None, cfg=None, requirements_only: bool = False, requested_by: str = "") -> dict:
    """Queue `reqbot reindex`: rebuild the search library from the saved documents (no re-extraction). The live index is untouched until the new one is complete; the two
    halves (requirements, then context) are swapped one after the other, and the job's log says which one is done if the second fails. One rebuild at a time."""
    cfg = cfg or _config.load()
    store = store or default_store(cfg.processed_dir_path())
    argv = [sys.executable, str(CLI_SCRIPT), "reindex", "--ollama-url", cfg.ollama_url, "--qdrant-url", cfg.qdrant_url, "--progress-json"]
    if requirements_only:
        argv.append("--requirements-only")
    moved = _moved(cfg, "embedding")
    requires = {"ollama_url": "" if moved else cfg.ollama_url, "ollama_models": [] if moved else [cfg.embedding_model], "qdrant_url": cfg.qdrant_url}
    return store.enqueue("reindex", argv, title="Rebuild the search library" + (" (requirements only)" if requirements_only else ""), requires=requires,
                         env={"REQBOT_EMBEDDING_MODEL": cfg.embedding_model}, params={"requirements_only": requirements_only, "kind": "reindex"},
                         requested_by=requested_by, exclusive=("kind", "reindex"))


def summarize(job: dict) -> dict:
    """What a list or a screen shows: the job without its lease internals, and the command without the interpreter."""
    argv = job.get("argv") or []
    command = " ".join(["reqbot"] + [str(a) for a in argv[2:]]) if len(argv) > 2 else " ".join(argv)
    keys = ("id", "kind", "title", "state", "attempt", "created_at", "started_at", "finished_at", "progress", "error", "exit_code",
            "run_dir", "requested_by", "retry_of", "cancel_requested")
    params = {k: v for k, v in (job.get("params") or {}).items() if k in ("doc_key", "profile", "stem", "requirements_only", "replace", "then_questions")}  # what a screen matches a job to its document by
    held = job.get("exit_code") == HELD_EXIT_CODE and job.get("state") == "failed"
    return {**{k: job.get(k) for k in keys}, "held_for_review": held, "command": command, "params": params}
