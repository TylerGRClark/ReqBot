"""Give this install its own random database key and connector code, once. Run by the `keys-init` service in docker-compose.example.yml before anything else starts.

Each argument is a file in a volume of its own. A file that already holds a secret is left alone, so restarts and updates keep it; delete the file to get a new one. Only
root and the group READERS can read the files and their folders: the app and connector run in that group, the front door is added to it (`group_add` in the Compose
file), and the database runs as root. The volume mounts decide which container gets which secret. Nothing is printed but the file names.
"""
import os
import secrets
import shutil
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
    names = ",".join(("IP:" if n[:1].isdigit() else "DNS:") + n for n in host.split(","))
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", CERT_DAYS, "-subj", f"/CN={host.split(',')[0]}",
                    "-addext", f"subjectAltName={names}", "-keyout", str(key), "-out", str(own)], check=True, capture_output=True)
    shared.write_bytes(own.read_bytes())
    for path in (key, own, shared):
        os.chmod(path, 0o440)
        restrict(path, 0o440, READERS)
    return True


def hand_over(root: Path, uid: int, gid: int) -> int:
    """Give everything under `root` (and `root` itself) to `uid`:`gid`, for a service that used to run as the administrator. Returns how many items changed.

    Every item is looked at on every start, so a hand-over that was interrupted, or files left by going back to the earlier version, are put right next time.
    Links are never followed. Children go first: a folder changes hands only after what is inside it has.
    """
    changed = 0
    for folder, dirs, files in os.walk(root, topdown=False, followlinks=False):
        for name in [*files, *(d for d in dirs if os.path.islink(os.path.join(folder, d))), ""]:   # a real folder is handled when it is walked
            path = os.path.join(folder, name) if name else folder
            info = os.lstat(path)
            if (info.st_uid, info.st_gid) != (uid, gid):
                os.chown(path, uid, gid, follow_symlinks=False)
                changed += 1
    return changed


SPOOL_FOLDERS = ("incoming", "work", "done", "run", "alive")


def hand_over_spool(spool: Path, uid: int, gid: int) -> bool:
    """Give the PDF reader's job folder to its (no longer administrator) runner; True when anything had to change.

    What is in it is only jobs in flight. When the folder, or one of the runner's folders in it, belongs to someone else, they are thrown away rather than handed over:
    the app can write there, so nothing in it is walked with administrator rights. The folder itself changes hands last, so an interrupted clean-up is done again on the
    next start. It is not writable by the app's group, so the app cannot swap the runner's private folders.
    """
    info = spool.stat()
    strangers = any(os.path.lexists(spool / name) and os.lstat(spool / name).st_uid != uid for name in SPOOL_FOLDERS)
    if (info.st_uid, info.st_gid) == (uid, gid) and not strangers:
        os.chmod(spool, 0o750)
        return False
    for name in SPOOL_FOLDERS:
        old = spool / name
        if old.is_symlink() or old.is_file():
            old.unlink()
        elif old.is_dir():
            shutil.rmtree(old)
    (spool / "runner.heartbeat").unlink(missing_ok=True)          # the earlier runner's; nothing else loose is touched, in case the folder holds other things
    os.chmod(spool, 0o750)
    os.chown(spool, uid, gid)
    return True


def _take(args: list[str], flag: str) -> tuple[list[str], list[str]]:
    """(the three values after `flag`, the arguments without them); ([], args) when the flag is not there."""
    if flag not in args:
        return [], args
    at = args.index(flag)
    return args[at + 1:at + 4], args[:at] + args[at + 4:]


if __name__ == "__main__":
    args = sys.argv[1:]
    own, args = _take(args, "--own")          # --own FOLDER UID GID
    if own:
        print(f"handed over {hand_over(Path(own[0]), int(own[1]), int(own[2]))} item(s) in {own[0]}")
    spool, args = _take(args, "--spool")      # --spool FOLDER UID GID
    if spool:
        print(f"{'handed over' if hand_over_spool(Path(spool[0]), int(spool[1]), int(spool[2])) else 'kept'} {spool[0]}")
    while "--tls" in args:   # --tls HOST[,OTHER_NAME...] KEY_DIR CERT_DIR, after the secret files; may be repeated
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
