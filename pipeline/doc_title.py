"""Find a document's title from its own cover page, with a model, and keep it only if the cover page really says it.

The model reads the text of the first page (already stored as chunks) and names the title. The answer is accepted only when its words appear, in order, in that page text
(letter case and spacing ignored), so a model cannot invent a title. All-capitals titles are tidied to normal capitals. Nothing here changes a requirement record: the title is saved
beside them (core/doc_titles.py).
"""
from __future__ import annotations

import difflib
import json
import logging
import re
from pathlib import Path
from typing import Optional

import ollama

from core import config, model_gateway
from core import doc_titles

log = logging.getLogger(__name__)

FIRST_PAGE_CHARS = 4000
MIN_COVER_CHARS = 600          # a first page with less text than this (a blank page, "Intentionally Blank") is read together with the next page that has text
MAX_COVER_PAGES = 3
GM_SUFFIX = " (Guidance Memorandum)"
PROMPT = """Below is the text of the first page of a government regulation or instruction. Name the document's TITLE: the subject line a reader would call it by, for example
"Cyber Incident Handling" or "DoD Antiterrorism Standards". On Air Force covers the title is usually the capitalised line or lines just before "ACCESSIBILITY:" (after the date and the series
word such as "Personnel" or "Operations"); on a memorandum it follows "SUBJECT:". Do not include the publication number, the date, the organisation or words such as "Instruction" or "Manual"
unless they are part of the title itself. Copy the title exactly as it is written on the page.

If the page is a guidance memorandum, change or supplement to ANOTHER publication, give the title of that other publication (not the memorandum's own wording) and set "guidance_memorandum" to true.
If the page has no clear title, answer with an empty title.

Answer with JSON only: {{"title": "...", "guidance_memorandum": false}}

First page:
---
{page}
---"""

_SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "nor", "of", "on", "or", "the", "to", "with"}
_ACRONYMS = {"AF", "AFI", "AFMAN", "AFPD", "DAF", "DAFI", "DAFMAN", "DAFPD", "DAFPAM", "DOD", "DODI", "DODM", "DOW", "US", "USAF", "USSF", "IT", "NIST", "CNSS", "CUI", "FOIA", "OPSEC", "COMSEC", "NC3", "RMF", "SCI", "NATO"}
_NOT_A_TITLE = re.compile(r"^(this|these|the purpose|it |in accordance|pursuant|references?\b|by order)", re.I)
_TOKEN = re.compile(r"[A-Za-z0-9]+")


def first_page_text(run_dir: Path | str, doc_key: str) -> str:
    """The cover text: the stored chunks of the first page that has any, in order. A near-empty first page (blank, "Intentionally Blank") is read together with the next pages, up to three."""
    path = Path(run_dir) / f"{doc_key}_chunks.jsonl"
    by_page: dict[int, list[str]] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                    page = int(rec.get("page_start"))
                except (ValueError, TypeError):
                    continue
                by_page.setdefault(page, []).append(str(rec.get("raw_text") or rec.get("text") or ""))
    except OSError:
        return ""
    parts: list[str] = []
    for n, page in enumerate(sorted(by_page)):
        parts.append("\n".join(by_page[page]))
        if n + 1 >= MAX_COVER_PAGES or sum(len(x) for x in parts) >= MIN_COVER_CHARS:
            break
    return "\n".join(parts)[:FIRST_PAGE_CHARS]


def _cap(word: str) -> str:
    """Capitalise a word (and each part of a hyphenated one)."""
    return re.sub(r"[A-Za-z][A-Za-z']*", lambda m: m.group(0)[:1].upper() + m.group(0)[1:].lower(), word)


def _shout(word: str) -> bool:
    core = re.sub(r"[^A-Za-z0-9]", "", word)
    return len(core) >= 3 and core.isalpha() and core.isupper() and core.upper() not in _ACRONYMS and not (word.startswith("(") and word.endswith(")"))


def tidy(title: str) -> str:
    """ALL-CAPS titles become Title Case (known acronyms, bracketed ones and codes with digits stay capitals); in a mixed-case title only a RUN of two or more capitalised words
    ("Cybersecurity COMPUTER SECURITY") is tidied, so a lone acronym such as DAFGM or CBRN is left alone."""
    title = " ".join(title.split()).strip(" .:-\"'")
    letters = [c for c in title if c.isalpha()]
    words = title.split(" ")
    if not (letters and all(c.isupper() for c in letters)):
        out, i = [], 0
        while i < len(words):
            j = i
            while j < len(words) and _shout(words[j]):
                j += 1
            if j - i >= 2:
                out.extend(_cap(w) for w in words[i:j])
                i = j
            else:
                out.append(words[i])
                i += 1
        return " ".join(out)
    out = []
    for i, w in enumerate(words):
        core = re.sub(r"[^A-Za-z0-9]", "", w)
        if core.upper() in _ACRONYMS or (w.startswith("(") and w.endswith(")") and len(core) <= 6) or any(c.isdigit() for c in core):
            out.append(w)
        elif i and core.lower() in _SMALL:
            out.append(w.lower())
        else:
            out.append(_cap(w))
    return " ".join(out)


