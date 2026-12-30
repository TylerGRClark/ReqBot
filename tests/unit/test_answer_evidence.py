"""A written answer is told what each rule is about: the publication's title and the section it sits in."""
from __future__ import annotations

from core import doc_titles
from core.ask import format_evidence, publication_titles


def _hit(**extra):
    return {"source_pdf": "travel.pdf", "source_ref": "4.1", "source_quote": "Access must be validated every 6 months.", **extra}


def test_publication_and_section_are_named(tmp_path):
    run = tmp_path / "travel_20260101_000000"
    run.mkdir()
    (run / "travel_requirements_normalized.jsonl").write_text("{}\n", encoding="utf-8")
    doc_titles.write_title(run, "travel", "Government Travel Charge Card Regulations", "manual")
    hits = [_hit(section_title_path=["Chapter 4", "Component Heads", "4.1 Card system access"])]
    titles = publication_titles(tmp_path, hits)
    assert titles == {"travel.pdf": "Government Travel Charge Card Regulations"}
    text = format_evidence(hits, titles)
    assert "Publication: Government Travel Charge Card Regulations" in text
    assert "Section: Component Heads > 4.1 Card system access" in text


def test_without_a_title_or_headings_nothing_is_added(tmp_path):
    assert publication_titles(tmp_path, [_hit()]) == {}
    text = format_evidence([_hit(section_title_path="")])
    assert "Publication:" not in text and "Section:" not in text
