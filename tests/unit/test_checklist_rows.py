"""Context rows (headings, example lists) are told apart from requirements without ever demoting a real obligation."""
from services.checklist_rows import CONTEXT, REQUIREMENT, label_rows, row_kind


def _row(quote, passage=""):
    return {"source_quote": quote, "passage": passage}


def test_a_bare_heading_is_context():
    assert row_kind(_row("Agreements.")) == (CONTEXT, "heading")
    assert row_kind(_row("Commander's Inspection Program Methodology.")) == (CONTEXT, "heading")


def test_an_example_list_item_with_no_obligation_is_context():
    assert row_kind(_row("Examples include: Individual Medical Readiness reports.")) == (CONTEXT, "example")
    assert row_kind(_row("Examples include: Climate surveys.")) == (CONTEXT, "example")


def test_a_row_with_a_tier_tag_is_always_a_requirement_even_if_it_looks_like_an_example():
    assert row_kind(_row("Examples include: Assessment of Attachment 3 associated SACs are mandatory. (T-1)")) == (REQUIREMENT, "")
    assert row_kind(_row("Agreements. (T-2)")) == (REQUIREMENT, "")
    assert row_kind(_row("Examples include: Climate surveys. (T-3)")) == (REQUIREMENT, "")      # an example line with nothing else to save it but the tag
    assert row_kind(_row("COMMANDER'S PROGRAM. (T-1)")) == (REQUIREMENT, "")


def test_a_tag_found_after_the_marked_sentence_in_the_passage_also_counts():
    assert row_kind({"source_quote": "Climate surveys.", "passage": "x >> Climate surveys. << (T-3)."}) == (REQUIREMENT, "")


def test_an_example_that_states_an_obligation_stays_a_requirement():
    assert row_kind(_row("Examples include: IGs may review SACs for appropriate use of time and report concerns.")) == (REQUIREMENT, "")
    assert row_kind(_row("For example: units must file the report within 30 days.")) == (REQUIREMENT, "")


def test_an_example_that_forbids_or_directs_stays_a_requirement():
    assert row_kind(_row("For example: access cannot be granted without approval.")) == (REQUIREMENT, "")
    assert row_kind(_row("For example: personnel are to report incidents immediately.")) == (REQUIREMENT, "")
    assert row_kind(_row("For example: Submit reports.")) == (REQUIREMENT, "")
    assert row_kind(_row("For example: Encrypt backups before transfer.")) == (REQUIREMENT, "")


def test_ordinary_requirements_and_descriptive_sentences_stay_requirements():
    for quote in ("The IG will consolidate inspections to avoid redundancy.", "Submit the report within 30 days.", "The IG executes inspections on behalf of the Commander.",
                  "Establish Enterprise Architecture."):
        assert row_kind(_row(quote)) == (REQUIREMENT, ""), quote


def test_a_short_list_member_under_an_obligation_lead_in_stays_a_requirement():
    member = "(a) Copy of DD Form 214."
    assert row_kind(_row(member, "Applications must include at a minimum:\n>> (a) Copy of DD Form 214. <<")) == (REQUIREMENT, "")
    assert row_kind({"source_quote": member, "parent_text": "Applicants shall provide:"}) == (REQUIREMENT, "")
    assert row_kind(_row(member)) == (CONTEXT, "heading")                                     # with no lead-in it is only a title-like fragment
    assert row_kind(_row(member, "Definitions:\n>> (a) Copy of DD Form 214. <<")) == (CONTEXT, "heading")   # a lead-in that requires nothing does not rescue it


def test_every_member_of_a_mandatory_list_is_protected_not_just_the_first():
    passage = "Applications must include at a minimum:\n(a) Copy of DD Form 214.\n>> (b) Medical Records. <<"
    assert row_kind(_row("(b) Medical Records.", passage)) == (REQUIREMENT, "")
    assert row_kind(_row("(c) Photographs.", "Applications must include:\n1. Copy of DD 214.\n- Notes\n>> (c) Photographs. <<")) == (REQUIREMENT, "")
    assert row_kind(_row("(b) Medical Records.", "Applications must include:\nA plain sentence ends the list.\n>> (b) Medical Records. <<")) == (CONTEXT, "heading")


def test_an_uppercase_imperative_is_a_requirement_but_an_uppercase_title_is_context():
    assert row_kind(_row("SUBMIT REPORTS.")) == (REQUIREMENT, "")
    assert row_kind(_row("ENCRYPT BACKUPS.")) == (REQUIREMENT, "")
    assert row_kind(_row("PROTECTION REQUIREMENTS.")) == (CONTEXT, "heading")


def test_a_heading_like_row_that_states_a_rule_is_a_requirement_but_a_lead_in_is_context():
    assert row_kind(_row("REMOTE ACCESS NOT AUTHORIZED.")) == (REQUIREMENT, "")
    assert row_kind(_row("Attendance Mandatory.")) == (REQUIREMENT, "")
    assert row_kind(_row("Members shall:")) == (CONTEXT, "heading")
    assert row_kind(_row("The following are prohibited within the MPS:")) == (CONTEXT, "heading")


def test_an_empty_quote_is_not_demoted():
    assert row_kind(_row("")) == (REQUIREMENT, "")


def test_label_rows_stamps_each_row_and_counts_context():
    items = [_row("Agreements."), _row("The IG will inspect. (T-3)"), _row("Examples include: Climate surveys.")]
    assert label_rows(items) == 2
    assert [i["row_kind"] for i in items] == ["context", "requirement", "context"]
    assert items[0]["context_reason"] == "heading" and "context_reason" not in items[1]
