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
    """answer: a title, a dict (the whole JSON answer), or 'RAW:...' for unreadable output."""
    if isinstance(answer, dict):
        body = json.dumps(answer)
    elif isinstance(answer, str) and answer.startswith("RAW:"):
        body = answer[4:]
    else:
        body = json.dumps({"title": answer})
    return types.SimpleNamespace(generate=lambda **k: types.SimpleNamespace(response=body))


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
    write_chunks(tmp_path, "afi17-203", [(1, COVER + " " + "filler " * 120), (1, "second cover chunk"), (2, "page two text that must not be read")])
    text = doc_title.first_page_text(tmp_path, "afi17-203")
    assert "CYBER INCIDENT HANDLING" in text and "second cover chunk" in text and "page two" not in text      # a full first page is enough
    assert doc_title.first_page_text(tmp_path, "missing") == ""


def test_a_blank_or_missing_first_page_is_read_together_with_the_next_pages_that_have_text(tmp_path):
    write_chunks(tmp_path, "jp", [(1, "24 November 2010 Intentionally Blank"), (3, "This publication provides joint doctrine for planning antiterrorism operations. " * 12), (9, "later page")])
    text = doc_title.first_page_text(tmp_path, "jp")
    assert "Intentionally Blank" in text and "joint doctrine" in text and "later page" not in text
    write_chunks(tmp_path, "vol", [(3, "Volume 8 establishes the financial management policy " * 20), (4, "page four")])     # no page 1 at all
    assert "Volume 8 establishes" in doc_title.first_page_text(tmp_path, "vol") and "page four" not in doc_title.first_page_text(tmp_path, "vol")


def test_a_publication_number_the_model_adds_is_ignored_and_a_split_title_is_found():
    page = "1 JUNE 2023\nMateriel Management\nSUPPLY CHAIN MATERIEL\nMANAGEMENT\nACCESSIBILITY: Publications and forms are available"
    assert doc_title.find_on_page("DAFPD 23-1, Supply Chain Materiel Management", page) == "SUPPLY CHAIN MATERIEL MANAGEMENT"
    assert doc_title.find_on_page("AFI 17-203 - Supply Chain Materiel Management", page) == "SUPPLY CHAIN MATERIEL MANAGEMENT"
    assert doc_title.find_on_page("Air Force Instruction 17-203, Supply Chain Materiel Management", page) == "SUPPLY CHAIN MATERIEL MANAGEMENT"


def test_a_typo_on_the_cover_that_the_model_corrected_still_matches_and_the_covers_own_words_are_kept():
    page = "DEPARTMENT OF THE AIR FORCE MANUAL 65-114\nTRAVEL -PROCEDURES FOR FINANCIAL MANAGEMNT FLIGHTS, FINANCE OFFICES-RESERVE COMPONENTS\nThis manual implements policy."
    got = doc_title.find_on_page("Travel - Procedures for Financial Management Flights, Finance Offices - Reserve Components", page)
    assert got == "TRAVEL -PROCEDURES FOR FINANCIAL MANAGEMNT FLIGHTS, FINANCE OFFICES-RESERVE COMPONENTS"
    assert doc_title.find_on_page("Travel Procedures for Quantum Flight Offices", page) is None              # a different title is not close enough


def test_a_subject_line_may_end_in_a_full_stop_but_a_body_sentence_may_not():
    memo = "FROM: HQ USAF/A4\nSUBJECT: Department of the Air Force Guidance Memorandum to DAFI 10-2503, Chemical, Biological, Radiological, Nuclear (CBRN) Defense Program.\nBy order of the Secretary, this memorandum applies."
    ans = {"title": "Chemical, Biological, Radiological, Nuclear (CBRN) Defense Program", "guidance_memorandum": True}
    assert doc_title.extract_title(memo, fake_client(ans), "m") == "Chemical, Biological, Radiological, Nuclear (CBRN) Defense Program (Guidance Memorandum)"
    assert doc_title.extract_title(memo, broken_client(), "m") == "Chemical, Biological, Radiological, Nuclear (CBRN) Defense Program (Guidance Memorandum)"      # the SUBJECT-line rule needs no model
    body = "FROM: HQ\nOther text. The unit must complete the annual training program. More text follows."
    assert doc_title.extract_title(body, fake_client("complete the annual training program"), "m") is None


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


def test_a_guidance_memorandums_title_is_what_follows_the_instruction_number_on_its_subject_line():
    page = "FROM:  HQ DAF/SG\nSUBJECT:    Guidance Memorandum to Department of the Air Force Instruction (DAFI) 48-122, Deployment Health\nBy Order of the Air Force Surgeon General, this Guidance Memorandum implements changes."
    assert doc_title.memo_title(page) == "Deployment Health"
    assert doc_title.extract_title(page, fake_client("DAF Instruction 48-122 Deployment Health"), "m") == "Deployment Health (Guidance Memorandum)"     # the model paraphrased: the page's own words win
    assert doc_title.memo_title("SUBJECT: Something that is not a memo about 48-122, Deployment Health") is None
    assert doc_title.memo_title("no subject line here") is None


