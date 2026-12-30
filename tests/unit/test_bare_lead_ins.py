"""An introductory line that is only an actor and "will:" is not a requirement; one that says something is."""
from __future__ import annotations

import pytest

from pipeline.parse_and_normalize import _is_bare_lead_in, _set_aside_carried_lead_ins


@pytest.mark.parametrize("quote", [
    "The FM shall:",
    "PERSCO teams will:",
    "1.2.1.4.2 (Added-354FW) Group, squadron, tenant commanders, and staff agency chiefs will:",
    "Installation commanders with AT responsibility and higher shall:",
    "Commanders shall, as appropriate:",
    "The unit commander will: (T-1).",
])
def test_an_actor_and_will_alone_is_set_aside(quote):
    assert _is_bare_lead_in(quote)


@pytest.mark.parametrize("quote", [
    "Each head must appoint, in writing, a manager, who will:",          # a duty of its own
    "PERSCO directs all arriving personnel to provide the following items:",
    "The following source documents are required:",
    "Commanders shall ensure the following:",
    "The FM shall:  report monthly.",
    "Coordinates with the USD(I&S) to:",
])
def test_a_line_that_says_something_is_kept(quote):
    assert not _is_bare_lead_in(quote)


def _rows(*quotes):
    return [{"source_quote": q, "chunk_id": 1} for q in quotes]


def test_set_aside_only_when_an_item_under_it_quotes_it():
    failures = []
    kept = _set_aside_carried_lead_ins(_rows("1.2.2 The FM shall:", "The FM shall: Advise commanders."), failures)
    assert [r["source_quote"] for r in kept] == ["The FM shall: Advise commanders."]
    assert [f["error"] for f in failures] == ["bare_lead_in_quote"]


def test_kept_when_it_is_the_only_row_that_names_who_acts():
    failures = []
    rows = _rows("The Director will:", "a. Identify the mission owner.", "b. Report incidents.")
    assert _set_aside_carried_lead_ins(rows, failures) == rows and failures == []


def test_a_clause_with_its_own_duty_is_kept():
    assert not _is_bare_lead_in("The commander designates an official who will:")


def test_another_actors_longer_line_does_not_count():
    failures = []
    rows = _rows("The Director will:", "The Deputy to The Director will: Advise.")
    assert _set_aside_carried_lead_ins(rows, failures) == rows and failures == []
