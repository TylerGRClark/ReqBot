"""Which short search hits count as bare headings (core/fragments.py). The examples are real text from the library: the first list is what hurt search, the second must never be flagged."""
import pytest

from core.fragments import is_bare_heading, rank_bare_headings_last


def _p(quote, explained=""):
    return {"source_quote": quote, "explained_text": explained}


@pytest.mark.parametrize("text", [
    "13. PROTECTION REQUIREMENTS.", "1. REQUIREMENT.", "Access Control and Identity Verification.", "e. Incident Reporting.", "1. Security Incident Reporting Format",
    "5. Security Education and Training", "- d. Incident Response.", "Eligibility.", "Facilities.", "DELETED.", "FOUO.", "Authorized Employee Requirements.",
    "AFPC/DPPSA will:", "Deployment Preparation:", "14. EQUIPMENT USED FOR PROCESSING CLASSIFIED INFORMATION.", "AP2.2.3.1.", "1.6. Career Progression.",
])
def test_headings_that_outranked_real_requirements_are_recognized(text):
    assert is_bare_heading(_p(text))


@pytest.mark.parametrize("text", [
    "- (5) SNMP community strings shall meet the minimum password length and composition requirements.",
    "Service account passwords must be changed at a minimum every 60 days per AD STIG. (T-0).",
    "Passwords shall be created that will restrict human interaction. (T-3).",
    "Contact installation CE for waste disposal guidance.", "Air Force managers oversee activities that cost money.", "Make risk decisions at the right time.",
    "These fees are reimbursable.", "All content tattoo restrictions still apply.", "Units will identify", "Medical UDMs will: (T-2)", "Validate the incident.",
    "Serves as the AF LAFO.", "Gather information.", "Receive OSD Statistical Sampling Report from DITCO.", "Establish the AF NC3 Enterprise Architecture.",
    "Submit Annual Report to the Wing Commander.", "Review All Findings with the Chief.", "Establish Enterprise Architecture.", "Receive Statistical Sampling Report.", "Protect Account Access.", "Date and place of birth.", "Type of recovery system.", "7.4. Storing of controlled unclassified information",
])
def test_short_real_statements_are_never_flagged(text):
    assert not is_bare_heading(_p(text))


def test_a_short_item_with_its_introducing_sentence_is_not_bare():
    assert not is_bare_heading(_p("Eligibility.", "Applicants must meet the following criteria. Eligibility."))
    assert not is_bare_heading(_p("Copy of DD Form 214.", "Applications must include at a minimum: Copy of DD Form 214."))
    assert is_bare_heading(_p("Eligibility.", "Eligibility."))      # the same text as the quote adds nothing


def test_the_stored_explanation_of_a_numbered_heading_is_only_the_heading_without_its_number_so_it_adds_nothing():
    # the two records that outranked real password requirements in the live library (explained_text exactly as stored)
    assert is_bare_heading({"source_quote": "13. PROTECTION REQUIREMENTS.", "explained_text": "PROTECTION REQUIREMENTS.", "description": ""})
    assert is_bare_heading({"source_quote": "1. REQUIREMENT.", "explained_text": "REQUIREMENT.", "description": ""})


@pytest.mark.parametrize("payload", [{}, {"source_quote": ""}, {"source_quote": "x" * 200}, {"source_quote": None}])
def test_odd_or_long_records_are_not_flagged_and_do_not_crash(payload):
    assert not is_bare_heading(payload)


def test_ranking_keeps_the_order_inside_each_group():
    hits = [_p("A. FIRST HEADING."), _p("Reports are due in 24 hours, per the wing."), _p("B. SECOND HEADING."), _p("Keys must be rotated annually.")]
    ordered = rank_bare_headings_last(hits, payload_of=lambda h: h)
    assert [h["source_quote"] for h in ordered] == ["Reports are due in 24 hours, per the wing.", "Keys must be rotated annually.", "A. FIRST HEADING.", "B. SECOND HEADING."]
