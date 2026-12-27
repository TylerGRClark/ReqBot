"""Give this install its own random database key and connector code, once. Run by the `keys-init` service in docker-compose.example.yml before anything else starts.

Each argument is a file in a volume of its own. A file that already holds a secret is left alone, so restarts and updates keep it; delete the file to get a new one. The
files are readable by any user inside a container that mounts the volume (the app, the database and the front door run as different users), so the volume mounts decide
who gets which secret. Nothing is printed but the file names.
"""
import os
import secrets
import sys
from pathlib import Path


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
        os.fchmod(handle.fileno(), 0o444)      # whatever the umask is
    os.replace(partial, path)
    return True


if __name__ == "__main__":
    for name in sys.argv[1:]:
        target = Path(name)
        os.chmod(target.parent, 0o755)
        print(f"{'made' if make(target) else 'kept'} {target}")
