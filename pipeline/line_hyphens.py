"""Put back hyphens the PDF reader drops at a line end.

A publication that breaks "data-driven" after its hyphen comes out of the reader as "datadriven", so a quoted requirement no longer matches the page. The PDF's own
text layer still holds the hyphen. A word is restored only when the PDF printed it split after a hyphen, never prints it as one word, and there is a further sign the hyphen belongs to the word
(written that way elsewhere, a prefix such as "non", both halves words in their own right). Anything doubtful is left as it was; only the hyphen is added back.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Iterable, Optional

log = logging.getLogger(__name__)

# pdfium reports a hyphen that ends a line as U+0002 or U+FFFE, and sometimes leaves the hyphen itself before the line break.
_END_MARKS = re.compile("[\u0002\ufffe]\\s*")
_PREFIXES = frozenset("anti cross multi non self semi well".split())     # beginnings that take a hyphen in these publications
_BROKEN = re.compile(r"(?<![A-Za-z])([A-Za-z]+)-[ \t]*\r?\n\s*([A-Za-z]+)")


def broken_words(page_texts: Iterable[str]) -> dict[str, str]:
    """{the word as the reader writes it: the word as printed}, for every word the pages split after a hyphen, never write as one word, and give reason to think the
    hyphen is part of the word (rather than a typesetter breaking an ordinary word in two)."""
    text = _END_MARKS.sub("-\n", "\n".join(page_texts))
    pairs = _BROKEN.findall(text)
    if not pairs:
        return {}
    lower = text.lower()
    written = set(re.findall(r"[a-z]+", lower))
    hyphenated = set(re.findall(r"[a-z]+-[a-z]+", lower))     # written with the hyphen in mid-line
    alone = set(re.findall(r"(?<![a-z-])[a-z]+(?![a-z]|-)", lower))   # written as a word of its own
    found = {}
    for first, second in pairs:
        a, b = first.lower(), second.lower()
        if a + b in written:
            continue
        lexical = (f"{a}-{b}" in hyphenated or a in _PREFIXES or len(a) == 1 or (first.isupper() and second.isupper())
                   or (len(a) > 1 and a in alone and b in alone))
        if lexical:
            # "on- and off-duty": a suspended hyphen keeps its space.
            found[first + second] = f"{first}- {second}" if b in ("and", "or") else f"{first}-{second}"
    return found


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
