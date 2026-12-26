"""Finding text in a PDF that a reader cannot see (docs/plans/HOSTILE_PDF_INTAKE_PLAN.md, section 3). No model, no network: it reads the page's own drawing instructions.

A person looking at the page sees the visible text; a text extractor sees all of it. Text drawn invisibly, in the page's own color, too small to read, or off the page
is how instructions for a model are hidden in a document. This audit lists such text per page so a document that hides some can be refused with a plain reason.

REPORT-ONLY: nothing here drops a document. Wiring it into ingest, and the rule for when to refuse, wait for a review of what it finds on real documents.
Text over a picture or a filled shape is not flagged as "same color as the page", and invisible text on a page that is one full-page picture is a scan's OCR layer, not a hiding place.

Known limit: a page that is one full-page picture is trusted to carry an OCR text layer, so invisible text under a forged "scan" is not reported. Catching that needs the
picture read back by OCR and compared with the text layer, which this tool does not do; the model-facing defense (document text is data, never instructions) covers it.

Run on one or more files: `python -m pipeline.hidden_text a.pdf b.pdf`. Run it in the sealed reader, never in the web process.
"""
from __future__ import annotations

import argparse
import ctypes
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

MIN_VISIBLE_POINTS = 2.0          # text whose drawn height is under this is unreadable
NEAR_WHITE = 245                  # each color channel at or above this counts as white
FULL_PAGE_IMAGE_SHARE = 0.80      # an image covering this much of the page makes it a scan
RENDER_MODE_INVISIBLE = 3

REASON_INVISIBLE = "invisible_render_mode"
REASON_SAME_COLOR = "same_color_as_page"
REASON_TRANSPARENT = "fully_transparent"
REASON_TOO_SMALL = "too_small_to_read"
REASON_OFF_PAGE = "outside_the_page"

_SENTENCES = {
    REASON_INVISIBLE: "text set to be invisible",
    REASON_SAME_COLOR: "text drawn in the page's own color (white on white)",
    REASON_TRANSPARENT: "fully transparent text",
    REASON_TOO_SMALL: "text too small to read",
    REASON_OFF_PAGE: "text placed outside the visible page",
}


REASONS = (REASON_INVISIBLE, REASON_SAME_COLOR, REASON_TRANSPARENT, REASON_TOO_SMALL, REASON_OFF_PAGE)


@dataclass
class Finding:
    page: int                       # 1-based
    reason: str
    characters: int
    sample: str = ""                # for the admin's eyes only; hostile text, never shown to customers or fed to a model


@dataclass
class HiddenTextReport:
    pages_checked: int = 0
    findings: list[Finding] = field(default_factory=list)
    truncated: bool = False         # more findings existed than were kept

    def aggregated(self) -> "HiddenTextReport":
        """One finding per page and reason (characters added up), so the size of a report is bounded by pages x reasons however much text a file hides."""
        merged: dict[tuple[int, str], Finding] = {}
        for f in self.findings:
            key = (f.page, f.reason)
            if key in merged:
                merged[key].characters += f.characters
            else:
                merged[key] = Finding(f.page, f.reason, f.characters, f.sample)
        return HiddenTextReport(self.pages_checked, list(merged.values()), self.truncated)

    @property
    def hidden_characters(self) -> int:
        return sum(f.characters for f in self.findings)

    def summary(self) -> str:
        """A plain sentence with no document text, safe to show to the person who uploaded the file."""
        if not self.findings:
            return "No hidden text found."
        parts = []
        for reason in _SENTENCES:
            hits = [f for f in self.findings if f.reason == reason]
            if hits:
                pages = sorted({f.page for f in hits})
                where = ", ".join(str(p) for p in pages[:5]) + (" and more" if len(pages) > 5 else "")
                parts.append(f"{_SENTENCES[reason]} ({sum(f.characters for f in hits)} characters; page {where})")
        return "This PDF contains text a reader cannot see: " + "; ".join(parts) + (" (and more not listed)" if self.truncated else "") + "."


