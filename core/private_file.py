"""Saving the small owner-only files that hold access codes and keys (access.json, mcp_codes.json, service_keys.json).

The new file replaces the old one, so it would otherwise belong to whoever ran the command. Run as root inside a container (`docker exec ... reqbot mcp-code add`), that
left a root-only file the server, running as its own user, could no longer read: every code was refused. So when root saves, the file is handed back to its owner.
"""
import json
import os
import tempfile
from pathlib import Path


def _owner(path: Path) -> tuple[int, int] | None:
    """(uid, gid) the saved file should have when root writes it; None when the writer is not root (or the platform has no owners).

    The existing file's owner, unless that is root: then, and for a new file, the config folder's owner (which also repairs a file already left to root).
    """
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return None
    try:
        info = path.stat()
    except FileNotFoundError:
        info = None
    if info is None or info.st_uid == 0:
        info = path.parent.stat()
    return info.st_uid, info.st_gid


def write_private_json(path: Path, data: object) -> None:
    """Atomically replace `path` with `data` as JSON, readable by its owner only. OSError when the owner cannot be kept; the old file is then left as it was."""
    path.parent.mkdir(parents=True, exist_ok=True)
    owner = _owner(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.stem + "-", suffix=".tmp")  # mode 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
            if owner is not None:
                os.fchown(f.fileno(), *owner)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
