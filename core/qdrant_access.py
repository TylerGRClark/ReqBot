"""The key ReqBot presents to a database that asks for one (a hosted or separately secured Qdrant). ReqBot still has no logins of its own.

The key comes from the environment variable REQBOT_QDRANT_API_KEY, never from the config file, and is sent only to the configured database address: an address typed into a
settings check, or given on a command line, does not receive it.
"""
from __future__ import annotations

import os

from core import config

KEY_ENV = "REQBOT_QDRANT_API_KEY"


def _key_for(url: str) -> str:
    key = os.environ.get(KEY_ENV, "").strip()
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