def _overlaps(a: tuple, b: tuple) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _text_of(raw, text_obj, textpage) -> str:
    # pdfium counts this buffer in BYTES (UTF-16LE with a two-byte terminator), for both the size it returns and the length it is given.
    needed = raw.FPDFTextObj_GetText(text_obj, textpage, None, 0)
    if needed <= 2:
        return ""
    buf = ctypes.create_string_buffer(needed)
    raw.FPDFTextObj_GetText(text_obj, textpage, ctypes.cast(buf, ctypes.POINTER(ctypes.c_ushort)), needed)
    return buf.raw[: needed - 2].decode("utf-16le", errors="replace")


def _printable(s: str, limit: int = 40) -> str:
    return "".join(c if c.isprintable() else "?" for c in s.strip())[:limit]


def audit_pdf(path: Path | str, max_pages: Optional[int] = None) -> HiddenTextReport:
    """Audit one PDF. Raises whatever the PDF library raises for a file that does not open."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    report = HiddenTextReport()
    pdf = pdfium.PdfDocument(str(path))
    try:
        total = len(pdf)
        for index in range(total if not max_pages else min(total, max_pages)):
            page = pdf[index]
            textpage = page.get_textpage()
            try:
                box = page.get_cropbox() or page.get_mediabox()
                page_area = max((box[2] - box[0]) * (box[3] - box[1]), 1.0)
                texts, others = [], []
                for obj, anc in _walk(page, raw):
                    if obj.type == raw.FPDF_PAGEOBJ_TEXT:
                        texts.append((obj, anc))
                    elif obj.type in (raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_PATH, raw.FPDF_PAGEOBJ_SHADING):
                        others.append((obj, anc))
                scan = any(o.type == raw.FPDF_PAGEOBJ_IMAGE and _area(_clip(_page_bounds(o, a), box)) >= FULL_PAGE_IMAGE_SHARE * page_area for o, a in others)
                backdrops = [_page_bounds(o, a) for o, a in others if _paints_area(raw, o)]
                for obj, anc in texts:
                    text = _text_of(raw, obj.raw, textpage.raw)
                    count = sum(1 for c in text if not c.isspace())
                    if not count:
                        continue
                    reason = _classify(raw, obj, _page_bounds(obj, anc), _drawn_size(raw, obj, anc), box, backdrops, scan)
                    if reason:
                        report.findings.append(Finding(index + 1, reason, count, _printable(text)))
            finally:
                textpage.close()
                page.close()
            report.pages_checked += 1
    finally:
        pdf.close()
    return report


def _clip(b: tuple, box: tuple) -> tuple:
    """The part of bounds `b` inside the page box (empty if none)."""
    return (max(b[0], box[0]), max(b[1], box[1]), min(b[2], box[2]), min(b[3], box[3]))


def _paints_area(raw, obj) -> bool:
    """Whether a non-text object puts something a person can see behind text: a picture, a shading, or a filled, non-transparent shape. An outline or an empty or
    transparent shape leaves the page's own color showing, so white text inside it is still white on white."""
    if obj.type in (raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_SHADING):
        return True
    if obj.type != raw.FPDF_PAGEOBJ_PATH:
        return False
    fill, stroke = ctypes.c_int(), ctypes.c_int()
    if not raw.FPDFPath_GetDrawMode(obj.raw, ctypes.byref(fill), ctypes.byref(stroke)) or not fill.value:
        return False
    r, g, b, a = (ctypes.c_uint() for _ in range(4))
    return not raw.FPDFPageObj_GetFillColor(obj.raw, *map(ctypes.byref, (r, g, b, a))) or a.value > 0


def _area(b: tuple) -> float:
    return max(b[2] - b[0], 0.0) * max(b[3] - b[1], 0.0)


MAX_FORM_DEPTH = 6


