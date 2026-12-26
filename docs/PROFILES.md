# Profiles

A profile is a JSON file at `profiles/<name>.json` that configures ReqBot's pipeline for a
specific compliance domain. Today only `cybersecurity` is a real profile; see
[Adding a new profile](#adding-a-new-profile) before assuming a second one is a small change.

The loader (`core/profiles.py`) validates every top-level field's type and rejects any top-level
key it doesn't recognize. That guarantee doesn't extend below the top level, though: nested content
inside `checklist_guidance` other than its one defined sub-field (`evidence_categories`) is neither
type-checked nor rejected — see that field's row below. `core.profiles.load_profile()` is the only
supported way to read a profile; nothing else parses `profiles/*.json` directly.

## Status (2026-12-08): the profile is an internal setting

The profile is **not shown** on the checklist sheet, the Markdown export, the checklist page, the Library, or the requirement page: a reader of a personnel checklist should not be told
"cybersecurity", and the profile does very little today (see the table below). The command-line and API option, the stored `domain_profile` and the JSON and CSV exports are unchanged, so
scripts still see it. More profiles are on hold until a second one is shown to help: nothing has measured whether profile-specific settings improve a checklist, and a "general" profile would
differ from `cybersecurity` only in its name and tags. If one is added later, make a checklist default to the document's own recorded profile (not a hard-coded one) and relabel the
documents already loaded, or every row would carry a profile-mismatch note.

## Schema

### Required fields

| Field | Type | Consumed by |
|---|---|---|
| `name` | `string` | Must match the filename (`profiles/foo.json` must have `"name": "foo"`) — checked last, after every other validation passes. |
| `obligation_verbs` | `string[]`, non-empty | **No longer in the extraction prompt.** Until October 2026, requirement finding (Step C, the list-writing step, since deleted) substituted this list into the prompt's `{obligation_verbs}` placeholder. Clause labeling (`pipeline/clause_labeling.py`), which replaced it, uses a frozen prompt that does not list verbs. The field is still required, and `services/checklist_audit.py` uses the single-word entries as extra imperative verbs when it sets a row's hint flags. |
| `skip_sections` | `string[]`, empty allowed | Chunking (`pipeline/chunk_text.py`) — section headings to exclude from the corpus (e.g. `"GLOSSARY"`, `"REFERENCES"`). Takes effect on every ingest — docling (structure-aware parsing) is the only ingestion path as of WP-34.1, so there's no longer a legacy fallback where this field silently no-ops. |
| `domain_tags` | `string[]`, non-empty | **Currently unused.** Enrichment (which assigned and checked tags) was removed in October 2026; normalizing still filters any tag a record carries against this list, and the query-rewrite prompt lists it, but nothing assigns tags. The field stays required. |
| `requirement_types` | `string[]`, non-empty | **Currently unused**, for the same reason as `domain_tags`. The field stays required. |

### Optional fields

| Field | Type | Default | Consumed by |
|---|---|---|---|
| `description` | `string` | `""` | Not consumed by the pipeline — human-readable only. |
| `version` | `string` or `null` | `null` | Not consumed by the pipeline — informational only. |
| `checklist_guidance` | `object` | `{}` | **Currently not consumed anywhere in the pipeline.** Validated (see below) and round-tripped through `load_profile()`, but no code in `services/checklist_service.py` or `pipeline/checklist_export.py` reads it yet — populating it today has no effect on generated checklists. Its only defined sub-field is `evidence_categories` (`string[]`), which is schema-validated the same way as the other list fields but is likewise unread. Treat this as a reserved-for-future field, not live configuration. |

### Validation rules

- **Unknown top-level fields are rejected outright** — `load_profile()` raises `ValueError` on any
  top-level key not in the required/optional lists above. This does not apply recursively:
  `checklist_guidance` accepts arbitrary unvalidated nested keys other than `evidence_categories`
  (e.g. `{"checklist_guidance": {"typo": 123}}` loads without error).
- `obligation_verbs`, `domain_tags`, and `requirement_types` must be **non-empty** lists of strings —
  an empty list here would produce either a broken prompt or validation that silently
  accepts/rejects everything. `skip_sections` is the one list field allowed to be empty.
- Every list item must be a string; a non-string item anywhere raises `ValueError` naming the exact
  index.
- `name` in the file must match the filename stem exactly (`profiles/cybersecurity.json`'s `name`
  field must be `"cybersecurity"`) — checked only after every other check passes.
- Profile names can't contain path separators (`/` or `\`) — `load_profile()` rejects those before
  even trying to open a file.

## `profiles/test-domain.json` is not a second real domain

It exists purely as a minimal fixture for pipeline plumbing tests (`"Minimal test profile for
pipeline plumbing validation only. Not a real domain."` — its own `description` field says as
much). Don't treat it as precedent for what a second real profile should look like; it deliberately
has the bare minimum required fields and nothing else.

## Operational note: the profile and requirement finding

Requirement finding (clause labeling, `pipeline/clause_labeling.py`) does not read the profile: the
same frozen prompt labels every document, and its resume ledger is keyed by the clauses, the model
and the prompt. (The list-writing step it replaced bypassed its cache for any non-default profile;
that gap went away with it.) The profile still decides the sections chunking skips, the
normalizing checks and the checklist.

## Should you add a second profile right now?

Probably not yet (decision recorded 2026-07-27, see `docs/plans/TODO_future_improvements.txt`'s
Decisions and Guardrails #8). Cybersecurity is meant to be the first domain, not the only one
(`docs/plans/PRODUCT_PRD.md`'s PR-2 names `hr_policy`/`safety`/`finance`/`acquisition` as future
candidates) — but three things make now a bad time to actually build one: no source documents exist
yet for any candidate domain, testing a new profile is expensive (see the cache-bypass note above),
and the one existing profile still leaks cybersecurity-specific assumptions into supposedly generic
code (e.g. `evidence_service.py`'s synthesis prompt hardcodes NIST control-family vocabulary —
tracked as Phase 32's WP-32.7). Revisit once that's actually fixed, not before.

## Adding a new profile

1. Create `profiles/<name>.json` with the five required fields above, matching `name` to the
   filename.
2. Decide `obligation_verbs` (required, but no longer shapes the extraction prompt; it only adds extra imperative verbs to the hint flags) and
   `domain_tags`/`requirement_types` (nothing assigns them now) for
   the new domain — get them right before a real ingest run rather than iterating against
   production data.
3. Pick `skip_sections` — it applies on every ingest (see above).
4. Run `python3 cli/reqbot.py ingest <doc.pdf> --profile <name>` and expect a full extraction pass
   (no cache) per the operational note above.
5. `checklist_guidance` can be included for forward-compatibility but has no effect today — don't
   spend design time on it expecting a behavior change.

## Domain profiles and document styles

A **domain profile** (this page) says what a document is *about*: duty wording, sections to skip, checklist guidance. A [**document style**](DOCUMENT_STYLES.md) says how a document *type* is laid out and numbered (an outline of `1.` `a.` `(1)`, control IDs such as `AC-2`, tables of controls). They are independent and a document has both: for example the `cybersecurity` profile with the `outline-dod` style. Styles live in `doc_styles/`, separate from `profiles/`, because the profile loader rejects unknown keys and the two answer different questions.
