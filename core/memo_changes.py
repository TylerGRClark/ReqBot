"""Which paragraphs of a publication its own guidance memorandum (the pages in front of it) rewrites or deletes. Read by rule from the memorandum's instructions
("(CHANGE) ... rewriting paragraph 1.1.1. to read", "(DELETE) Chapter 3, ... in its entirety"); no model, nothing stored, nothing re-ingested.

It speaks only when it can be sure where the memorandum ends and the publication begins, and only for that explicit wording. Other memorandum styles get no note:
a missing note is the behaviour ReqBot has always had; a wrong one would mislead.
"""
import json
import logging
import re
from pathlib import Path

from core.artifact_resolver import resolve_latest_requirement_files

log = logging.getLogger(__name__)
_cache: dict[tuple[str, float], dict] = {}   # (chunk file, its modification time) -> memo_changes(), so a search reads a document once

_INSTRUCTION = re.compile(r"\((CHANGE|ADD|DELETE)\)", re.IGNORECASE)
_NUMBER = r"([A-Z]?\d+(?:\.\d+)+)"
# the ways DAF memoranda name the paragraph they change: "rewriting paragraph 1.1.1.", "Change to para 12.2.4.", "A12.1. has been changed", "... in paragraph 12.1."
_PARAGRAPH = (
    re.compile(rf"\b(?:rewrit\w+|change|delete)\)?\s+(?:to\s+)?(?:paragraph|para\.?)\s+{_NUMBER}", re.IGNORECASE),
    re.compile(rf"\)\s*{_NUMBER}\.?\s+(?:has|have)\s+been\s+(?:changed|rewritten|deleted)", re.IGNORECASE),
    re.compile(rf"\b(?:change|rewrit\w+)\b[^\n]{{0,80}}?\bin\s+(?:paragraph|para\.?)\s+{_NUMBER}", re.IGNORECASE),
)
_CHAPTER = re.compile(r"\((DELETE|ADD)\)\s*Chapter\s+(\d+)\b", re.IGNORECASE)
_COVER = "BY ORDER OF THE"


def _text(chunk: dict) -> str:
    return chunk.get("raw_text") or chunk.get("text") or ""


def memo_changes(chunks: list[dict]) -> dict:
    """{"base_page": first page of the publication itself or None, "paragraphs": {"1.1.1": ("rewrites"|"deletes", page)}, "chapters": {"3": ("deletes"|"replaces", page)}}"""
    empty = {"base_page": None, "paragraphs": {}, "chapters": {}}
    base_page = min((c["page_start"] for c in chunks if (c.get("page_start") or 0) > 1 and _COVER in _text(c).upper()), default=None)
    if base_page is None:
        return empty
    paragraphs: dict[str, tuple[str, int]] = {}
    chapters: dict[str, int] = {}
    added: set[str] = set()
    for chunk in chunks:
        page = chunk.get("page_start") or 0
        if not 0 < page < base_page:
            continue
        text = _text(chunk)
        marks = list(_INSTRUCTION.finditer(text))
        for i, mark in enumerate(marks):
            piece = text[mark.start(): marks[i + 1].start() if i + 1 < len(marks) else len(text)]
            head = piece.split("to read", 1)[0][:200]     # the instruction, not the new wording it quotes
            found = next((m for m in (p.search(head) for p in _PARAGRAPH) if m), None)
            if found and mark.group(1).upper() != "ADD":
                paragraphs.setdefault(found.group(1), ("deletes" if mark.group(1).upper() == "DELETE" else "rewrites", page))
            chapter = _CHAPTER.match(piece)
            if chapter and chapter.group(1).upper() == "DELETE":
                chapters.setdefault(chapter.group(2), page)
            elif chapter:
                added.add(chapter.group(2))
    return {"base_page": base_page, "paragraphs": paragraphs,
            "chapters": {n: ("replaces" if n in added else "deletes", page) for n, page in chapters.items()}}


def memo_note(changes: dict, citation: str, page: int | None) -> str:
    """The sentence to show beside a row of the publication that the memorandum changes, else "". A rewritten paragraph is matched exactly (its sub-paragraphs may
    stand); a deleted paragraph or chapter covers everything in it. Rows from the memorandum's own pages get no note."""
    if not changes.get("base_page") or not page or page < changes["base_page"]:
        return ""
    number = re.sub(r"\s*\(inferred\)\s*$", "", str(citation or "").strip()).rstrip(".")
    if not number:
        return ""
    table = re.match(r"(?:Table|Figure)\s+(\d+)\.\d+", number, re.IGNORECASE)   # a row from a table or figure is numbered by its chapter
    named = number if number in changes["paragraphs"] else ""
    if not named:   # a deleted paragraph takes its sub-paragraphs with it; a rewritten one does not
        parts = number.split(".")
        named = next((p for p in (".".join(parts[:n]) for n in range(len(parts) - 1, 1, -1)) if changes["paragraphs"].get(p, ("",))[0] == "deletes"), "")
    if named:
        verb, memo_page = changes["paragraphs"][named]
        return f"The guidance memorandum in front of this publication {verb} paragraph {named} (p. {memo_page}). Check the memorandum before using this wording."
    chapter = table.group(1) if table else number.split(".")[0]
    if "." in number and chapter in changes["chapters"]:
        verb, memo_page = changes["chapters"][chapter]
        return f"The guidance memorandum in front of this publication {verb} Chapter {chapter} (p. {memo_page}). Check the memorandum before using this wording."
    return ""


def _changes_for(chunk_file: Path) -> dict:
    key = (str(chunk_file), chunk_file.stat().st_mtime)
    if key not in _cache:
        lines = chunk_file.read_text(encoding="utf-8").splitlines()
        _cache[key] = memo_changes([json.loads(line) for line in lines if line.strip()])
    return _cache[key]


def annotate(results: list[dict], processed_dir: Path) -> None:
    """Add `memo_note` to search results the publication's memorandum changes. A label only: nothing is removed or reordered, and any problem leaves results as they were."""
    try:
        files = resolve_latest_requirement_files(Path(processed_dir))
    except Exception as e:  # noqa: BLE001 -- never fail a search over a note
        log.debug("No memorandum notes: %s", e)
        return
    for result in results:
        key = Path(str(result.get("source_pdf") or "")).stem
        path = files.get(key)
        if path is None:
            continue
        try:
            note = memo_note(_changes_for(path.parent / f"{key}_chunks.jsonl"), result.get("citation") or result.get("source_ref") or "", result.get("page_start"))
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.debug("No memorandum note for %s: %s", key, e)
            continue
        if note:
            result["memo_note"] = note
