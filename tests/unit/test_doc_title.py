"""A document's title, found from its own cover page and saved beside its requirements (core/doc_titles.py, pipeline/doc_title.py)."""
import json
import types

import pytest

from core import doc_titles
from pipeline import doc_title


def write_chunks(folder, key, pages):
    rows = [{"page_start": p, "raw_text": t, "text": t} for p, t in pages]
    (folder / f"{key}_chunks.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


COVER = "BY ORDER OF THE SECRETARY OF THE AIR FORCE\n\nAIR FORCE INSTRUCTION 17-203\n16 MARCH 2017\nOperations\nCYBER INCIDENT HANDLING\nCOMPLIANCE WITH THIS PUBLICATION IS MANDATORY"


def fake_client(answer):
    return types.SimpleNamespace(generate=lambda **k: types.SimpleNamespace(response=json.dumps({"title": answer}) if not isinstance(answer, str) or not answer.startswith("RAW:") else answer[4:]))


def broken_client(exc=ConnectionError("down")):
    def boom(**k):
        raise exc
    return types.SimpleNamespace(generate=boom)


def test_the_title_is_cut_from_the_page_in_the_pages_own_words_and_capitals():
    assert doc_title.find_on_page("cyber incident handling", COVER) == "CYBER INCIDENT HANDLING"     # the model's wording is never kept, the page's is
    page = "DoD Instruction 2000.16\nSUBJECT: DoD Antiterrorism Standards\nReferences: (a) ..."
    assert doc_title.find_on_page("dod antiterrorism standards", page) == "DoD Antiterrorism Standards"
    assert doc_title.find_on_page("Air Force Nuclear Command NC3", "AIR FORCE NUCLEAR COMMAND (NC3) ENTERPRISE") == "AIR FORCE NUCLEAR COMMAND (NC3)"   # an opened bracket is closed


def test_words_the_page_does_not_have_in_that_order_are_refused():
    assert doc_title.find_on_page("Cyber Warfare Handbook", COVER) is None
    assert doc_title.find_on_page("Handling Cyber Incident", COVER) is None            # order matters
    assert not doc_title.verified("", COVER)


def test_a_cover_label_run_on_to_the_title_is_dropped():
    page = "DAFI 36-3804\nPOSTAL OPERATIONS AND OFFICIAL MAIL\nACCESSIBILITY: Publications and forms are available"
    assert doc_title.find_on_page("Postal Operations and Official Mail Accessibility", page) == "POSTAL OPERATIONS AND OFFICIAL MAIL"


def test_all_capitals_become_normal_words_and_acronyms_keep_their_capitals():
    assert doc_title.tidy("CYBER INCIDENT HANDLING") == "Cyber Incident Handling"
    assert doc_title.tidy("DAF CYBERSPACE WORKFORCE MANAGEMENT PROGRAM") == "DAF Cyberspace Workforce Management Program"
    assert doc_title.tidy("AIR FORCE NUCLEAR COMMAND, CONTROL, AND COMMUNICATIONS (NC3)") == "Air Force Nuclear Command, Control, and Communications (NC3)"
    assert doc_title.tidy("Management of the Defense Security Enterprise") == "Management of the Defense Security Enterprise"   # already normal: untouched
    assert doc_title.tidy("Cybersecurity COMPUTER SECURITY") == "Cybersecurity Computer Security"                                # shouting words inside a normal title


def test_the_model_can_not_invent_a_title_or_pass_off_a_sentence():
    assert doc_title.extract_title(COVER, fake_client("Quantum Network Defense"), "m") is None
    page = "This Instruction prescribes minimum standards for all systems. More text follows here to make it long enough."
    assert doc_title.extract_title(page, fake_client("This Instruction prescribes minimum standards"), "m") is None
    assert doc_title.extract_title(COVER, fake_client(""), "m") is None
    assert doc_title.extract_title("AIR FORCE INSTRUCTION 17-203\nOperations\nHandling of things here\n" * 3, fake_client("Operations"), "m") is None      # one word is not a title
    assert doc_title.extract_title("short", fake_client("short"), "m") is None
    with pytest.raises(doc_title.TitleError):
        doc_title.extract_title(COVER, fake_client("RAW:not json at all"), "m")                       # an unreadable answer is an error, not 'no title'
    with pytest.raises(doc_title.TitleError):
        doc_title.extract_title(COVER, broken_client(), "m")
    body = "Publications and forms are available on the website. Contact your office for help with this."
    assert doc_title.extract_title(body, fake_client("Publications and forms are available on the website"), "m") is None      # a sentence of the body, caught by its full stop on the page
    assert doc_title.extract_title(body, fake_client("Publications and forms are available on the website."), "m") is None
    assert doc_title.extract_title(COVER, fake_client("cyber incident handling"), "m") == "Cyber Incident Handling"


def test_the_first_page_is_read_from_the_stored_chunks(tmp_path):
    write_chunks(tmp_path, "afi17-203", [(1, COVER), (1, "second cover chunk"), (2, "page two text that must not be read")])
    text = doc_title.first_page_text(tmp_path, "afi17-203")
    assert "CYBER INCIDENT HANDLING" in text and "second cover chunk" in text and "page two" not in text
    assert doc_title.first_page_text(tmp_path, "missing") == ""


def test_ensure_saves_a_verified_title_and_never_replaces_a_manual_one(tmp_path, monkeypatch):
    write_chunks(tmp_path, "afi17-203", [(1, COVER)])
    monkeypatch.setattr(doc_title.ollama, "Client", lambda host: fake_client("Cyber Incident Handling"))
    assert doc_title.ensure(tmp_path, "afi17-203", "http://x", "m") == "Cyber Incident Handling"
    assert doc_titles.read_title(tmp_path, "afi17-203") == "Cyber Incident Handling" and doc_titles.read_source(tmp_path, "afi17-203") == "first_page"
    doc_titles.write_title(tmp_path, "afi17-203", "Cyber Incidents, My Way", "manual")
    monkeypatch.setattr(doc_title.ollama, "Client", lambda host: fake_client("CYBER INCIDENT HANDLING"))
    assert doc_title.ensure(tmp_path, "afi17-203", "http://x", "m", force=True) == "Cyber Incidents, My Way"     # a hand-set title survives --force


def test_a_document_with_no_findable_title_gets_no_file(tmp_path, monkeypatch):
    write_chunks(tmp_path, "d", [(1, COVER)])
    monkeypatch.setattr(doc_title.ollama, "Client", lambda host: fake_client(""))
    assert doc_title.ensure(tmp_path, "d", "http://x", "m") is None and not doc_titles.sidecar_path(tmp_path, "d").exists()


def test_a_damaged_title_file_reads_as_no_title(tmp_path):
    p = doc_titles.sidecar_path(tmp_path, "k")
    for junk in ("", "{", "[]", '{"title": 5}', '{"title": ""}', '{"title": "' + "x" * 500 + '"}'):
        p.write_text(junk, encoding="utf-8")
        assert doc_titles.read_title(tmp_path, "k") is None
    with pytest.raises(ValueError):
        doc_titles.write_title(tmp_path, "k", "   ", "manual")


def test_the_library_listing_carries_the_title(tmp_path):
    from services import docs_service
    run = tmp_path / "afi17-203_20261208_140000"
    run.mkdir()
    (run / "afi17-203_requirements_normalized.jsonl").write_text(json.dumps({"source_pdf": "afi17-203.pdf", "domain_profile": "cybersecurity"}) + "\n", encoding="utf-8")
    assert docs_service.list_docs(tmp_path)["docs"][0]["title"] is None
    doc_titles.write_title(run, "afi17-203", "Cyber Incident Handling", "first_page")
    assert docs_service.list_docs(tmp_path)["docs"][0]["title"] == "Cyber Incident Handling"


def test_forcing_a_second_look_removes_a_model_title_that_no_longer_holds_up(tmp_path, monkeypatch):
    write_chunks(tmp_path, "d", [(1, COVER)])
    doc_titles.write_title(tmp_path, "d", "A Stale Guess", "first_page")
    monkeypatch.setattr(doc_title.ollama, "Client", lambda host: fake_client(""))
    assert doc_title.ensure(tmp_path, "d", "http://x", "m", force=True) is None and doc_titles.read_title(tmp_path, "d") is None
    doc_titles.write_title(tmp_path, "d", "Mine", "manual")
    assert doc_title.ensure(tmp_path, "d", "http://x", "m", force=True) == "Mine"


def test_an_outage_never_erases_existing_titles_even_when_forced(tmp_path, monkeypatch):
    write_chunks(tmp_path, "d", [(1, COVER)])
    doc_titles.write_title(tmp_path, "d", "Cyber Incident Handling", "first_page")
    monkeypatch.setattr(doc_title.ollama, "Client", lambda host: broken_client())
    assert doc_title.ensure(tmp_path, "d", "http://x", "m", force=True) == "Cyber Incident Handling"        # left exactly as it was
    assert doc_titles.read_title(tmp_path, "d") == "Cyber Incident Handling"
    with pytest.raises(doc_title.TitleError):
        doc_title.ensure(tmp_path, "d", "http://x", "m", force=True, raise_errors=True)
    assert doc_titles.read_title(tmp_path, "d") == "Cyber Incident Handling"
