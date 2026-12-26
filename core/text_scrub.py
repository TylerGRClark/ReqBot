"""Removing characters a reader cannot see from text read out of an untrusted PDF (docs/plans/HOSTILE_PDF_INTAKE_PLAN.md, section 4).

Invisible characters can hide instructions for a model (the Unicode "tag" block spells ASCII letters invisibly), reverse the displayed order of text (bidirectional
overrides), or split a word so a check misses it (zero-width characters). They have no place in a requirement's wording, so they are removed before chunking.

Deliberately NOT done: Unicode compatibility normalization (NFKC), which the research suggests. It would turn a trademark sign into "TM", a superscript two into "2" and an
ellipsis into three dots, so a quote would no longer match the source page. ReqBot's value is exact wording; only characters that cannot be seen are removed. Soft hyphens,
zero-width joiners and non-joiners (needed in some scripts) and ordinary control whitespace (tab, newline, carriage return) are kept.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Control characters (C0, DEL and C1) other than tab, newline and carriage return.
_CONTROLS = "".join(chr(c) for c in (*range(0x00, 0x20), *range(0x7F, 0xA0)) if chr(c) not in "\t\n\r")

# Code points removed. Each is invisible or only changes display direction.
_PATTERN = re.compile(
    "[\U000E0000-\U000E007F"     # Unicode "tag" characters (invisible ASCII)
    "\u202A\u202B\u202C\u202D\u202E"   # bidirectional embedding / override
    "\u2066-\u2069"              # bidirectional isolates
    "\u200E\u200F\u061C"        # left-to-right / right-to-left / Arabic letter marks
    "\u200B\u2060\uFEFF\u180E"   # zero-width space, word joiner, byte-order mark in text, Mongolian vowel separator
    + re.escape(_CONTROLS) +
    "]")


def scrub(text: str) -> tuple[str, int]:
    """(clean text, number of characters removed). Text with nothing to remove is returned unchanged (the same object)."""
    clean, n = _PATTERN.subn("", text) if text else (text, 0)
    return (clean, n) if n else (text, 0)


@dataclass
class ScrubReport:
    items_changed: int = 0
    characters_removed: int = 0
    examples: list[str] = field(default_factory=list)   # a few "U+XXXX x N" summaries for the log, never the surrounding text

    def note(self, removed_codepoints: dict[int, int]) -> None:
        if len(self.examples) < 5:
            self.examples.append(", ".join(f"U+{cp:04X} x{n}" for cp, n in sorted(removed_codepoints.items())))


def _scrub_attr(obj: Any, name: str, report: ScrubReport | None) -> None:
    value = getattr(obj, name, None)
    if not isinstance(value, str):
        return
    clean, removed = scrub(value)
    if removed and report is None:      # a second copy of text already counted (the original-text field): clean it, do not count it again
        setattr(obj, name, clean)
    elif removed:
        counts: dict[int, int] = {}
        for m in _PATTERN.finditer(value):
            counts[ord(m.group())] = counts.get(ord(m.group()), 0) + 1
        report.items_changed += 1
        report.characters_removed += removed
        report.note(counts)
        setattr(obj, name, clean)


def scrub_document(doc: Any) -> ScrubReport:
    """Scrub, in place, the text of every text item and table cell of a DoclingDocument. Returns what was done (counts only, no document text)."""
    report = ScrubReport()
    for item in getattr(doc, "texts", None) or []:
        _scrub_attr(item, "text", report)
        _scrub_attr(item, "orig", None)
    for table in getattr(doc, "tables", None) or []:
        data = getattr(table, "data", None)
        for cell in getattr(data, "table_cells", None) or []:
            _scrub_attr(cell, "text", report)
    return report
