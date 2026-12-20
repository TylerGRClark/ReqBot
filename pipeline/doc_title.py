"""Find a document's title from its own cover page, with a model, and keep it only if the cover page really says it.

The model reads the text of the first page (already stored as chunks) and names the title. The answer is accepted only when its words appear, in order, in that page text
(letter case and spacing ignored), so a model cannot invent a title. All-capitals titles are tidied to normal capitals. Nothing here changes a requirement record: the title is saved
beside them (core/doc_titles.py).
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Optional

import ollama

from core import doc_titles

log = logging.getLogger(__name__)

FIRST_PAGE_CHARS = 2500
PROMPT = """Below is the text of the first page of a government regulation or instruction. Name the document's TITLE: the subject line a reader would call it by, for example
"Cyber Incident Handling" or "DoD Antiterrorism Standards". Do not include the publication number, the date, the organisation or words such as "Instruction" or "Manual" unless they are part of
the title itself. Copy the title exactly as it is written on the page. If the page has no clear title, answer with an empty title.

Answer with JSON only: {{"title": "..."}}

First page:
---
{page}
---"""

_SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "nor", "of", "on", "or", "the", "to", "with"}
_ACRONYMS = {"AF", "AFI", "AFMAN", "AFPD", "DAF", "DAFI", "DAFMAN", "DAFPD", "DAFPAM", "DOD", "DODI", "DODM", "DOW", "US", "USAF", "USSF", "IT", "NIST", "CNSS", "CUI", "FOIA", "OPSEC", "COMSEC", "NC3", "RMF", "SCI", "NATO"}
_NOT_A_TITLE = re.compile(r"^(this|these|the purpose|it |in accordance|pursuant|references?\b|by order)", re.I)
_TOKEN = re.compile(r"[A-Za-z0-9]+")


def first_page_text(run_dir: Path | str, doc_key: str) -> str:
    """The cover page's text: the stored chunks that start on page 1, in order, up to a limit."""
    path = Path(run_dir) / f"{doc_key}_chunks.jsonl"
    parts: list[str] = []
    total = 0
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("page_start") not in (1, "1"):
                    if parts:
                        break
                    continue
                text = str(rec.get("raw_text") or rec.get("text") or "")
                parts.append(text)
                total += len(text)
                if total >= FIRST_PAGE_CHARS:
                    break
    except OSError:
        return ""
    return "\n".join(parts)[:FIRST_PAGE_CHARS]


def tidy(title: str) -> str:
    """ALL-CAPS titles become Title Case (known acronyms and short bracketed ones stay capitals); mixed-case titles are left exactly as written."""
    title = " ".join(title.split()).strip(" .:-\"'")
    letters = [c for c in title if c.isalpha()]
    if not (letters and all(c.isupper() for c in letters)):
        # mixed case, but with a run of capitals inside ("Cybersecurity COMPUTER SECURITY"): the shouting words are tidied, the acronyms and short ones are not
        words = []
        for w in title.split(" "):
            core = re.sub(r"[^A-Za-z0-9]", "", w)
            shout = len(core) >= 4 and core.isalpha() and core.isupper() and core.upper() not in _ACRONYMS
            words.append(w[:1] + w[1:].lower() if shout else w)
        return " ".join(words)
    out = []
    for i, w in enumerate(title.split(" ")):
        core = re.sub(r"[^A-Za-z0-9]", "", w)
        if core.upper() in _ACRONYMS or (w.startswith("(") and w.endswith(")") and len(core) <= 6) or any(c.isdigit() for c in core):
            out.append(w)
        elif i and core.lower() in _SMALL:
            out.append(w.lower())
        else:
            out.append(w[:1].upper() + w[1:].lower())
    return " ".join(out)


class TitleError(Exception):
    """The model could not be asked, or its answer was unreadable (not the same as a clean 'no title here')."""


def _locate(title: str, page_text: str) -> Optional[tuple[str, str]]:
    """The title as the page itself writes it, or None if the page does not contain these words in this order.

    The model's own wording is never saved: the span is cut from the page, so capitals, brackets and punctuation are the cover's. A word that is really a label (followed by a colon on the
    page, such as ACCESSIBILITY:) is dropped from the end."""
    want = [m.group(0).lower() for m in _TOKEN.finditer(title)]
    if not 1 <= len(want) <= 30:
        return None
    toks = [(m.group(0).lower(), m.start(), m.end()) for m in _TOKEN.finditer(page_text)]
    for i in range(len(toks) - len(want) + 1):
        if [t[0] for t in toks[i:i + len(want)]] == want:
            first, last = i, i + len(want) - 1
            while last > first and page_text[toks[last][2]:toks[last][2] + 1] == ":":
                last -= 1                      # "...Program ACCESSIBILITY:" -> the label is not part of the title
            end = toks[last][2]
            span = page_text[toks[first][1]:end]
            if span.count("(") > span.count(")") and page_text[end:end + 1] == ")":
                span += ")"                    # a bracket the title opened is closed
                end += 1
            return " ".join(span.split()), page_text[end:end + 1]
    return None


def find_on_page(title: str, page_text: str) -> Optional[str]:
    """The title as the page itself writes it (see _locate), or None."""
    found = _locate(title, page_text)
    return found[0] if found else None


def verified(title: str, page_text: str) -> bool:
    """The title's words appear on the page, in that order."""
    return find_on_page(title, page_text) is not None


def extract_title(page_text: str, client: ollama.Client, model: str) -> Optional[str]:
    """The title, or None if the page has no clear one. Raises TitleError if the model could not be asked or answered in an unreadable way."""
    if len(page_text.strip()) < 40:
        return None
    try:
        response = client.generate(model=model, prompt=PROMPT.format(page=page_text), format="json", options={"temperature": 0.0, "num_predict": 120})
        title = json.loads(response.response.strip()).get("title", "")
    except Exception as e:  # noqa: BLE001
        raise TitleError(type(e).__name__) from e
    if not isinstance(title, str) or not title.strip() or title.strip().endswith("."):
        return None
    found = _locate(title, page_text)
    if not found:
        return None
    span, after = found
    if after == "." or _NOT_A_TITLE.match(span) or not 2 <= len(span.split()) <= 24 or not 3 <= len(span) <= doc_titles.MAX_TITLE_CHARS:
        return None          # a sentence of the page's body (it ends in a full stop there), not a heading
    return tidy(span)


def ensure(run_dir: Path | str, doc_key: str, ollama_url: str, model: str, force: bool = False, raise_errors: bool = False) -> Optional[str]:
    """Make sure the document has a title; return it (None if none could be found). A manual title is never replaced; an existing model title is kept unless `force`.
    If the model cannot be asked, the existing title is left exactly as it is (and TitleError is raised when `raise_errors`)."""
    existing = doc_titles.read_title(run_dir, doc_key)
    if existing and (not force or doc_titles.read_source(run_dir, doc_key) == "manual"):
        return existing
    page = first_page_text(run_dir, doc_key)
    try:
        title = extract_title(page, ollama.Client(host=ollama_url), model)
    except TitleError as e:
        log.warning("Title extraction failed (%s)", e)
        if raise_errors:
            raise
        return existing
    if title:
        doc_titles.write_title(run_dir, doc_key, title, "first_page", model)
    elif force and existing:
        doc_titles.sidecar_path(run_dir, doc_key).unlink(missing_ok=True)     # looked again and the old model title no longer holds up: better none than a wrong one
    return title