def test_an_air_force_cover_title_is_the_capitals_line_before_the_accessibility_label():
    page = "24 JANUARY 2023\nIncorporating Change 1, 10 MARCH 2026\nPersonnel\nMILITARY STANDARDS\nACCESSIBILITY:\nPublications and forms are available"
    assert doc_title.cover_title(page) == "MILITARY STANDARDS"
    assert doc_title.extract_title(page, fake_client("Standards of Conduct"), "m") == "Military Standards"      # the model named another document; the cover is read directly
    wrapped = "1 JUNE 2023\nMateriel Management\nSUPPLY CHAIN MATERIEL\nMANAGEMENT\nACCESSIBILITY:\nPublications"
    assert doc_title.cover_title(wrapped) == "SUPPLY CHAIN MATERIEL MANAGEMENT"
    older = "AIR FORCE INSTRUCTION 17-203\nCYBER INCIDENT HANDLING\nCOMPLIANCE WITH THIS PUBLICATION IS MANDATORY\nACCESSIBILITY: Publications and forms"
    assert doc_title.cover_title(older) is None                  # boilerplate right before the label: not a title, never guessed
    assert doc_title.cover_title("24 JANUARY 2023\nACCESSIBILITY:\nPublications") is None


def test_capitals_are_tidied_in_runs_hyphens_and_brackets_correctly():
    assert doc_title.tidy("Chemical, Biological, Radiological, Nuclear (CBRN) Defense Program") == "Chemical, Biological, Radiological, Nuclear (CBRN) Defense Program"
    assert doc_title.tidy("DAFGM to DAFI Deployment Health") == "DAFGM to DAFI Deployment Health"                     # lone capitalised words are acronyms: untouched
    assert doc_title.tidy("TRAVEL -PROCEDURES FOR OFFICES-RESERVE COMPONENTS") == "Travel -Procedures for Offices-Reserve Components"
    assert doc_title.tidy("Cybersecurity COMPUTER SECURITY") == "Cybersecurity Computer Security"


def test_a_lowercase_phrase_from_the_body_is_not_a_title_and_a_long_one_is_cut_at_a_word():
    page = "This publication provides joint doctrine for operations in the field and more text follows here for length."
    assert doc_title.extract_title(page, fake_client("joint doctrine for operations"), "m") is None
    long_title = " ".join(["Procedures"] * 40)
    out = doc_title.extract_title(long_title + " text", fake_client(long_title), "m")
    assert out is None or (len(out) <= doc_titles.MAX_TITLE_CHARS and out.endswith("…") and not out.endswith("Procedur…"))


def test_a_memo_whose_model_answer_is_its_own_long_wording_is_given_the_underlying_title():
    page = "FROM: HQ\nSUBJECT: Department of the Air Force Guidance Memorandum to DAFI 41-106, Medical Readiness Program\nBy order of the Secretary, this memorandum applies."
    long = "Department of the Air Force Guidance Memorandum to DAFI 41-106, Medical Readiness Program"
    assert doc_title.extract_title(page, fake_client({"title": long, "guidance_memorandum": False}), "m") == "Medical Readiness Program (Guidance Memorandum)"


def test_a_subject_line_that_wraps_is_read_whole_and_stops_at_the_body():
    page = "FROM: HQ USAF/A4\nSUBJECT: Guidance Memorandum to DAFI 10-2503, Chemical, Biological,\nRadiological, Nuclear (CBRN) Defense Program\nBy order of the Secretary, this memorandum applies."
    assert doc_title.memo_title(page) == "Chemical, Biological, Radiological, Nuclear (CBRN) Defense Program"
    one_line = "SUBJECT: Guidance Memorandum to DAFI 48-122, Deployment Health\nFROM: HQ DAF/SG\nThis memorandum changes things."
    assert doc_title.memo_title(one_line) == "Deployment Health"                                   # the next line is a label, not a continuation


def test_a_typo_in_the_last_or_first_word_does_not_make_the_match_drop_that_word():
    assert doc_title.find_on_page("Supply Chain Materiel Management", "SUPPLY CHAIN MATERIEL MANAGEMNT\nACCESSIBILITY: x") == "SUPPLY CHAIN MATERIEL MANAGEMNT"
    assert doc_title.find_on_page("Financial Management Flights Offices", "FINANCIAL MANAGMENT FLIGHTS OFFICES\nmore text") == "FINANCIAL MANAGMENT FLIGHTS OFFICES"


def test_a_numbered_or_bulleted_paragraph_right_after_the_subject_is_the_body_not_more_title():
    for body in ("1. This guidance memorandum implements immediate changes.", "a) The changes below apply.", "- Changes follow", "(1) First point.",
                 "This text is a long sentence that is clearly body text of the memorandum and not a wrapped title line at all, so it must not be joined."):
        page = f"SUBJECT: Guidance Memorandum to DAFI 48-122, Deployment Health\n{body}\nMore."
        assert doc_title.memo_title(page) == "Deployment Health", body
