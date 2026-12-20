"""A document's title: a small file beside its requirements, read by the library listing.

`<doc_key>_title.json` sits in the document's run folder next to `<doc_key>_requirements_normalized.jsonl`:

    {"title": "Cyber Incident Handling", "source": "first_page", "model": "qwen2.5:14b"}

`source` is "first_page" for a title found by the model and checked against the cover page text, or "manual" for one a person typed (a manual title is never overwritten). Nothing in the
requirement records themselves changes. No title means the listing shows none and callers fall back to the file name.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

MAX_TITLE_CHARS = 200


def sidecar_path(run_dir: Path | str, doc_key: str) -> Path:
    return Path(run_dir) / f"{doc_key}_title.json"


def read_title(run_dir: Path | str, doc_key: str) -> Optional[str]:
    """The saved title, or None (missing, unreadable, empty, or not plain text)."""
    try:
        data = json.loads(sidecar_path(run_dir, doc_key).read_text(encoding="utf-8"))
        title = data.get("title")
    except (OSError, ValueError, AttributeError):
        return None
    if isinstance(title, str) and 0 < len(title.strip()) <= MAX_TITLE_CHARS:
        return title.strip()
    return None


def read_source(run_dir: Path | str, doc_key: str) -> Optional[str]:
    try:
        return json.loads(sidecar_path(run_dir, doc_key).read_text(encoding="utf-8")).get("source")
    except (OSError, ValueError, AttributeError):
        return None


def write_title(run_dir: Path | str, doc_key: str, title: str, source: str, model: str = "") -> Path:
    """Save a title (atomic replace)."""
    title = " ".join(str(title).split())[:MAX_TITLE_CHARS]
    if not title:
        raise ValueError("empty title")
    path = sidecar_path(run_dir, doc_key)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps({"title": title, "source": source, "model": model}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return path
