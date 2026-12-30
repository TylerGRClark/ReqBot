"""Rejoin a sentence that a page break cut in two.

A sentence that runs over the page is often read as two items, the second a list item of its own ("... 100% vehicle" | "inspections) or ..."), and each half
is then quoted as if it were whole. Two items are joined only when all of this holds: the second starts on the very next page, the first stops without end
punctuation, the second has no number or bullet letter of its own and starts in lower case. Within a page nothing is joined (that is what lists look like).
"""
import re

_OPEN_END = re.compile(r"[A-Za-z0-9,%-]$")
_OWN_MARKER = re.compile(r"^\(?[A-Za-z0-9]{1,3}[.)]\s")
_BODY = ("text", "list_item", "paragraph")
_SUSPENDED = re.compile(r"(?:and|or)(?=\s|$)")                # "on-" | "and off-duty": the hyphen stays and so does the space
_FURNITURE = ("page_header", "page_footer", "footnote")
_BARRIERS = ("table", "picture", "document_index")
_MIN_WORDS = 5                                  # a shorter open-ended line is a heading or a table label, not half a sentence


def _label(item) -> str:
    return str(getattr(item, "label", "")).split(".")[-1].lower()


def _continues(first, second) -> bool:
    a, b = first.text.rstrip(), second.text.lstrip()
    if _label(first) not in _BODY or _label(second) not in _BODY or not first.prov or not second.prov:
        return False
    if second.prov[0].page_no != first.prov[-1].page_no + 1 or (getattr(second, "marker", "") or "").strip():
        return False
    return bool(_OPEN_END.search(a) and len(a.split()) >= _MIN_WORDS and b[:1].islower() and not _OWN_MARKER.match(b))


def restore(doc) -> int:
    """Edit the document in place; returns how many sentences were rejoined."""
    if not hasattr(doc, "delete_items"):
        return 0
    joined, previous = [], None
    for item, _ in doc.iterate_items():                              # reading order, so that nothing between the two halves is jumped over
        if _label(item) in _FURNITURE:
            continue
        if _label(item) in _BARRIERS:
            previous = None
            continue
        if not (getattr(item, "text", "") or "").strip():
            continue
        if previous is not None and _continues(previous, item):
            head = previous.text.rstrip()
            tail = item.text.lstrip()
            previous.text = head + ("" if head.endswith("-") and not _SUSPENDED.match(tail) else " ") + tail
            previous.prov = list(previous.prov) + list(item.prov)      # the quote now sits on both pages
            joined.append(item)
        else:
            previous = item
    if joined:
        doc.delete_items(node_items=joined)
    return len(joined)