class TitleError(Exception):
    """The model could not be asked, or its answer was unreadable (not the same as a clean 'no title here')."""


_DESIGNATION = re.compile(r"^\s*(?:[A-Za-z()]+\s+){0,7}?[A-Za-z]*\d{1,3}[\d.\-_/]*[A-Za-z]?\s*[,:\-\u2013\u2014]\s*")


def _fuzzy_window(want: list[str], toks: list) -> Optional[tuple[int, int]]:
    """The run of page words that best matches the answer when it is not word-for-word on the page (the model tidied a typo or dropped a word): at most two words differ."""
    best: tuple[float, int, int] | None = None
    for size in range(max(2, len(want) - 3), len(want) + 4):
        for i in range(0, len(toks) - size + 1):
            window = [t[0] for t in toks[i:i + size]]
            if window[0] != want[0] and window[-1] != want[-1]:
                continue
            ratio = difflib.SequenceMatcher(None, want, window, autojunk=False).ratio()
            matched = round(ratio * (len(want) + size) / 2)
            if ratio >= 0.85 and len(want) - matched <= 2 and (best is None or ratio > best[0]):
                best = (ratio, i, i + size - 1)
    return (best[1], best[2]) if best else None


def _locate(title: str, page_text: str) -> Optional[tuple[str, str, str]]:
    """(the title as the page writes it, the character after it, the earlier part of its line), or None if the page does not contain these words in this order.

    The model's own wording is never saved: the span is cut from the page, so capitals, brackets, punctuation and even the page's typos are the cover's. A leading publication number
    ("DAFPD 23-1, ...") is not part of a title and is ignored. A word that is really a label (followed by a colon on the page, such as ACCESSIBILITY:) is dropped from the end."""
    title = _DESIGNATION.sub("", title, count=1) or title
    want = [m.group(0).lower() for m in _TOKEN.finditer(title)]
    if not 1 <= len(want) <= 40:
        return None
    toks = [(m.group(0).lower(), m.start(), m.end()) for m in _TOKEN.finditer(page_text)]
    vocab = {t[0] for t in toks}
    # a word the model tidied up (a typo on the cover) is put back to the nearest word the page really has, so a corrected word at either end cannot make the match drop it
    want = [w if w in vocab or len(w) < 5 else (difflib.get_close_matches(w, vocab, n=1, cutoff=0.85) or [w])[0] for w in want]
    found = None
    for i in range(len(toks) - len(want) + 1):
        if [t[0] for t in toks[i:i + len(want)]] == want:
            found = (i, i + len(want) - 1)
            break
    if found is None and len(want) >= 4:
        found = _fuzzy_window(want, toks)
    if found is None:
        return None
    first, last = found
    while last > first and page_text[toks[last][2]:toks[last][2] + 1] == ":":
        last -= 1                      # "...Program ACCESSIBILITY:" -> the label is not part of the title
    end = toks[last][2]
    span = page_text[toks[first][1]:end]
    if span.count("(") > span.count(")") and page_text[end:end + 1] == ")":
        span += ")"                    # a bracket the title opened is closed
        end += 1
    start = toks[first][1]
    return " ".join(span.split()), page_text[end:end + 1], page_text[page_text.rfind("\n", 0, start) + 1:start][-300:]    # the rest of the line before it (so "SUBJECT:" is seen)


def find_on_page(title: str, page_text: str) -> Optional[str]:
    """The title as the page itself writes it (see _locate), or None."""
    found = _locate(title, page_text)
    return found[0] if found else None


def verified(title: str, page_text: str) -> bool:
    """The title's words appear on the page, in that order."""
    return find_on_page(title, page_text) is not None


_BOILERPLATE = re.compile(r"COMPLIANCE|BY ORDER|MANDATORY|RELEASABILITY|ACCESSIBILITY|OPR\b|CERTIFIED|SUPERSEDES|INCORPORATING|PAGES?\b|DISTRIBUTION", re.I)
_DATE_LINE = re.compile(r"^\s*\d{1,2}\s+[A-Za-z]+\s+\d{4}\b")
_MEMO_SUBJECT = re.compile(r"^\s*SUBJECT:\s*(?P<line>.+)$", re.I | re.M)
_LABEL_LINE = re.compile(r"^[A-Z][A-Za-z/ ]{1,24}:")
_BODY_START = re.compile(r"^(\(?\d+[.)]|\(?[a-zA-Z][.)]|[-\u2022*])\s")
_AFTER_NUMBER = re.compile(r"\b[A-Za-z]*\d{1,3}-?\d{2,4}[A-Za-z0-9.\-]*\s*,\s*(?P<title>.+)$")


