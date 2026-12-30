"""A paragraph's run-in title is not a requirement; a short list item, or a sentence that asks for something, is."""
from __future__ import annotations

import pytest

from pipeline.parse_and_normalize import _is_run_in_title


def _check(raw: str, quote: str) -> bool:
    start = raw.index(quote)
    return _is_run_in_title(quote, raw, start, start + len(quote))


@pytest.mark.parametrize("raw,quote", [
    ("3.3. Manage Resources. Commanders must manage resources.", "3.3. Manage Resources."),
    ("3.1.1. Primary Mission Execution. This is the mission described in Mission Directives.", "Primary Mission Execution."),
    ("- 8.15. Entertainment Items. Units may buy entertainment items.", "- 8.15. Entertainment Items."),
    ("Text before.\n4.2.1. Safety Helmets (Hard Hats). Workers will wear helmets.", "Safety Helmets (Hard Hats)."),
])
def test_a_title_that_opens_a_numbered_paragraph_is_set_aside(raw, quote):
    assert _check(raw, quote)


@pytest.mark.parametrize("raw,quote", [
    ("4.2.1. Department of Defense.", "4.2.1. Department of Defense."),                          # nothing follows: an item, not a title
    ("The plan includes:\n- (1) Support Agreements. Attach them.", "Support Agreements."),       # an unnumbered list item
    ("3.3. Commanders Must Comply. They report yearly.", "They report yearly."),                 # not at the start of the paragraph
    ("3.3. Commanders manage resources. They report yearly.", "3.3. Commanders manage resources."),  # ordinary sentence case
    ("See 3.3. Manage Resources. More text.", "Manage Resources."),                              # words before the number
    ("3.3. PERSONNEL MUST WEAR SAFETY HELMETS. Supervisors enforce this.", "3.3. PERSONNEL MUST WEAR SAFETY HELMETS."),
    ("3.3. Notify AFOSI. Report incidents immediately.", "3.3. Notify AFOSI."),
    ("3.3. Personnel Will Not Smoke. Supervisors enforce this.", "3.3. Personnel Will Not Smoke."),
])
def test_anything_else_is_kept(raw, quote):
    assert not _check(raw, quote)
