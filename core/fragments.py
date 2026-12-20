"""Bare headings and stubs in search results.

The extraction keeps every short clause it labels, and some are only a heading ("13. PROTECTION REQUIREMENTS.", "Incident Reporting.", "DELETED.") with nothing around them that says what is
required. A heading repeats the words a question uses, so it can outrank the real requirement under it. A short item that belongs to a list is different: its stored `explained_text` carries the
sentence that introduces the list ("Applications must include at a minimum: Copy of DD Form 214."), so it is not bare. (For a numbered heading the explained text is only the heading without its
number, which adds nothing.)

`is_bare_heading` is deliberately conservative: it flags only text that is short, carries no parent context, contains no modal or "required" wording, and reads as a heading (all capitals, a
trailing colon, a numbered or lettered title, or Title Case). Search uses it to rank such hits after the real requirements, never to drop them.
"""
import re

# A list marker or paragraph number at the start: "- (a) ", "a. ", "1.2.3 ", "(4) "
_MARKER = re.compile(r"^\s*(?:[\-•●]\s*)?(?:\(?[A-Za-z0-9]{1,3}[\.\)]\s+|\(?\d+(?:\.\d+)+\.?\s+)+")
_MODAL = re.compile(r"\b(shall|must|will|may|should|can|cannot|required?|requires|prohibited|not\s+be|is\s+to|are\s+to|ensure|responsible)\b", re.I)
_MAX_WORDS = 8
# Words that make a phrase a sentence, not a title: an article or a pronoun, "to be", or a preposition that links a doer to a thing ("Receive the report from DITCO.").
# Titles use "of", "and", "for", "in", "on" freely, so those do not count.
_SENTENCE_WORDS = {"the", "a", "an", "this", "that", "these", "those", "it", "its", "their", "his", "her", "is", "are", "be", "been", "being", "was", "were", "from", "with", "by", "to", "which", "who", "when", "if", "after", "before", "within", "upon", "into"}
# Verbs that open a requirement ("Establish ...", "Submit ..."): a phrase that starts with one is a statement even when every word is capitalized. A heading that happens to start with one is
# left where it ranks; hiding a real requirement costs more than leaving a heading in.
_LEADING_VERBS = {
    "establish", "receive", "submit", "ensure", "provide", "maintain", "develop", "conduct", "review", "coordinate", "report", "notify", "complete", "perform", "implement", "identify",
    "document", "assess", "approve", "validate", "gather", "contact", "make", "evaluate", "protect", "verify", "monitor", "update", "obtain", "request", "issue", "assign", "designate",
    "retain", "destroy", "store", "mark", "label", "train", "test", "audit", "scan", "patch", "encrypt", "restrict", "limit", "prohibit", "prevent", "respond", "investigate", "escalate",
    "forward", "send", "record", "track", "inspect", "certify", "authorize", "appoint", "determine", "define", "apply", "use", "follow", "comply", "adhere", "control", "manage", "secure",
    "serves", "serve", "ensures", "provides", "maintains", "develops", "conducts", "reviews", "coordinates", "reports", "notifies", "completes", "performs", "implements", "identifies",
}
_SMALL_WORDS = {"a", "an", "the", "of", "and", "or", "for", "to", "in", "on", "at", "by", "with", "per", "as", "vs"}


def _strip_marker(text: str) -> str:
    return _MARKER.sub("", text, count=1).strip()


def _title_words(words: list[str]) -> list[str]:
    """The ordinary words of a phrase: no small words, no acronyms, nothing without letters."""
    return [w for w in words if w.lower() not in _SMALL_WORDS and any(c.isalpha() for c in w) and not (len(w.rstrip(".,;:")) > 1 and w.rstrip(".,;:").isupper())]


def is_bare_heading(payload: dict) -> bool:
    """True for a short heading or stub with no parent context and no statement of what is required."""
    quote = (payload.get("source_quote") or "").strip()
    explained = _strip_marker((payload.get("explained_text") or "").strip())
    if not quote or len(quote) > 90:
        return False
    body = _strip_marker(quote)
    if len(explained) > len(body) + 5:
        return False                                   # the stored explanation adds the sentence that introduces its list
    words = body.split()
    if not words or len(words) > _MAX_WORDS:
        return False
    if not any(c.isalpha() for c in body):
        return True                                    # a lone number
    if body.endswith(":"):
        return True                                    # a lead-in ("AFPC/DPPSA will:") whose items are elsewhere
    if _MODAL.search(body):
        return False                                   # it says what must, shall or may happen
    if body.isupper():
        return True                                    # "PROTECTION REQUIREMENTS."  "DELETED."
    if words[0].strip(".,;:()").lower() in _LEADING_VERBS:
        return False                                   # it opens like a requirement ("Establish Enterprise Architecture.")
    if any(w.strip(".,;:()").lower() in _SENTENCE_WORDS for w in words):
        return False                                   # it reads as a sentence ("Establish the AF NC3 Enterprise Architecture."), so it is a statement, not a title
    ordinary = _title_words(words)
    if len(words) == 1:
        return body[:1].isupper()                      # "Eligibility."  "Facilities."
    # "Incident Reporting."  "Authorized Employee Requirements."  (two or more ordinary words, most of them capitalized)
    return len(ordinary) >= 2 and sum(1 for w in ordinary if w[:1].isupper()) / len(ordinary) >= 0.6


def rank_bare_headings_last(hits: list, payload_of=lambda h: h.payload) -> list:
    """The same hits, real requirements first in their given order, then the bare headings in theirs."""
    keep, late = [], []
    for hit in hits:
        (late if is_bare_heading(payload_of(hit)) else keep).append(hit)
    return keep + late
