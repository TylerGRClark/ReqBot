"""Put back hyphens the PDF reader drops at a line end.

A publication that breaks "data-driven" after its hyphen comes out of the reader as "datadriven", so a quoted requirement no longer matches the page. The PDF's own
text layer still holds the hyphen. A word is restored only when the PDF printed it split after a hyphen AND never prints it as one word; only the hyphen is added back.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Iterable, Optional

log = logging.getLogger(__name__)

# pdfium reports a hyphen that ends a line as U+0002 or U+FFFE, and sometimes leaves the hyphen itself before the line break.
_END_MARKS = re.compile("[\u0002\ufffe]\\s*")
_BROKEN = re.compile(r"(?<![A-Za-z])([A-Za-z]+)-[ \t]*\r?\n\s*([A-Za-z]+)")


def broken_words(page_texts: Iterable[str]) -> dict[str, str]:
    """{the word as the reader writes it: the word as printed}, for every word the pages split after a hyphen and never write as one word."""
    text = _END_MARKS.sub("-\n", "\n".join(page_texts))
    found = {}
    for first, second in _BROKEN.findall(text):
        # "on- and off-duty": a suspended hyphen keeps its space.
        found[first + second] = f"{first}- {second}" if second.lower() in ("and", "or") else f"{first}-{second}"
    if not found:
        return {}
    written = set(re.findall(r"[A-Za-z]+", text.lower()))
    return {joined: printed for joined, printed in found.items() if joined.lower() not in written}


def _page_texts(pdf_path: Path, max_pages: Optional[int]) -> list[str]:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        count = min(len(pdf), max_pages) if max_pages else len(pdf)
        return [pdf[i].get_textpage().get_text_range() for i in range(count)]
    finally:
        pdf.close()


def apply(doc: Any, words: dict[str, str]) -> int:
    """Restore the words in every text item and table cell of the document. Returns how many were restored."""
    if not words:
        return 0
    pattern = re.compile(r"(?<![A-Za-z])(" + "|".join(sorted(map(re.escape, words), key=len, reverse=True)) + r")(?![A-Za-z])")
    holders = list(getattr(doc, "texts", None) or [])
    for table in getattr(doc, "tables", None) or []:
        holders.extend(table.data.table_cells)
    count = 0
    for holder in holders:
        text = getattr(holder, "text", "")
        fixed, n = pattern.subn(lambda m: words[m.group(1)], text)
        if n:
            holder.text = fixed
            count += n
    return count


def restore(doc: Any, pdf_path: Path, max_pages: Optional[int] = None) -> int:
    """Restore dropped line-end hyphens from the PDF's text layer. A PDF the text layer cannot be read from is left as the reader gave it."""
    try:
        words = broken_words(_page_texts(pdf_path, max_pages))
    except Exception as e:  # the repair is a nicety: never the reason a document fails to be read
        log.warning("Could not check the PDF for line-end hyphens (%s)", e)
        return 0
    return apply(doc, words)
