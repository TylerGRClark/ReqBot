"""A sentence cut by a page break is put back together; lists and headings are left as they are."""
from __future__ import annotations

import pytest

docling = pytest.importorskip("docling_core.types.doc")

from pipeline import page_joins  # noqa: E402


def _doc(*items):
    doc = docling.DoclingDocument(name="t")
    for label, text, page in items:
        prov = docling.ProvenanceItem(page_no=page, bbox=docling.BoundingBox(l=0, t=1, r=1, b=0), charspan=(0, len(text)))
        doc.add_text(label=docling.DocItemLabel(label), text=text, prov=prov)
    return doc


def _texts(doc):
    return [t.text for t in doc.texts]


def test_a_sentence_over_a_page_break_is_one_again():
    doc = _doc(("list_item", "The gate may close or allow 100% vehicle", 43), ("page_header", "AFI 10-245 1 June 2010", 44),
               ("list_item", "inspections) or a tailored exercise.", 44))
    assert page_joins.restore(doc) == 1
    assert _texts(doc)[0] == "The gate may close or allow 100% vehicle inspections) or a tailored exercise."
    assert [p.page_no for p in doc.texts[0].prov] == [43, 44]
    assert len(doc.texts) == 2


@pytest.mark.parametrize("first,second", [
    (("list_item", "Members will report to the unit", 3), ("list_item", "civilians on station", 3)),          # same page: a list
    (("list_item", "Members will report to the unit.", 3), ("text", "before noon they also sign in.", 4)),   # the sentence had ended
    (("list_item", "Members will report to the unit", 3), ("list_item", "b) civilians on station", 4)),       # its own letter
    (("list_item", "Members will report to the unit", 3), ("text", "Civilians report separately.", 4)),       # a new sentence
    (("text", "Decision", 3), ("text", "and", 4)),                                                            # too short to be half a sentence
    (("list_item", "Members will report to the unit", 3), ("text", "civilians on station", 5)),               # not the next page
])
def test_anything_else_is_left_alone(first, second):
    doc = _doc(first, second)
    assert page_joins.restore(doc) == 0 and len(doc.texts) == 2


def test_a_bulleted_second_half_stays_its_own_item():
    doc = _doc(("list_item", "Maintain current copies of all applicable publications", 3), ("list_item", "ensure personnel receive annual training.", 4))
    doc.texts[1].marker = "•"
    assert page_joins.restore(doc) == 0


def test_nothing_is_joined_across_a_table():
    doc = _doc(("list_item", "Members will report to the unit", 3))
    doc.add_table(data=docling.TableData(num_rows=0, num_cols=0, table_cells=[]))
    other = _doc(("text", "civilians on station", 4)).texts[0]
    doc.add_text(label=other.label, text=other.text, prov=other.prov[0])
    assert page_joins.restore(doc) == 0 and len(doc.texts) == 2


def test_a_suspended_hyphen_keeps_its_space():
    doc = _doc(("text", "The commander shall review all on-", 3), ("text", "and off-duty activities.", 4))
    assert page_joins.restore(doc) == 1
    assert doc.texts[0].text == "The commander shall review all on- and off-duty activities."


def test_command_and_control_split_at_the_hyphen_gets_no_space():
    doc = _doc(("text", "The unit shall establish its own command-", 3), ("text", "and-control procedures.", 4))
    assert page_joins.restore(doc) == 1
    assert doc.texts[0].text == "The unit shall establish its own command-and-control procedures."
