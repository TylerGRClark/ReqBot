"""Paragraph numbers go back into the item's text (docling 2.159.2 + PDFium); words and bullets are left alone."""
from types import SimpleNamespace

import pytest

from pipeline import list_numbers


def _run(text, marker="", enumerated=False):
    item = SimpleNamespace(text=text, marker=marker, enumerated=enumerated)
    doc = SimpleNamespace(iterate_items=lambda: [(item, 1)])
    return list_numbers.restore(doc), item


@pytest.mark.parametrize("text,marker,want", [
    ("Government Furnished Equipment shall be used.", "4.7.1.", "4.7.1. Government Furnished Equipment shall be used."),
    ("Ensure that DISA coordinates.", "c .", "c. Ensure that DISA coordinates."),
    ("The wing will:", "(3)", "(3) The wing will:"),
    ("c . Ensure that DISA coordinates.", "", "c. Ensure that DISA coordinates."),
    ("7 . DIRECTOR, NSA.", "", "7. DIRECTOR, NSA."),
    ("4.1. Introduction.", "4.1.", "4.1. Introduction."),
    ("1.5 seconds is the maximum delay.", "1.", "1. 1.5 seconds is the maximum delay."),
])
def test_the_number_ends_up_at_the_start_of_the_text(text, marker, want):
    changed, item = _run(text, marker, enumerated=bool(marker))
    assert item.text == want and changed == (want != text)


@pytest.mark.parametrize("text,marker", [
    ("Report the incident.", "-"), ("Report the incident.", "•"), ("A wing . commander", ""), ("Section 4 . See below", ""), ("See c . above", ""), ("No . 5 applies", ""),
])
def test_bullets_and_ordinary_words_are_left_alone(text, marker):
    changed, item = _run(text, marker)
    assert (changed, item.text, item.marker) == (0, text, marker)
