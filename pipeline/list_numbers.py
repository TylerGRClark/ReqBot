"""Put paragraph numbers back where the rest of ReqBot reads them: at the start of the item's own text.

docling 2.159.2 with the PDFium backend differs from the measured 2.94.0 output in two ways that made checklist rows cite the wrong paragraph:
  - a number it recognizes ("4.7.1.") is moved off the item into `marker`, and only the text is read downstream, so the number was lost;
  - PDFium sometimes leaves a space before the full stop or bracket of a marker ("c .", "7 ."), which is then not recognized and another number gets printed in front.
Only the item's `text` and `marker` are touched, and only for things shaped like a paragraph marker. Words are never changed.
"""
import re

_NUMBER = r"(?:[A-Z]{0,2}\d+(?:\.\d+)*|[A-Za-z]|(?P<d>[a-z])(?P=d))"         # one letter, or a doubled one ("aa"); never a word such as "No"
_MARKER = re.compile(rf"^\(?{_NUMBER}[.)]$")                      # "4.7.1."  "c."  "(3)"  "a)"; a bullet ("-", "•") does not match
_SPACED = re.compile(rf"^(\(?{_NUMBER}) +(?P<end>[.)])(?=\s|$)")         # "c . Ensure", "7 . DIRECTOR", "(3 ) The"


def restore(doc) -> int:
    """Edit the document in place; returns how many items changed."""
    changed = 0
    if not hasattr(doc, "iterate_items"):
        return 0
    for item, _level in doc.iterate_items():
        text = getattr(item, "text", None)
        if not isinstance(text, str):
            continue
        new = _SPACED.sub(lambda m: m.group(1) + m.group("end"), text)
        marker = (getattr(item, "marker", None) or "").strip()
        marker = re.sub(r" +([.)])$", r"\1", marker)
        if _MARKER.match(marker):
            if not (new == marker or new.startswith(marker + " ")):   # "1." is not already in "1.5 seconds ..."
                new = f"{marker} {new}"
            item.marker = ""
            if hasattr(item, "enumerated"):
                item.enumerated = False
        if new != text:
            item.text = new
            changed += 1
    return changed
