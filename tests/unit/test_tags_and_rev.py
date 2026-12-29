"""The tier tag of the sentence before a colon line does not travel with it, and "Rev." does not end a sentence."""
from pipeline.clauses import split_clauses
from pipeline.lead_in import find_lead_in


def test_a_tag_closing_the_previous_sentence_is_not_part_of_the_lead_in():
    raw = "3.2. Advocate for budgets. (T-1) The CISO will:\n3.2.1. Serve as the assessor."
    assert find_lead_in(raw, raw.index("3.2.1.")) == "The CISO will:"


def test_a_tag_on_the_colon_line_itself_is_kept():
    raw = "3.2. The CISO will: (T-2)\n3.2.1. Serve as the assessor."
    assert find_lead_in(raw, raw.index("3.2.1.")) == "The CISO will: (T-2)"


def test_rev_does_not_end_a_sentence():
    text = "Apply measures according to NIST SP 800-53, Rev. 5 and the STIGs."
    assert [text[a:b] for a, b in split_clauses(text)] == [text]
