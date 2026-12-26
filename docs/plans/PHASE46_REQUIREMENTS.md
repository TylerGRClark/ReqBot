# Phase 46 — an audit-ready checklist

*Owner goal (2026-10-08): use the checklist at work to audit units against an AFI within a week. One sheet per document, in document order (scenario checklists are a later goal). Plain statement of need: the whole requirement, not a fragment; where it came from; a blank place to record compliant or not and to take notes; a suggested audit question is worth trying.*

## Status

| WP | What | State |
|---|---|---|
| 46.1 | Audit layout: paragraph citation, role, complete passage, specific flags, compliance and notes columns | merged (#264, #265, #269): applies-to heading, verbatim passage, hints, citation (inferred ones marked), Flag column dropped. The sheet itself was redesigned later (#334, #335): the document's facts on top, column groups, the owner's column order, a Review marker column, alternating stripes, row height capped at the requirement; text ahead of the first numbered paragraph is shown as "Opening pages" |
| 46.2 | "Possible missed requirements" section (rule-based scan), same sheet | merged (#266): listed apart under a banner in the sheet, CSV, Markdown and the web preview **Removed 2026-10-23 (#366) with the text scan**: under clause labeling the scan's rows were all clauses the labeler had already judged not to be requirements (27 of 27), so checklist format 1.2 dropped `possible_missed`. Section 46.2 below is the original plan, kept as history. |
| 46.3 | Context attachment from the document's own structure | merged (#267): parent paragraph from the paragraph numbering, measured on the labeled AFI records (README of `eval/spike_results/wp_46_3`); the model resolver stays on hold |
| 46.4 | Draft audit questions, marked as drafts | merged and live: `reqbot questions` writes a side file the checklist reads (#268, #282, #293); actor rule #311; narrowed prohibition rule #315 (his ratings are in `~/reqbot-agent-docs/reqbot/STATE.md`) |
| 46.5 | Review on AFI 17-203 and one more AFI, with the owner | done: he reviewed the flagged rows and the possible-missed block and spot-checked AFI 17-203 the same night (2026-10-10: "Most of the requirements are here"); his findings became #299 (a table row cites its table) and #300. Further owner rulings (31 items, 2026-10-22) fed the clause-labeling test set. |

*Update 2026-11-13: Phase 46 is built. The library is 23 documents (15 Air Force publications, 5 DoD instructions, a CJCS instruction, CNSSI 1253, one NIST publication) re-run with clause labeling; documents of outline or control numbering can be given exact paragraph references by a [document style](../DOCUMENT_STYLES.md); figures and limits are in [Measured quality](../QUALITY.md). The "Possible missed" block no longer exists.*

## 1. What the checklist is today (read from `services/checklist_service.py`, `pipeline/checklist_export.py`, and the AFI 17-203 output)

One row per extracted requirement: source quote, paragraph reference (`source_ref`), section path, pages, tags, confidence, a status dropdown (not-started, in-progress, compliant, non-compliant, not-applicable) and a notes column already exist. `audit_question` and `evidence_to_request` are empty on every row. For AFI 17-203 (107 rows): 97 have a paragraph reference; **all 107 are flagged "requires review"** because every confidence is below the 0.8 threshold, so the flag carries no information; many rows are fragments with no subject ("Research actions that can be taken to respond to and eradicate the risk and/or threat.") or table scraps ("and the Primary Recipient will be"), or descriptive sentences. A rough scan found 25 of 45 sentences with shall, will, must or should in that document not covered by any row. Recall measurements elsewhere (WP-45.11) say about 6 in 10 known obligations reach the index.

## 2. Work packages

**46.1 Audit layout (deterministic, no model).** Per row, add: `applies_to` (the leaf heading, only where the frozen WP-45.1(d) rule H3 says it names the responsible party), `passage` (the document's own text around the quote: the quote's chunk, preceded by the tail of the previous chunk when the quote starts mid-list or mid-sentence; verbatim, quote located), and `item_flags` (specific, rule-based: `starts_mid_sentence`, `no_subject`, `descriptive_only`, `table_fragment`). `requires_human_review` and `review_reasons` are unchanged in the JSON (including `profile-mismatch`, `missing-source-ref`, and `low-confidence`); what changes is the sheet: it shades a row, and its Flag column says Yes, only when the row has a specific hint or a reason other than low confidence, because low confidence alone is true of nearly every row and separates nothing. The numeric confidence stays in its column. Export: one sheet, document order; columns Ref, Applies to, Requirement, Passage, Status, Notes, Flags, then the trace columns. The checklist envelope goes to `format_version` 1.1; fields are only added. The requirement JSONL, Qdrant payloads and embeddings are not touched. Acceptance: deterministic tests; on AFI 17-203 every row has a passage that contains the quote; the owner reads 30 rows.

**46.2 Possible missed requirements.** A rule-based scan of each document's chunk text for sentences with a modal or obligation phrase, and for imperative list items under a heading that assigns a duty, not covered by any extracted quote (containment either way, 40 characters minimum, as in WP-45.11). They appear at the end of the same sheet under a clear label, flagged `possible_missed`, are not counted as items, and are never auto-promoted. Acceptance: the scan's list on AFI 17-203 is read by the owner; the share that are real obligations is reported, not claimed in advance.

**46.3 Context attachment from structure.** AFIs number paragraphs as a hierarchy (3.6.2.4 sits under 3.6.2, under a role heading). Registered separately before any run: a rule-based parent from the paragraph-number hierarchy and the H3 heading, scored on the WP-45.7 labeled sets (dev: `resolver_gold` selection half; test: `fresh_gold`, once) against production's stem and the resolver's. The WP-45.7 attachment scorer is known to be asymmetric (it credits a predictor's party-less list-item fragment as `right` when it overlaps the lead-in text, while production's identical fragment is scored from the human `stem_verdict`; WP-45.8 plan section 1), so the comparison uses one rule for every predictor: a value counts as `right` only if it overlaps the adjudicated lead-in text **and** names a party or a governing clause (contains a modal word, ends with a colon, or carries an actor-heading word). Both the stricter and the original scoring are reported. It is shown on the sheet only as "Context (auto-detected)" and only where its measured precision is high; the passage is always shown. The model resolver (WP-45.8) is the fallback and needs the owner's answers to the plan's stop-and-ask items before it enters the pipeline.

**46.4 Draft audit questions.** One short question per row drafted from the quote and its context, labeled a draft, never replacing the requirement text. A generation call (not a selection), so it is a new model call at checklist time; first as an experiment (a few documents, scratch, the owner reads 30 and rates each usable / needs edit / wrong), adopted only if most are usable. `evidence_to_request` stays empty until a separate decision.

**46.5 Review.** Generate AFI 17-203 and a second AFI the owner names; he reads a sample; fixes follow.

## 3. Rules for this phase

- Every change is a branch and a pull request reviewed by the bots; merge on green CI.
- Deterministic first. Anything a model produces is labeled as such and never replaces verbatim text.
- Nothing is dropped: rows that look weak are flagged, not removed.
- Measure before claiming: what is read by the owner is reported as a count of what he rated.

## 4. Not in this phase

Scenario checklists, several sheets per document, evidence mapping changes, any change to extraction, chunking or the saved requirement records.
