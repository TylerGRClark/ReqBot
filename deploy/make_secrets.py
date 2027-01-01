"""Give this install its own random database key and connector code, once. Run by the `keys-init` service in docker-compose.example.yml before anything else starts.

Each argument is a file in a volume of its own. A file that already holds a secret is left alone, so restarts and updates keep it; delete the file to get a new one. Only
root and the group READERS can read the files and their folders: the app and connector run in that group, the front door is added to it (`group_add` in the Compose
file), and the database runs as root. The volume mounts decide which container gets which secret. Nothing is printed but the file names.
"""
import os
import secrets
import subprocess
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


RENEW_WITHIN = 90 * 86400   # a certificate this close to running out is replaced at the next start
CERT_DAYS = "825"


def make_certificate(host: str, key_dir: Path, cert_dir: Path) -> bool:
    """A self-signed TLS certificate for the service `host`, made with the image's own OpenSSL; True when written.

    The private key (with its copy of the certificate) goes in `key_dir`, which only that service mounts; the certificate alone goes in `cert_dir` for its callers to trust.
    """
    key, own, shared = key_dir / "key.pem", key_dir / "cert.pem", cert_dir / "cert.pem"
    for folder in (key_dir, cert_dir):
        restrict(folder, 0o750, READERS)
    if key.exists() and own.exists() and shared.exists() and shared.read_bytes() == own.read_bytes() and subprocess.run(
            ["openssl", "x509", "-checkend", str(RENEW_WITHIN), "-noout", "-in", str(own)], capture_output=True).returncode == 0:
        return False
    for old in (key, own, shared):
        old.unlink(missing_ok=True)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", CERT_DAYS, "-subj", f"/CN={host}",
                    "-addext", f"subjectAltName=DNS:{host}", "-keyout", str(key), "-out", str(own)], check=True, capture_output=True)
    shared.write_bytes(own.read_bytes())
    for path in (key, own, shared):
        os.chmod(path, 0o440)
        restrict(path, 0o440, READERS)
    return True


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--tls" in args:   # --tls HOST KEY_DIR CERT_DIR, after the secret files
        at = args.index("--tls")
        host, key_dir, cert_dir = args[at + 1:at + 4]
        args = args[:at] + args[at + 4:]
        print(f"{'made' if make_certificate(host, Path(key_dir), Path(cert_dir)) else 'kept'} certificate for {host}")
    for name in args:
        target = Path(name)
        restrict(target.parent, 0o750, READERS)
        made = make(target)
        restrict(target, 0o440, READERS)
        print(f"{'made' if made else 'kept'} {target}")
