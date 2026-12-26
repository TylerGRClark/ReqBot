"""The Docling family is pinned to the set that was measured (WP-45.11; moved 2026-12-25, see pyproject.toml).

docling's own requirements on docling-core / docling-parse / docling-ibm-models are open
ranges, so before this pin a fresh install resolved docling-core 2.96.0, docling-ibm-models
3.15.0 and docling-parse 5.11.0 -- not the 2.99.0 / 3.13.0 / 5.7.0 the audit measured.
"""
import re
import tomllib
from pathlib import Path

PINS = {
    "docling": "2.159.2",
    "docling-core": "2.110.0",
    "docling-parse": "7.29.1",
    "docling-ibm-models": "4.0.6",
    # An older requests pin once made pip fall back to an older docling-core silently.
    "requests": "2.34.2",
}


def test_docling_family_is_pinned_exactly():
    deps = tomllib.loads((Path(__file__).parents[2] / "pyproject.toml").read_text())["project"]["dependencies"]
    found = {m.group(1): m.group(2) for d in deps if (m := re.fullmatch(r"([A-Za-z0-9_.-]+)==([\w.]+)", d.strip()))}
    for name, version in PINS.items():
        assert found.get(name) == version, f"{name} must be pinned ==" + version


def test_the_pdf_reader_is_the_pdfium_backend():
    """docling's default backend reads our publications' lists as code blocks from 2.123.0, so the one place that builds a converter must ask for PDFium."""
    source = (Path(__file__).parents[2] / "pipeline" / "section_parser.py").read_text()
    assert "PdfFormatOption(backend=PyPdfiumDocumentBackend)" in source and "DocumentConverter()" not in source
