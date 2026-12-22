"""A publication's own guidance memorandum is read by rule, and ReqBot says nothing when it cannot be sure."""
import json

from core.memo_changes import memo_changes, memo_note
from services import checklist_service


def _chunk(i, page, text):
    return {"chunk_id": i, "page_start": page, "page_end": page, "text": text, "raw_text": text, "section_ref_path": [], "section_title_path": []}


CHUNKS = [
    _chunk(1, 1, "DEPARTMENT OF THE AIR FORCE GUIDANCE MEMORANDUM"),
    _chunk(2, 3, "(CHANGE) Remove reference to UEI by rewriting paragraph 1.1.1. to read, '1.1.1. The system.' "
                 "(ADD) paragraph 1.4.8.1. to read, '1.4.8.1. New duty.' (CHANGE) Change to para 12.2.4. Access. New paragraph reads, 'x'"),
    _chunk(3, 4, "(CHANGE) A12.1. has been changed to include IGEMS-C. (CHANGE) Change the number from 'four' to 'three' in paragraph 12.1. "
                 "(DELETE) paragraph 2.2.2. (DELETE) Chapter 3, OLD INSPECTION in its entirety. (ADD) Chapter 3, NEW INSPECTIONS, to read:"),
    _chunk(4, 28, "BY ORDER OF THE SECRETARY OF THE AIR FORCE"),
    _chunk(5, 30, "1.1.1. The old system."),
]


def test_each_way_of_naming_a_changed_paragraph_is_read():
    got = memo_changes(CHUNKS)
    assert got["base_page"] == 28
    assert {k: v[0] for k, v in got["paragraphs"].items()} == {"1.1.1": "rewrites", "12.2.4": "rewrites", "A12.1": "rewrites", "12.1": "rewrites", "2.2.2": "deletes"}
    assert got["chapters"] == {"3": ("replaces", 4)}                      # deleted and added again
    assert "1.4.8.1" not in got["paragraphs"]                             # an added paragraph replaces nothing


def test_the_note_goes_only_on_the_publication_own_rows_and_matches_exactly():
    got = memo_changes(CHUNKS)
    assert "rewrites paragraph 1.1.1 (p. 3)" in memo_note(got, "1.1.1 (inferred)", 30)
    assert "deletes paragraph 2.2.2" in memo_note(got, "2.2.2", 40)
    assert "deletes paragraph 2.2.2 " in memo_note(got, "2.2.2.1", 40) and "deletes paragraph 2.2.2 " in memo_note(got, "2.2.2.1.1", 40)
    assert memo_note(got, "2.2.20", 40) == "" and memo_note(got, "2.2", 40) == ""
    assert "replaces Chapter 3 (p. 4)" in memo_note(got, "3.4.7", 70)
    assert "replaces Chapter 3" in memo_note(got, "Table 3.1", 70) and "replaces Chapter 3" in memo_note(got, "Figure 3.2", 70)
    assert memo_note(got, "Table 13.1", 70) == "" and memo_note(got, "Table A3.1", 70) == ""
    assert memo_note(got, "1.1.1", 3) == ""                               # the memorandum's own rows
    assert memo_note(got, "1.1.1.2", 30) == ""                            # a sub-paragraph of a rewritten one may stand
    assert memo_note(got, "3", 70) == "" and memo_note(got, "13.1", 70) == "" and memo_note(got, "", 30) == ""


def test_without_a_clear_start_of_the_publication_nothing_is_said():
    got = memo_changes([c for c in CHUNKS if "BY ORDER" not in c["text"]])
    assert got["base_page"] is None and memo_note(got, "1.1.1", 30) == ""


def test_the_checklist_row_carries_the_note_first_in_its_heads_up(tmp_path):
    run = tmp_path / "pub_20260101_120000"
    run.mkdir()
    req = {"requirement_id": "REQ-1", "source_quote": "1.1.1. The unit will use the old system.", "source_ref": "1.1.1", "page_start": 30, "page_end": 30, "chunk_id": 5}
    (run / "pub_requirements_normalized.jsonl").write_text(json.dumps(req) + "\n", encoding="utf-8")
    (run / "pub_chunks.jsonl").write_text("".join(json.dumps(c) + "\n" for c in CHUNKS), encoding="utf-8")
    [item] = checklist_service.generate(tmp_path, "pub", "cybersecurity")["items"]
    assert item["heads_up"][0].startswith("The guidance memorandum in front of this publication rewrites paragraph 1.1.1")


def test_search_results_get_the_note_and_nothing_else_changes(tmp_path):
    from core.memo_changes import annotate

    run = tmp_path / "pub_20260101_120000"
    run.mkdir()
    (run / "pub_requirements_normalized.jsonl").write_text("{}\n", encoding="utf-8")
    (run / "pub_chunks.jsonl").write_text("".join(json.dumps(c) + "\n" for c in CHUNKS), encoding="utf-8")
    results = [{"source_pdf": "pub.pdf", "citation": "1.1.1", "page_start": 30}, {"source_pdf": "pub.pdf", "citation": "9.9", "page_start": 30},
               {"source_pdf": "other.pdf", "citation": "1.1.1", "page_start": 30}, {}]
    before = [dict(r) for r in results]
    annotate(results, tmp_path)
    assert "rewrites paragraph 1.1.1" in results[0].pop("memo_note") and results == before
    annotate(results, tmp_path / "missing")                               # never an error
