"""Give this install its own random database key and connector code, once. Run by the `keys-init` service in docker-compose.example.yml before anything else starts.

Each argument is a file in a volume of its own. A file that already holds a secret is left alone, so restarts and updates keep it; delete the file to get a new one. Only
root and the group READERS can read the files and their folders: the app and connector run in that group, the front door is added to it (`group_add` in the Compose
file), and the database runs as root. The volume mounts decide which container gets which secret. Nothing is printed but the file names.
"""
import os
import secrets
import sys
from pathlib import Path

READERS = 10001   # the app's group (Dockerfile)


def restrict(path: Path, mode: int, group: int) -> None:
    """Give `path` this mode and group; it stays root's own. Also tightens what an earlier version left open to everyone."""
    if path.stat().st_mode & 0o7777 != mode:
        os.chmod(path, mode)
    if path.stat().st_gid != group:
        os.chown(path, -1, group)


def make(path: Path) -> bool:
    """Write a new secret to `path` unless it already holds one; True when written."""
    try:
        if path.read_text(encoding="ascii").strip():
            return False
    except FileNotFoundError:
        pass
    partial = path.with_name(path.name + ".new")
    partial.unlink(missing_ok=True)
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(secrets.token_hex(32))
        os.fchmod(handle.fileno(), 0o440)      # whatever the umask is
    os.replace(partial, path)
    return True


if __name__ == "__main__":
    for name in sys.argv[1:]:
        target = Path(name)
        restrict(target.parent, 0o750, READERS)
        made = make(target)
        restrict(target, 0o440, READERS)
        print(f"{'made' if made else 'kept'} {target}")
