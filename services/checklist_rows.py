"""Which checklist rows are requirements and which are context (a heading, or an example in a list).

Nothing here calls a model. A row is demoted to "context" only when it is plainly not an obligation; anything uncertain stays a requirement, because a checklist that
hides a real requirement is worse than one with a few extra rows. A row carrying a tier tag, "(T-0)" to "(T-3)", is a requirement by the document's own marking, always.
"""
import re

from core.fragments import _LEADING_VERBS, _MODAL, _strip_marker, is_bare_heading
from services.tier_tag import tier_of

REQUIREMENT, CONTEXT = "requirement", "context"

_OBLIGATION = re.compile(r"\b(?:shall|must|will|should|may|required|requires?|responsible|ensure|prohibited|not authorized|mandatory|no later than|within \d+)\b", re.IGNORECASE)
_LIST_MEMBER = re.compile(r"^(?:\(?[A-Za-z0-9]{1,4}[.)]|[-\u2022*])\s")   # "(a) ", "1. ", "b) ", "- ", "\u2022 " : another member of the same list
_EXAMPLE_LEAD = re.compile(r"^\s*(?:examples?(?:\s+include)?|for example|e\.g\.)\s*[:,]", re.IGNORECASE)


def _opens_like_instruction(text: str) -> bool:
    """"Submit reports." / "SUBMIT REPORTS.": starts with a requirement verb, so capital letters or an example prefix do not make it a title or an illustration."""
    words = _strip_marker(text.strip()).split()
    return bool(words) and words[0].strip(".,;:()").lower() in _LEADING_VERBS


def _states_obligation(text: str) -> bool:
    return bool(_OBLIGATION.search(text) or _MODAL.search(text) or _opens_like_instruction(text))


def _lead_in(item: dict) -> str:
    """The line that introduces this row when it is a member of a list ("Applications must include at a minimum:"), from the parent paragraph or from the passage just before the quote; "" otherwise."""
    parent = (item.get("parent_text") or "").strip()
    if parent.endswith(":"):
        return parent
    passage = item.get("passage") or ""
    marker = passage.find(">>")
    if marker <= 0:
        return ""
    for line in reversed(passage[:marker].rstrip().splitlines()[-40:]):
        line = line.strip()
        if line.endswith(":"):
            return line                                   # the line that introduces the list this row belongs to
        if not _LIST_MEMBER.match(line):
            return ""                                     # ordinary text between: the row is not in a list
    return ""


def row_kind(item: dict) -> tuple[str, str]:
    """(kind, reason): "requirement" with an empty reason, or "context" with "heading" or "example"."""
    quote = (item.get("source_quote") or "").strip()
    if tier_of(item) or not quote:
        return REQUIREMENT, ""
    if _EXAMPLE_LEAD.match(quote) and not _states_obligation(_EXAMPLE_LEAD.sub("", quote, count=1)):
        return CONTEXT, "example"
    if is_bare_heading({"source_quote": quote}):
        if _opens_like_instruction(quote):
            return REQUIREMENT, ""                       # capital letters alone do not make an instruction a title
        if not quote.endswith(":") and _OBLIGATION.search(quote):
            return REQUIREMENT, ""                       # "REMOTE ACCESS NOT AUTHORIZED." states a rule (a lead-in such as "Members shall:" only introduces its list)
        if _states_obligation(_lead_in(item)):
            return REQUIREMENT, ""                       # a short list member under "...must include:" is itself required
        return CONTEXT, "heading"
    return REQUIREMENT, ""


def label_rows(items: list[dict]) -> int:
    """Stamp each row with `row_kind` (and `context_reason` for context rows); returns how many are context."""
    context = 0
    for item in items:
        kind, reason = row_kind(item)
        item["row_kind"] = kind
        if reason:
            item["context_reason"] = reason
            context += 1
    return context
