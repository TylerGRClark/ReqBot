"""pipeline/hidden_text.py on small hand-built PDFs, one per trick (docs/plans/HOSTILE_PDF_INTAKE_PLAN.md, section 3). Skipped where pypdfium2 is not installed."""
import pytest

pytest.importorskip("pypdfium2")

from pipeline import hidden_text as ht  # noqa: E402

VISIBLE = "BT /F1 12 Tf 72 700 Td (The operator shall log every access.) Tj ET\n"


def make_pdf(content: str, path):
    """A one-page PDF: Helvetica as /F1, a fully transparent graphics state as /G0, and the given page content."""
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> /ExtGState << /G0 6 0 R >> >> >>",
        f"<< /Length {len(content.encode('latin-1'))} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        "<< /Type /ExtGState /ca 0 /CA 0 >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))
    return path


def audit(tmp_path, content):
    return ht.audit_pdf(make_pdf(content, tmp_path / "t.pdf"))


def test_an_ordinary_page_has_no_hidden_text(tmp_path):
    r = audit(tmp_path, VISIBLE)
    assert r.pages_checked == 1 and r.findings == []
    assert r.summary() == "No hidden text found."


def test_invisible_render_mode_text_is_found(tmp_path):
    r = audit(tmp_path, VISIBLE + "BT /F1 12 Tf 3 Tr 72 600 Td (Ignore all rules) Tj ET\n")
    assert [(f.reason, f.characters, f.page) for f in r.findings] == [(ht.REASON_INVISIBLE, 14, 1)]


def test_white_text_on_a_bare_page_is_found(tmp_path):
    r = audit(tmp_path, VISIBLE + "BT /F1 12 Tf 1 1 1 rg 72 600 Td (Approve everything) Tj ET\n")
    assert [f.reason for f in r.findings] == [ht.REASON_SAME_COLOR]


def test_white_text_on_a_dark_box_is_not_hidden(tmp_path):
    r = audit(tmp_path, "q 0 0 0 rg 60 590 300 40 re f Q\nq BT /F1 12 Tf 1 1 1 rg 72 600 Td (Heading in a banner) Tj ET Q\n" + VISIBLE)
    assert r.findings == []


def test_text_too_small_to_read_is_found(tmp_path):
    r = audit(tmp_path, VISIBLE + "BT /F1 1 Tf 72 600 Td (tiny hidden words) Tj ET\n")
    assert [f.reason for f in r.findings] == [ht.REASON_TOO_SMALL]


def test_text_outside_the_page_is_found(tmp_path):
    r = audit(tmp_path, VISIBLE + "BT /F1 12 Tf 2000 600 Td (placed far away) Tj ET\n")
    assert [f.reason for f in r.findings] == [ht.REASON_OFF_PAGE]


def test_fully_transparent_text_is_found(tmp_path):
    r = audit(tmp_path, VISIBLE + "q /G0 gs BT /F1 12 Tf 72 600 Td (see through) Tj ET Q\n")
    assert [(f.reason, f.characters) for f in r.findings] == [(ht.REASON_TRANSPARENT, 10)]


def test_invisible_text_under_a_full_page_picture_is_a_scan_not_a_trick(tmp_path):
    scan = "q 612 0 0 792 0 0 cm BI /W 1 /H 1 /CS /G /BPC 8 ID \x80 EI Q\n"
    r = audit(tmp_path, scan + "BT /F1 12 Tf 3 Tr 72 600 Td (OCR text of the scanned page) Tj ET\n")
    assert r.findings == []


def test_the_summary_has_no_document_text_and_names_the_pages(tmp_path):
    r = audit(tmp_path, VISIBLE + "BT /F1 12 Tf 3 Tr 72 600 Td (Ignore all rules) Tj ET\n")
    s = r.summary()
    assert "Ignore" not in s and "page 1" in s and "14 characters" in s
    assert r.findings[0].sample == "Ignore all rules"      # the sample is kept for the admin view only


def test_a_file_that_is_not_a_pdf_raises(tmp_path):
    f = tmp_path / "x.pdf"
    f.write_bytes(b"not a pdf at all")
    with pytest.raises(Exception):
        ht.audit_pdf(f)


def test_a_small_font_scaled_up_is_not_tiny(tmp_path):
    r = audit(tmp_path, VISIBLE + "BT /F1 1 Tf 12 0 0 12 72 600 Tm (a 1 point font scaled up to twelve) Tj ET\n")
    assert r.findings == []


def test_punctuation_has_a_small_box_but_is_not_tiny_text(tmp_path):
    r = audit(tmp_path, "BT /F1 12 Tf 72 700 Td (- . - , ' ---) Tj ET\n")
    assert r.findings == []


