"""The key ReqBot presents to a database that asks for one (a hosted or separately secured Qdrant). ReqBot still has no logins of its own.

The key comes from the environment variable REQBOT_QDRANT_API_KEY, never from the config file, and is sent only to the configured database address: an address typed into a
settings check, or given on a command line, does not receive it.

The Compose example makes a key for its own database and points REQBOT_QDRANT_API_KEY_FILE at it. That key is read from the file and sent only to the bundled database
(the Compose service `qdrant`), never to a database elsewhere.

The Compose database answers only over TLS. Its certificate is checked against REQBOT_QDRANT_CA_FILE (used only for the service `qdrant`); REQBOT_QDRANT_CA names a
certificate (or authority) to trust for any other https database. Without either, the system's authorities are used. The certificate is always checked.
"""
from __future__ import annotations

import os
import ssl
from pathlib import Path
from urllib.parse import urlsplit

from core import config

KEY_ENV = "REQBOT_QDRANT_API_KEY"
KEY_FILE_ENV = "REQBOT_QDRANT_API_KEY_FILE"
BUNDLED_HOST = "qdrant"
CA_ENV = "REQBOT_QDRANT_CA"
CA_FILE_ENV = "REQBOT_QDRANT_CA_FILE"


def _bundled_key(url: str) -> str:
    path = os.environ.get(KEY_FILE_ENV, "").strip()
    if not path or urlsplit(str(url)).hostname != BUNDLED_HOST:
        return ""
    try:
        return Path(path).read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return ""


def _key_for(url: str) -> str:
    key = os.environ.get(KEY_ENV, "").strip() or _bundled_key(url)
    if not key or str(url).rstrip("/") != str(config.load().qdrant_url).rstrip("/"):
        return ""
    return key


def _trusted(url: str) -> str:
    """The certificate file to check an https database against, or "" for the system's authorities (and for a plain http address)."""
    parts = urlsplit(str(url))
    if parts.scheme != "https":
        return ""
    trusted = os.environ.get(CA_ENV, "").strip()
    if not trusted and parts.hostname == BUNDLED_HOST:
        trusted = os.environ.get(CA_FILE_ENV, "").strip()
    return trusted


def auth(url: str) -> dict:
    """Extra arguments for QdrantClient: `QdrantClient(url=url, **auth(url))`."""
    key, trusted = _key_for(url), _trusted(url)
    return {**({"api_key": key} if key else {}), **({"verify": ssl.create_default_context(cafile=trusted)} if trusted else {})}


def headers(url: str) -> dict:
    """Extra arguments for a plain request to the database: `requests.get(url, allow_redirects=False, **headers(base))`. Nothing without a key or a certificate."""
    key, trusted = _key_for(url), _trusted(url)
    return {**({"headers": {"api-key": key}} if key else {}), **({"verify": trusted} if trusted else {})}
