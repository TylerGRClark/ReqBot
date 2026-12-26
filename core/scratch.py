"""Private scratch space for the public checklist service (docs/plans/PUBLIC_CHECKLIST_PLAN.md).

A checklist built from an uploaded PDF keeps nothing: every job works in its own folder here, and the folder is deleted when the result has been downloaded or when
`result_seconds()` has passed, whichever comes first. Nothing here is ever written to the library or the search index.

- The root and each job's folder are owner-only (0700), and a job's name is a long random string, so one job's files cannot be listed or guessed by another.
- `sweep` removes whatever a crash or a never-downloaded result left behind. It does not follow symbolic links.
"""
from __future__ import annotations

import os
import secrets
import shutil
import stat
import time
from collections.abc import Container
from pathlib import Path

ENV_DIR = "REQBOT_CHECKLIST_SCRATCH_DIR"
ENV_RESULT_SECONDS = "REQBOT_CHECKLIST_RESULT_SECONDS"
DEFAULT_RESULT_SECONDS = 3600


def result_seconds() -> int:
    """How long a finished result (or a failure reason) is kept if nobody downloads it."""
    try:
        value = int(os.environ.get(ENV_RESULT_SECONDS, ""))
    except ValueError:
        return DEFAULT_RESULT_SECONDS
    return value if value > 0 else DEFAULT_RESULT_SECONDS


def root(processed_dir: Path | str) -> Path:
    """The scratch root: the configured folder, or a dot-folder beside the library (like `.inbox` and `.jobs`; library listings skip dot-folders)."""
    chosen = os.environ.get(ENV_DIR, "").strip()
    return Path(chosen).expanduser() if chosen else Path(processed_dir) / ".checklist-scratch"


def _owner_only(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def make_job_dir(scratch_root: Path) -> Path:
    """A new, empty, owner-only folder with an unguessable name."""
    _owner_only(scratch_root)
    job = scratch_root / f"job-{secrets.token_hex(16)}"
    job.mkdir(mode=0o700)
    os.chmod(job, 0o700)
    return job


def wipe(path: Path | str) -> bool:
    """Delete a file or folder (never following a link out of it). True when nothing is left."""
    p = Path(path)
    try:
        if p.is_symlink() or p.is_file():
            p.unlink()
        elif p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    except OSError:
        pass
    return not os.path.lexists(p)


def sweep(scratch_root: Path, *, now: float | None = None, max_age: float | None = None, keep: Container[str] = ()) -> int:
    """Remove every entry under the scratch root that is older than `max_age` (default: the result time), except names in `keep` (jobs still waiting or running). Returns how many were removed."""
    if not scratch_root.is_dir():
        return 0
    now = time.time() if now is None else now
    limit = result_seconds() if max_age is None else max_age
    removed = 0
    for entry in scratch_root.iterdir():
        if entry.name in keep:
            continue
        try:
            st = entry.lstat()
        except OSError:
            continue
        newest = st.st_mtime
        if stat.S_ISDIR(st.st_mode):
            for here, dirs, files in os.walk(entry, followlinks=False):   # a link to a folder is looked at as a link, never entered
                for name in dirs + files:
                    try:
                        newest = max(newest, os.lstat(os.path.join(here, name)).st_mtime)
                    except OSError:
                        pass
        if now - newest > limit and wipe(entry):
            removed += 1
    return removed