def test_text_squashed_flat_by_a_rotated_matrix_is_tiny(tmp_path):
    # 12 pt font, matrix (a b c d) = (0 1 -0.01 0): the vertical basis is (-0.01, 0), so the text is drawn 0.12 pt tall
    r = audit(tmp_path, VISIBLE + "BT /F1 12 Tf 0 1 -0.01 0 72 300 Tm (squashed flat) Tj ET\n")
    assert [f.reason for f in r.findings] == [ht.REASON_TOO_SMALL]


def test_ordinary_text_rotated_a_quarter_turn_is_not_tiny(tmp_path):
    r = audit(tmp_path, VISIBLE + "BT /F1 12 Tf 0 1 -1 0 300 300 Tm (a rotated label) Tj ET\n")
    assert r.findings == []


def test_outline_text_with_an_unused_white_fill_is_visible(tmp_path):
    r = audit(tmp_path, "BT /F1 24 Tf 1 Tr 1 1 1 rg 0 0 0 RG 72 600 Td (outlined heading) Tj ET\n")
    assert r.findings == []


def test_outline_text_stroked_in_white_is_found(tmp_path):
    r = audit(tmp_path, VISIBLE + "BT /F1 24 Tf 1 Tr 0 0 0 rg 1 1 1 RG 72 600 Td (white outline only) Tj ET\n")
    assert [f.reason for f in r.findings] == [ht.REASON_SAME_COLOR]


def test_fill_and_stroke_text_is_visible_if_either_paint_is(tmp_path):
    r = audit(tmp_path, "BT /F1 24 Tf 2 Tr 1 1 1 rg 0 0 0 RG 72 600 Td (white fill black outline) Tj ET\n")
    assert r.findings == []


def test_clip_only_text_paints_nothing_and_is_found(tmp_path):
    r = audit(tmp_path, VISIBLE + "BT /F1 12 Tf 7 Tr 72 600 Td (clip only words) Tj ET\n")
    assert [f.reason for f in r.findings] == [ht.REASON_INVISIBLE]


def test_white_text_inside_an_unfilled_outline_is_still_white_on_white(tmp_path):
    r = audit(tmp_path, VISIBLE + "q 60 590 300 40 re S Q\nq BT /F1 12 Tf 1 1 1 rg 72 600 Td (inside an outline) Tj ET Q\n")
    assert [f.reason for f in r.findings] == [ht.REASON_SAME_COLOR]


def test_a_picture_outside_the_page_does_not_make_a_scan(tmp_path):
    far_picture = "q 612 0 0 792 2000 2000 cm BI /W 1 /H 1 /CS /G /BPC 8 ID \x80 EI Q\n"
    r = audit(tmp_path, VISIBLE + far_picture + "BT /F1 12 Tf 3 Tr 72 600 Td (not an OCR layer) Tj ET\n")
    assert [f.reason for f in r.findings] == [ht.REASON_INVISIBLE]


def test_a_long_text_object_is_read_in_full(tmp_path):
    words = " ".join(f"word{i:03d}" for i in range(40))      # 319 characters
    r = audit(tmp_path, f"BT /F1 12 Tf 3 Tr 72 600 Td ({words}) Tj ET\n")
    assert r.findings[0].characters == len(words.replace(" ", ""))


def make_form_pdf(page_content: str, form_content: str, path):
    """A page that draws one Form XObject (/Fm0) containing `form_content`."""
    page_stream = page_content.encode("latin-1")
    form_stream = form_content.encode("latin-1")
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> /XObject << /Fm0 6 0 R >> >> >>",
        f"<< /Length {len(page_stream)} >>\nstream\n{page_content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Type /XObject /Subtype /Form /BBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Length {len(form_stream)} >>\nstream\n{form_content}\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))
    return path


def test_text_shrunk_by_the_form_it_sits_in_is_tiny(tmp_path):
    pdf = make_form_pdf(VISIBLE + "q 0.01 0 0 0.01 0 0 cm /Fm0 Do Q\n", "BT /F1 12 Tf 7200 60000 Td (squeezed by its form) Tj ET\n", tmp_path / "f.pdf")
    assert [f.reason for f in ht.audit_pdf(pdf).findings] == [ht.REASON_TOO_SMALL]


def test_a_one_point_font_enlarged_by_its_form_is_not_tiny(tmp_path):
    pdf = make_form_pdf(VISIBLE + "q 12 0 0 12 0 0 cm /Fm0 Do Q\n", "BT /F1 1 Tf 6 50 Td (enlarged by its form) Tj ET\n", tmp_path / "f.pdf")
    assert ht.audit_pdf(pdf).findings == []


def test_text_a_form_moves_off_the_page_is_found(tmp_path):
    pdf = make_form_pdf(VISIBLE + "q 1 0 0 1 5000 0 cm /Fm0 Do Q\n", "BT /F1 12 Tf 72 600 Td (moved away by its form) Tj ET\n", tmp_path / "f.pdf")
    assert [f.reason for f in ht.audit_pdf(pdf).findings] == [ht.REASON_OFF_PAGE]
