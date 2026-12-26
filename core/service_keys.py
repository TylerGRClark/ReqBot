"""Service keys for the public checklist interface (docs/plans/PUBLIC_CHECKLIST_PLAN.md, section 3).

A service key identifies the **calling server** (a customer's web site, or our own gateway), never an end user: the caller's own sign-in decides who a person is, and ReqBot only
decides whether this server may submit PDFs. Each integrator has its own named key, so one can be cut off without touching the others and the usage record says which asked.

Like the network MCP door's codes (core/mcp_codes.py), only a SHA-256 hash is stored, so the file cannot be read back into a working key; the key is shown once, when it is
created. Keys can also come from the environment variable REQBOT_SERVICE_KEYS ("name=key,name2=key2") for a container with no persistent config folder. Comparison is in
constant time, the file is read on every check (so a revoked key stops working at once), and nothing here logs a key.

A key may list the host names ReqBot is allowed to call back when a job finishes (`callback_hosts`); with none listed, callbacks are not available to that key.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path

KEYS_PATH = Path.home() / ".config" / "reqbot" / "service_keys.json"
ENV_KEYS = "REQBOT_SERVICE_KEYS"
KEY_PREFIX = "rbsvc_"
MIN_ENV_KEY_LENGTH = 24  # a key in the environment is chosen by a person: refuse a short one
MAX_CALLBACK_HOSTS = 10
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
_HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def valid_name(name: str) -> bool:
    return bool(_NAME.match(name or ""))


def valid_host(host: str) -> bool:
    """A plain host name (or IP address): no scheme, port, path or wildcard."""
    return bool(_HOST.match(host or ""))


def _read() -> list[dict]:
    try:
        data = json.loads(KEYS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = data.get("keys") if isinstance(data, dict) else None
    out = []
    for e in entries if isinstance(entries, list) else []:
        if isinstance(e, dict) and isinstance(e.get("name"), str) and isinstance(e.get("hash"), str):
            raw = e.get("callback_hosts")
            hosts = [h for h in (raw if isinstance(raw, list) else []) if isinstance(h, str) and valid_host(h)][:MAX_CALLBACK_HOSTS]   # anything but a list means no hosts
            out.append({"name": e["name"], "hash": e["hash"], "created": str(e.get("created") or ""), "callback_hosts": hosts})
    return out


def _write(entries: list[dict]) -> None:
    KEYS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = KEYS_PATH.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    if hasattr(os, "fchmod"):
        os.fchmod(fd, 0o600)  # a leftover .tmp file keeps its old mode otherwise
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"keys": entries}, f)
    os.replace(tmp, KEYS_PATH)


def _from_environment() -> tuple[list[dict], list[str]]:
    """(entries, rejected names): the usable "name=key" pairs of REQBOT_SERVICE_KEYS (no callback hosts), and the names of the ones refused."""
    entries, rejected = [], []
    for part in (os.environ.get(ENV_KEYS) or "").split(","):
        name, _, key = part.strip().partition("=")
        name, key = name.strip(), key.strip()
        if not name and not key:
            continue
        if _NAME.match(name) and len(key) >= MIN_ENV_KEY_LENGTH:
            entries.append({"name": name, "hash": _hash(key), "created": "", "callback_hosts": []})
        else:
            rejected.append(name or "?")
    return entries, rejected


def listing() -> list[dict]:
    """[{name, created, source, callback_hosts}] for every usable key. Never the key or its hash."""
    env, _ = _from_environment()
    rows = [{"name": e["name"], "created": e["created"], "source": "file", "callback_hosts": e["callback_hosts"]} for e in _read()]
    rows += [{"name": e["name"], "created": "", "source": "environment", "callback_hosts": []} for e in env]
    return sorted(rows, key=lambda r: r["name"].lower())


def rejected_from_environment() -> list[str]:
    return _from_environment()[1]


def add(name: str, callback_hosts: list[str] | tuple[str, ...] = ()) -> str:
    """Create a key for an integrator and return it. This is the only time it exists in readable form. ValueError when the name or a host is not usable, or the name is taken."""
    if not valid_name(name):
        raise ValueError("A name is letters, digits, dots, dashes and underscores (up to 40 characters), starting with a letter or digit.")
    hosts = [h.strip().lower() for h in callback_hosts if h and h.strip()]
    if len(hosts) > MAX_CALLBACK_HOSTS or any(not valid_host(h) for h in hosts):
        raise ValueError(f"A callback host is a plain host name such as results.example.mil (no https://, port or path); at most {MAX_CALLBACK_HOSTS}.")
    if any(r["name"].lower() == name.lower() for r in listing()):
        raise ValueError(f"A key named '{name}' already exists. Revoke it first, or pick another name.")
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    entries = _read()
    entries.append({"name": name, "hash": _hash(key), "created": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "callback_hosts": sorted(set(hosts))})
    _write(entries)
    return key


def revoke(name: str) -> bool:
    """Remove the saved key with this name; True when there was one. ValueError when it comes from the environment (remove it there)."""
    entries = _read()
    kept = [e for e in entries if e["name"].lower() != (name or "").lower()]
    if len(kept) != len(entries):
        _write(kept)
        return True
    if any(e["name"].lower() == (name or "").lower() for e in _from_environment()[0]):
        raise ValueError(f"'{name}' comes from the environment variable {ENV_KEYS}; remove it there and restart the server.")
    return False


def verify(presented: str | None) -> str | None:
    """The name of the key that was presented, or None. Constant-time on every stored key."""
    if not presented:
        return None
    digest = _hash(presented.strip()).encode("ascii")
    match = None
    for e in _read() + _from_environment()[0]:
        if hmac.compare_digest(digest, e["hash"].encode("ascii", "replace")):
            match = e["name"]
    return match


def callback_hosts(name: str) -> list[str]:
    """The hosts this key's server may be called back on (empty: callbacks are not available to it)."""
    for e in _read():
        if e["name"].lower() == (name or "").lower():
            return list(e["callback_hosts"])
    return []


MAX_CALLBACK_URL = 500


def check_callback_url(name: str, url: str) -> str | None:
    """The URL to call back, cleaned, if this key may use it; None otherwise. Only https, no user name or password, the default port, and a host that is exactly one of the key's listed
    callback hosts (nothing is ever called that an operator did not list). The fragment is dropped."""
    from urllib.parse import urlsplit, urlunsplit
    if not url or len(url) > MAX_CALLBACK_URL or any(ord(c) < 33 or ord(c) > 126 for c in url):
        return None
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or parts.username is not None or parts.password is not None or port not in (None, 443) or not host:
        return None
    if host not in callback_hosts(name):
        return None
    return urlunsplit(("https", host, parts.path or "/", parts.query, ""))
