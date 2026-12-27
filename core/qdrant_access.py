"""The key ReqBot presents to a database that asks for one (a hosted or separately secured Qdrant). ReqBot still has no logins of its own.

The key comes from the environment variable REQBOT_QDRANT_API_KEY, never from the config file, and is sent only to the configured database address: an address typed into a
settings check, or given on a command line, does not receive it.

The Compose example makes a key for its own database and points REQBOT_QDRANT_API_KEY_FILE at it. That key is read from the file and sent only to the bundled database
(the Compose service `qdrant`), never to a database elsewhere.
"""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from core import config

KEY_ENV = "REQBOT_QDRANT_API_KEY"
KEY_FILE_ENV = "REQBOT_QDRANT_API_KEY_FILE"
BUNDLED_HOST = "qdrant"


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


def auth(url: str) -> dict:
    """Extra arguments for QdrantClient: `QdrantClient(url=url, **auth(url))`."""
    key = _key_for(url)
    return {"api_key": key} if key else {}


def headers(url: str) -> dict:
    """Extra arguments for a plain request to the database: `requests.get(url, allow_redirects=False, **headers(base))`. Nothing without a key."""
    key = _key_for(url)
    return {"headers": {"api-key": key}} if key else {}