def _subject_text(page_text: str) -> Optional[str]:
    """The SUBJECT line of a memorandum, with the lines it wraps onto (up to two, stopping at a blank line, a label such as FROM:, or the start of the body)."""
    m = _MEMO_SUBJECT.search(page_text)
    if not m:
        return None
    parts = [m.group("line").strip()]
    for ln in page_text[m.end():].split("\n")[1:3]:
        ln = ln.strip()
        if (not ln or _LABEL_LINE.match(ln) or _BODY_START.match(ln) or len(ln) > 110 or ". " in ln
                or re.match(r"(by order|this guidance|this memorandum|effective)", ln, re.I) or parts[-1].endswith(".")):
            break                  # a blank line, a label, a numbered or bulleted paragraph, a long line or a sentence is the body, not more of the subject
        parts.append(ln)
    return " ".join(parts)


def memo_title(page_text: str) -> Optional[str]:
    """For a guidance memorandum: its SUBJECT line reads "... to Department of the Air Force Instruction (DAFI) 48-122, Deployment Health", so the title is what follows the number.
    Cut from the page itself, so it cannot be invented."""
    line = _subject_text(page_text)
    if not line or "memorandum" not in line.lower():
        return None
    after = _AFTER_NUMBER.search(line)
    if not after:
        return None
    title = after.group("title").strip().rstrip(".").strip()
    return title if 2 <= len(title.split()) <= 24 else None


def cover_title(page_text: str) -> Optional[str]:
    """For an Air Force cover: the capitalised line (or wrapped lines) right before the ACCESSIBILITY: label is the title. Dates, boilerplate lines and mixed-case lines (the series word,
    such as "Personnel") are never part of it. Cut from the page itself."""
    m = re.search(r"^\s*ACCESSIBILITY\s*:", page_text, re.I | re.M)
    if not m:
        return None
    lines = [ln.strip() for ln in page_text[:m.start()].splitlines() if ln.strip()]
    taken: list[str] = []
    for ln in reversed(lines):
        letters = [c for c in ln if c.isalpha()]
        if not letters or not all(c.isupper() for c in letters) or _DATE_LINE.match(ln) or _BOILERPLATE.search(ln):
            break
        taken.append(ln)
        if len(taken) == 3:
            break
    title = " ".join(reversed(taken))
    return title if 2 <= len(title.split()) <= 24 else None


def _plausible(span: str) -> bool:
    return bool(span) and not _NOT_A_TITLE.match(span) and 2 <= len(span.split()) <= 24 and 3 <= len(span) <= 300 and any(c.isupper() for c in span)    # a heading has capitals; body text may not


def _finish(span: str, memo: bool) -> str:
    tidied = tidy(span)
    if memo and GM_SUFFIX.strip().lower() not in tidied.lower():
        tidied += GM_SUFFIX
    if len(tidied) > doc_titles.MAX_TITLE_CHARS:
        tidied = tidied[:doc_titles.MAX_TITLE_CHARS - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "\u2026"      # cut at a word, never mid-word
    return tidied


def extract_title(page_text: str, client: ollama.Client, model: str) -> Optional[str]:
    """The title, or None if the page has no clear one. Raises TitleError if the model could not be asked or answered in an unreadable way.

    The model's answer is checked against the page (see _locate). Where it gives nothing usable, two layouts that are the same on every such document are read straight from the page:
    a guidance memorandum's SUBJECT line and an Air Force cover's capitalised title line."""
    if len(page_text.strip()) < 40:
        return None
    by_rule = memo_title(page_text)                  # a guidance memorandum's SUBJECT line is read directly: the rule is exact, so the model is not asked
    if by_rule and _plausible(by_rule):
        return _finish(by_rule, True)
    try:
        response = client.generate(model=model, prompt=PROMPT.format(page=page_text), format="json", options={"temperature": 0.0, "num_predict": 160})
        answer = json.loads(response.response.strip())
        title, memo = answer.get("title", ""), answer.get("guidance_memorandum") is True
    except Exception as e:  # noqa: BLE001
        raise TitleError(type(e).__name__) from e
    if isinstance(title, str) and title.strip():
        found = _locate(title, page_text)
        if found:
            span, after, before = found
            if (after != "." or "subject" in before.lower()) and _plausible(span):      # a full stop after it on the page means a sentence of the body, unless it is the SUBJECT line
                return _finish(span, memo)
    by_rule = cover_title(page_text)
    if by_rule and _plausible(by_rule):
        return _finish(by_rule, False)
    return None


def ensure(run_dir: Path | str, doc_key: str, ollama_url: str, model: str, force: bool = False, raise_errors: bool = False) -> Optional[str]:
    """Make sure the document has a title; return it (None if none could be found). A manual title is never replaced; an existing model title is kept unless `force`.
    If the model cannot be asked, the existing title is left exactly as it is (and TitleError is raised when `raise_errors`)."""
    existing = doc_titles.read_title(run_dir, doc_key)
    if existing and (not force or doc_titles.read_source(run_dir, doc_key) == "manual"):
        return existing
    page = first_page_text(run_dir, doc_key)
    try:
        title = extract_title(page, model_gateway.client_for(config.load(), "titles", ollama_url), model)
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