def _walk(page, raw, ancestor=None, form=None, level=0):
    """Yield (object, matrix of the Form XObjects it sits inside) for everything on the page, descending into forms ourselves.

    pdfium reports an object inside a form in the form's own coordinates, and the form's matrix is on the form object one level up, so a form drawn at 0.01 scale would
    otherwise hide that its text is tiny, and a form shifted off the page would hide that its text is off it."""
    import pypdfium2 as pdfium
    ancestor = ancestor if ancestor is not None else pdfium.PdfMatrix()
    for obj in page.get_objects(max_depth=0, form=form, level=level):     # max_depth=0: this level only; recursion is ours
        yield obj, ancestor
        if obj.type == raw.FPDF_PAGEOBJ_FORM and level < MAX_FORM_DEPTH:
            yield from _walk(page, raw, obj.get_matrix().multiply(ancestor), obj.raw, level + 1)


def _page_bounds(obj, ancestor) -> tuple:
    """(left, bottom, right, top) of an object in page coordinates."""
    return ancestor.on_rect(*obj.get_bounds())


def _drawn_size(raw, obj, ancestor) -> float:
    """The size the text is actually drawn at on the page: the font size times the vertical scale of its matrix combined with its forms' matrices (rotation and shear
    included; the vertical basis vector of a matrix is (c, d)). A 1-point font scaled up 12 times is a 12-point font. Not the bounding box: a hyphen has a tiny box at any size."""
    size = ctypes.c_float()
    if not raw.FPDFTextObj_GetFontSize(obj.raw, ctypes.byref(size)):
        return MIN_VISIBLE_POINTS
    m = obj.get_matrix().multiply(ancestor)
    return abs(size.value) * (m.c ** 2 + m.d ** 2) ** 0.5


_FILL_MODES = {0, 2, 4, 6}        # PDF text render modes that paint the glyph's fill
_STROKE_MODES = {1, 2, 5, 6}      # ... and its outline. Modes 3 (nothing) and 7 (clip only) paint neither.


def _paint_state(raw, getter, obj, backdrop: bool) -> str:
    """'ok' (a person can see it), 'transparent' or 'white' for one paint operation."""
    r, g, b, a = (ctypes.c_uint() for _ in range(4))
    if not getter(obj.raw, *map(ctypes.byref, (r, g, b, a))):
        return "ok"
    if a.value == 0:
        return "transparent"
    if min(r.value, g.value, b.value) >= NEAR_WHITE and not backdrop:
        return "white"
    return "ok"


def _classify(raw, obj, bounds: tuple, size: float, box: tuple, backdrops: list, scan: bool) -> Optional[str]:
    mode = raw.FPDFTextObj_GetTextRenderMode(obj.raw)
    if mode not in _FILL_MODES and mode not in _STROKE_MODES:
        return None if scan else REASON_INVISIBLE      # painted with nothing (3) or only added to the clip (7); on a scan this is its OCR layer
    if not _overlaps(bounds, box):
        return REASON_OFF_PAGE
    if size < MIN_VISIBLE_POINTS:
        return REASON_TOO_SMALL
    backdrop = any(_overlaps(bounds, d) for d in backdrops)
    states = []
    if mode in _FILL_MODES:
        states.append(_paint_state(raw, raw.FPDFPageObj_GetFillColor, obj, backdrop))
    if mode in _STROKE_MODES:
        states.append(_paint_state(raw, raw.FPDFPageObj_GetStrokeColor, obj, backdrop))
    if all(st == "transparent" for st in states):
        return REASON_TRANSPARENT
    if all(st in ("transparent", "white") for st in states):
        return REASON_SAME_COLOR
    return None


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Report text in PDFs that a reader cannot see (report only).")
    parser.add_argument("pdfs", nargs="+", type=Path)
    parser.add_argument("--max-pages", type=int, default=None)
    args = parser.parse_args(argv)
    for pdf in args.pdfs:
        try:
            rep = audit_pdf(pdf, args.max_pages)
        except Exception as e:
            print(f"{pdf.name}: could not be read ({type(e).__name__})")
            continue
        print(f"{pdf.name}: {rep.pages_checked} pages; {rep.summary()}")
        for f in rep.findings[:20]:
            print(f"    page {f.page}: {f.reason}, {f.characters} characters, begins {f.sample!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
