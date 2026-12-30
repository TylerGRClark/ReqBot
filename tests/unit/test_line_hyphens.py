"""Hyphens the PDF printed at a line end come back; words that are one word stay one word."""
from __future__ import annotations

from types import SimpleNamespace

from pipeline import line_hyphens


def test_words_split_after_a_hyphen_are_found():
    pages = ["Make data-\ndriven decisions about non\u0002developmental items.", "Watch on-\nand off-duty factors, on and off base. Data is driven."]
    assert line_hyphens.broken_words(pages) == {"datadriven": "data-driven", "nondevelopmental": "non-developmental", "onand": "on- and"}


def test_a_word_the_pdf_also_writes_unbroken_is_left_alone():
    assert line_hyphens.broken_words(["An estab-\nlished rule.", "It was established."]) == {}


def test_an_ordinary_word_broken_by_the_typesetter_is_left_alone():
    assert line_hyphens.broken_words(["The rule is estab-\nlished by the com-\nmander."]) == {}


def test_a_word_written_with_its_hyphen_elsewhere_is_restored():
    assert line_hyphens.broken_words(["An Internet-facing system. Each Internet-\nfacing server."]) == {"Internetfacing": "Internet-facing"}


def test_only_whole_words_in_texts_and_table_cells_change():
    text = SimpleNamespace(text="Datadriven and datadriven; metadatadriven stays.")
    cell = SimpleNamespace(text="datadriven")
    doc = SimpleNamespace(texts=[text], tables=[SimpleNamespace(data=SimpleNamespace(table_cells=[cell]))])
    assert line_hyphens.apply(doc, {"datadriven": "data-driven"}) == 2
    assert text.text == "Datadriven and data-driven; metadatadriven stays." and cell.text == "data-driven"


def test_an_unreadable_file_changes_nothing(tmp_path):
    bad = tmp_path / "x.pdf"
    bad.write_bytes(b"not a pdf")
    assert line_hyphens.restore(SimpleNamespace(texts=[], tables=[]), bad) == 0
