# Architecture overview

[Documentation index](README.md) · [Configuration](CONFIGURATION.md) · [Operations](OPERATIONS.md)

ReqBot has two main workflows: turn PDFs into validated requirement artifacts,
then query an index built from those artifacts. The CLI, web application, HTTP
API, and MCP server expose those workflows.

## Components and ownership

| Component | Responsibility |
|---|---|
| `pipeline/` | Parse PDFs, chunk source text, extract/validate requirements, export artifacts, and build indexes. |
| `core/` | Configuration, domain profiles, document styles and the shared numbering rules, artifact selection, retrieval, synthesis, and shared utilities. |
| `services/` | Return structured search, trace, comparison, evidence, checklist, status, and configuration results; `job_service.py` queues long commands and runs them one at a time as child processes (state under `<processed_dir>/.jobs/`). |
| `cli/` | CLI and interactive-shell command parsing and presentation. |
| `api/` | HTTP request validation, error mapping, and frontend serving. |
| `mcp_server/` | Read-only tools over shared services: stdio for a local AI client, and an optional HTTP door (`network.py`) for other machines. |
| `frontend/` | Browser screens and presentation; calls the HTTP API. |
| Ollama | Dense embeddings and local extraction, query, and synthesis model calls. |
| Qdrant | Rebuildable dense/sparse requirements and source-context indexes. |
| Re-ranker service (optional) | A cross-encoder over HTTP (`rerank_server/`) that re-orders search results when `rerank_url` is set. |

Interfaces own presentation and request validation. Retrieval belongs in
`core/ask.py`; pipeline sequencing belongs in `pipeline/run_pipeline.py`.
The [developer reference](../ARCHITECTURE.md) contains the module/import map.

## From document to requirements

| Stage | Work | Main output |
|---|---|---|
| PDF reading | Docling (with its PDFium backend) reads layout, headings, tables, and page provenance. Paragraph numbers the reader files apart from their text are put back at the start of it (`pipeline/list_numbers.py`); words are never changed. Under a document style with a reference grammar, each item is also labeled with the paragraph or control it sits under. | `*_ancestry.json` and an in-memory parsed document. |
| Chunking | Structure-aware chunking adds section paths and parent context; the profile can exclude sections. Under a document style, each chunk also records where its labeled items sit in its text (`reference_spans`). | `*_chunks.jsonl` |
| Requirement finding | Clause labeling: rules cut each chunk's raw text into clauses (sentences, list lines, table lines) with their exact offsets; a local model (the configured extraction model; measured with `ornith:35b`) gives each clause one label, four per call: DUTY, PROHIBITION, PERMISSION, NOT_REQUIREMENT or UNSURE. Every clause not labeled NOT_REQUIREMENT becomes a row whose quote is the clause itself, the **root**, never edited. The source reference is found by rule and says how (`source_ref_origin`). The batch ledger (raw responses) makes a re-run resume. It replaced, in October 2026, the step that asked the model to write a list of requirements. | `*_extracted_requirements.jsonl` |
| Normalizing and checking | One step, doing several jobs: refuse an extraction file from the old step, check each clause against its offsets (`clause_offset_mismatch`), drop junk (a repeated heading, a definitional pointer; a lead-in that ends in a colon is kept as a row; there is no working change-log rejection yet), attach page and section metadata, deduplicate, build the explained text (the clause without its list marker, with its list's lead-in in front), and assign IDs (hashed from the root). | `*_requirements_normalized.jsonl` |
| Totals and final file | Aggregate the selected output and record statistics. | `*_final_output.json`, `*_stats.json` |
| Index requirements | Embed selected requirement artifacts with dense Ollama embeddings and sparse BM25 features. | Qdrant `grc_requirements` |
| Index context | Embed source chunks with the same dense/sparse strategy. | Qdrant `grc_context` |

Older documents, log lines and command options name the stages by letter; the naming map
in section 6 of the [redesign plan](plans/PIPELINE_REDESIGN_PLAN.md) translates them. New work uses
the names by job.

The same flow as a picture, laid out as the [redesign plan](plans/PIPELINE_REDESIGN_PLAN.md) lays it out:
one job per step (GitHub draws it from the text below it). Green steps are built and run on
their own; amber steps work today but still run inside the normalizing module together with other jobs;
grey dashed steps are in the plan and not built, or switched off. The steps run in order, but not
every record takes every path: records whose offsets do not match or that are empty are set aside, and
only rows the faithfulness check flags go through repair.

```mermaid
flowchart TD
    subgraph READ["Read the document"]
        N1["1 PDF reading<br/>PDF to a structured document"]
        N2["2 Chunking<br/>cut into chunks, keep the raw text"]
    end
    subgraph FIND["Find the requirements"]
        N3["3 Requirement finding<br/>clauses cut by rule, each labeled by a local model<br/>(35B measured); the row is the clause"]
        N4["4 Anchoring<br/>the splitter's offsets, checked<br/>against the clause<br/>(inside the normalizing module today)"]
        N5["5 De-duplication<br/>collapse the same quote<br/>from the same reference<br/>(inside the normalizing module today)"]
    end
    subgraph BUILD["Build what a reader sees"]
        N6["6 Context attaching<br/>list marker off and lead-in in front, beside<br/>the clause, never replacing it<br/>(inside the normalizing module today)"]
        N7["7 Screening<br/>flag the clear non-requirements,<br/>judging the explained text<br/>(not built: junk filters still<br/>run first, in the<br/>normalizing module)"]
    end
    subgraph CHECK["Check and repair (planned)"]
        N8["8 Faithfulness check<br/>does the explained text still mean<br/>what the quote means? 14B model<br/>(not built)"]
        N9["9 Repair<br/>one attempt at a better version<br/>(not built)"]
        N10["10 Re-check<br/>the same check on the repaired text<br/>(not built)"]
    end
    subgraph PUBLISH["Publish"]
        N11["11 Totals and final file"]
        N12["12 Search indexing<br/>dense and sparse vectors into Qdrant"]
    end
    FAIL["Rejected records<br/>kept in a failures file"]
    CL["On demand: checklist building<br/>citation, passage, flags, draft questions<br/>no model call"]
    DQ["On demand: draft questions<br/>14B model, written to a side file<br/>(reqbot questions)"]

    N1 --> N2
    N2 --> N3
    N3 --> N4
    N4 --> N5
    N5 --> N6
    N6 --> N7
    N7 --> N8
    N2 -.->|"chunk text"| N4
    N2 -.->|"chunk text"| N6
    N4 -->|"offsets do not give back the clause"| FAIL
    N7 -->|"empty, heading echo"| FAIL
    N8 -->|"ok"| N11
    N8 -->|"flagged rows only"| N9
    N9 --> N10
    N10 -->|"kept, and flagged if it still fails"| N11
    N11 --> N12
    N6 --> CL
    CL -.->|"rows to ask about"| DQ
    DQ -.->|"read back by the checklist"| CL

    classDef built fill:#d1fae5,stroke:#059669,color:#064e3b;
    classDef inside fill:#fef3c7,stroke:#d97706,color:#78350f;
    classDef planned fill:#f3f4f6,stroke:#6b7280,color:#374151,stroke-dasharray: 5 5;
    classDef side fill:#e0e7ff,stroke:#4f46e5,color:#1e1b4b;
    class N1,N2,N3,N11,N12,CL,DQ built;
    class N4,N5,N6 inside;
    class N7,N8,N9,N10 planned;
    class FAIL side;
```

### Document styles and paragraph references

A **document style** (`doc_styles/*.json`) says how one kind of document is numbered; a domain profile says what it is about. The default is `auto`: the style is chosen from the first page and the file name once the PDF has been read (`core/style_detection.py`, rules in `doc_styles/detection.json`). A style you name always wins, and `general`, which changes nothing, is used when the type is not recognized. What was asked for, what was chosen, and why are recorded in the run's stats. Under a style with a reference grammar (`outline-dod` for DoD and CJCS instructions, `nist-controls` for NIST 800-53 and 800-171, `control-tables` for CNSSI 1253) the PDF reading step labels every item with its paragraph or control, chunking records where each labeled item sits in a chunk's text, and normalizing gives each requirement record an optional `reference` field (`Encl A, 5.k`, `AC-2(1)`, `IA-5(8)`), read from the span that holds the clause's own offset. The field is separate from `source_ref`, so requirement IDs, quotes, and embedded text do not change. See [Document styles](DOCUMENT_STYLES.md).

### How one requirement is treated, by kind

Not every requirement takes the same path. This chart follows one quote through the places where
the code makes a different choice depending on what the quote is. Red boxes are records that are
set aside. Where a box says "the plan flags these instead", the redesign plan replaces a
rejection with a flag.

```mermaid
flowchart TD
    Q["A clause kept by requirement finding<br/>(labeled anything but NOT_REQUIREMENT)"]

    Q --> E1{"Empty, or a heading repeated<br/>as if it were a requirement?"}
    E1 -->|yes| R1["Rejected"]
    E1 -->|no| E3{"A definition pointer<br/>such as X, as defined in Y?"}
    E3 -->|yes| R3["Rejected"]
    E3 -->|no| A["Kept: its offsets in its chunk<br/>are exact by construction"]

    A --> X["Sentence: the clause without its list marker"]
    X --> L{"A list item?"}
    L -->|"yes, and a line above ends in a colon"| L1["That lead-in attached in front"]
    L -->|"yes, no such line"| L2["Stays a bare list item"]
    L -->|no| C0
    L1 --> C0
    L2 --> C0
    SCAN --> C0

    C0{"Where does it sit?"}
    C0 -->|"in a table"| C1["Cited by the table caption;<br/>no responsible party read from the heading"]
    C0 -->|"a numbered paragraph"| C2["Cited by its paragraph number;<br/>party from the numbered ancestors"]
    C0 -->|"an unnumbered paragraph"| C3["Cited by the nearest number before it,<br/>marked inferred; party from the section path"]
    C0 -->|"cover pages, or a template"| C4["Cited as Front matter (shown as Opening pages),<br/>or by the figure caption"]

    C1 --> Y
    C2 --> Y
    C3 --> Y
    C4 --> Y
    Y{"Starts in lower case, a table scrap,<br/>a definition, or not found in its passage?"}
    Y -->|yes| Z1["Row kept and flagged; no draft question"]
    Y -->|no| P{"Wording with a negation?<br/>(shall not, must not, cannot, never, prohibited, forbidden,<br/>a sentence that opens with Do not, or is not authorized,<br/>permitted, allowed, appropriate, acceptable)"}
    P -->|yes| P1["Prompt adds: this forbids something,<br/>ask whether it is avoided"]
    P -->|no| P2["Standard prompt"]
    P1 --> M["Model writes one question,<br/>or null for a permission,<br/>a description or a fragment"]
    P2 --> M
    M --> K["Marked for review if a term, or the actor,<br/>is not in the row itself"]

    classDef reject fill:#fee2e2,stroke:#dc2626,color:#7f1d1d;
    classDef keep fill:#d1fae5,stroke:#059669,color:#064e3b;
    classDef note fill:#e0e7ff,stroke:#4f46e5,color:#1e1b4b;
    class R1,R3 reject;
    class Z1 note;
    class K keep;
```

What this chart does not show is that several things are *not* decided by kind. Requirement
finding sends every clause through the same prompt, whether it is a sentence, a list line or a
table line. The labeler's `clause_label` (DUTY, PROHIBITION, PERMISSION or UNSURE) is stored on
each row, but nothing downstream acts on it yet except the checklist's `labeled_unsure` flag; the
later steps each rediscover what they need from the wording, with their own rules.

One of those rules is under test: the negation test in the chart reads a plain "does not" in a
condition or a description ("... if this capability does not exist") as a prohibition, which can
turn a duty into the question "does the unit avoid ...". A narrower test is being evaluated.

A note on the red boxes: before clause labeling, in the October 2026 runs of the 13 documents,
only three kinds of rejection occurred: not found in the chunk (117 records; that check was
deleted with the switch, since a clause is the document's own line), cut-off fragment (93) and
repeated heading (40). A change-log rejection does not exist: an earlier one read a generated
description, which is always empty, and was removed.

### Planned changes

The [pipeline redesign plan](plans/PIPELINE_REDESIGN_PLAN.md) describes where the pipeline is
going. Built so far: clause labeling as requirement finding (so every root is the document's own
line and exactly located), the root kept untouched with the explained text beside it, enrichment
and the description check removed, `confidence` dropped, and readers showing the explained
text. Also built since: rule-based requirement kinds (which rows get a draft question) and document styles with paragraph references. Still to come: the normalizing module split into separate steps and screening on the
explained text.

The CLI `ingest` command runs indexing by default. The direct pipeline script
writes artifacts by default and requires `--index` to index. See [CLI](CLI.md)
and [Operations](OPERATIONS.md#resume-an-interrupted-run).

### What validation establishes

Since clause labeling, every root is a clause cut from the chunk's own raw text by rule, with its
offsets; the model only labels it. Normalizing checks that the offsets give back the clause
(`clause_offset_mismatch` otherwise, never expected). So every accepted root is word for word in its
chunk by construction. What the labels do not establish is that every kept clause is a requirement
or that every requirement was kept: the labels are a model's judgement (UNSURE rows are kept and
flagged `labeled_unsure` on the checklist).

The explained text is built beside the root (`pipeline/sentence_expand.explain_records`): the clause
with its list marker taken off, and, for a list item, the lead-in line it belongs to in front
(`pipeline/lead_in.py`), stored in `explained_text`, with its pieces in `explained_parts` and a short
note of what was done in `explain_notes`. A row from a table grid also gets its table's caption and
column headers from the table's own text (`pipeline/table_header.py`): `explained_text` reads
"Table E-1: Title. ID: CP-9(1) | Control Text: ... | Defined Value: ...", and `explained_parts` holds a
`table_context` part in front of the unchanged `sentence` part. `source_quote` is never replaced.

Records written before the switch keep their old fields (`parent_stem`, `embedding_text`,
`merged_roots`, anchor statuses other than exact); readers still accept them, but normalizing
refuses an old extraction file: re-run requirement finding on that folder.
The pipeline writes no generated descriptions (enrichment and the description check were removed in October 2026). Inspect logs
and failure artifacts when assessing a run. Human review of source quotes remains necessary.

## Checklists

A checklist is built on demand from the newest processed run of a document; building it
never calls a model. Each row is one requirement with its citation, section heading,
the paragraph it sits under (the number read from the row, else one worked out from the numbered text before the quote and marked "(inferred)", else, for a document ingested under a document style, the record's exact `reference`), who it applies to,
the surrounding passage with the quote marked, and hint flags (for example "starts
mid-sentence" or "table fragment"). Draft audit questions
come from `reqbot questions`, which writes a sidecar file (`*_audit_questions.jsonl`) that
the checklist reads; they are drafts for the auditor to check.

Two things are marked on rows at build time, by rule, and nothing is removed:

- **Context rows.** A bare heading, or an illustration in an example list, is
  marked `row_kind: context` and shown apart from the requirements
  (`services/checklist_rows.py`). Anything uncertain stays a requirement, and a
  row with a tier tag such as `(T-1)` always does.
- **Memorandum notes.** When the publication's own guidance memorandum (the pages
  in front of it) rewrites or deletes a paragraph or chapter, the affected rows
  say "May be superseded" with the memorandum's page (`core/memo_changes.py`).
  Search results carry the same note. Only the Air Force instruction style of
  memorandum is read, so no note does not mean nothing changed.

How one checklist is put together. Building it reads files only; the one model call is the
separate `reqbot questions` step, whose output the checklist reads back:

```mermaid
flowchart TD
    RUN[("Newest processed run<br/>requirements file: gated, else enriched, else normalized<br/>*_chunks.jsonl")]
    ROWS["Rows from extracted requirements<br/>citation, section heading, parent paragraph,<br/>who it applies to, passage with the quote marked,<br/>hint flags"]
    SIDE[("Draft questions<br/>*_audit_questions.jsonl")]
    APPLY["Question and review marks added<br/>no model call"]
    OUT["Checklist: sheet, CSV, JSON, Markdown,<br/>web screen, MCP tool"]
    WRITE["reqbot questions --doc<br/>separate step, local model<br/>asks for a question for each eligible row<br/>(none for fragments, definitions, descriptions, permissions)"]

    RUN --> ROWS
    ROWS --> APPLY
    SIDE --> APPLY
    APPLY --> OUT
    ROWS -.->|"rows to ask about"| WRITE
    WRITE --> SIDE
```

## Artifacts and the source of record

Keep original PDFs and complete processed run directories. They allow inspection,
resume, later validation, and rebuilding without asking the extraction model
to regenerate the corpus.

| Artifact | Purpose |
|---|---|
| `*_ancestry.json`, `*_chunks.jsonl` | Source structure and the text the clauses are cut from. |
| `*_raw_responses.jsonl` | The clause labeler's ledger: one line per batch of clauses (labels, raw answer, status complete, unparsed or failed); resume evidence. |
| `*_extracted_requirements.jsonl`, `*_parse_failures.jsonl` | One row per clause not labeled NOT_REQUIREMENT; batches whose answer could not be read (their clauses kept as UNSURE). |
| `*_requirements_normalized.jsonl`, `*_normalization_failures.jsonl` | Accepted normalized records and rejection reasons. |
| `*_requirements_enriched.jsonl`, `*_requirements_gated.jsonl`, `*_description_gate_failures.jsonl` | Written by runs from before October 2026 (descriptions, then the description check). No current stage writes them; readers still use them in older run folders. |
| `*_final_output.json`, `*_stats.json` | Aggregated export and run metrics. |
| `*_audit_questions.jsonl` | Draft audit questions written by `reqbot questions`; read by the checklist. |
| `*_criticality.jsonl` | Rough criticality scores written by `reqbot questions` (a second model call per row); read by the checklist, which shows a Critical, High, Medium or Low band by rank within the document. |

Some artifacts are absent when their stage is skipped or fails. Reindex and
checklist generation share an artifact resolver: pick the run with the most
recently modified requirement artifact, then prefer gated over enriched over
normalized, provided the higher tier is not older than a lower tier. A stale
gated file must not override a later normalization rerun.

The document-listing service instead counts the latest normalized files. Its
counts describe processed artifacts, not a live Qdrant inventory.

## Search and trace

Search can rewrite the question into retrieval keywords and generate a HyDE
hypothesis. Dense question/hypothesis embeddings and sparse keyword features
retrieve candidates; reciprocal rank fusion combines the ranked lists.
Document, tag, and requirement-type filters constrain results.

An RRF score is a ranking score, not a probability of correctness. Optional
context fetches the source chunks linked to returned requirements from
`grc_context`. It does not alter stored requirements.

Trace looks up a known requirement ID and returns its payload, other records
sharing its citation, and optional surrounding chunk text. Shared references
help comparison; matching `source_ref` values are not proof of equivalent scope.

Answer synthesis is a separate, optional step over retrieved records. It can
use local Ollama, an explicitly configured remote provider, or be disabled.
Local retrieval still requires Ollama when remote synthesis is selected.
When `rerank_url` is set, search sends the fused top candidates to the re-ranker service
(a cross-encoder in `rerank_server/`) and orders them by its scores. If the setting is empty
or the service is down, results keep their fusion order and the response carries a warning.
The service loads its model on the first request and frees GPU memory after a quiet period.

## Indexes and identity

`grc_requirements` stores requirement payloads and vectors. `grc_context` stores
source chunks and vectors. Indexed payloads retain embedding model/dimension
provenance; result warnings help identify a corpus built with another model.
Each requirement payload also carries `citation`, the reference the checklist gives
that row (a paragraph number, a table such as `Table 3.1`, `Front matter`, which readers see as "Opening pages"), read from
the document's own text when the index is built by the same function the checklist
uses (`services/checklist_service.py`, passed to the indexer by the CLI's indexing commands and by the direct scripts' `--index` path). It
sits beside `source_ref` and never replaces it: Evidence groups by `source_ref`, and
the embedded text carries it, so the label changes no vector. Readers show
`citation`, else `source_ref` (`core/display.py: requirement_citation`).

- `doc_key`: PDF filename stem used for artifact lookup and checklists.
- `source_pdf`: PDF filename used in source filters and presentation.
- `document_id`: PDF-content-derived identifier in normalized/indexed records.
- `requirement_id`: record identifier returned by search and accepted by trace.
- `chunk_id`: link to the source chunk within that document.

Use returned identifiers instead of fabricating IDs. A filename stem is not
interchangeable with the content hash in every interface.

Reindex builds replacement collections and swaps aliases after each successful
build. Requirements and context have separate swaps; the pair is not one
transaction. Migrating a plain collection to an alias can require a brief
availability gap. See [Operations](OPERATIONS.md#rebuild-the-search-indexes).

## Files from outside

A PDF from an unknown source can attack the software that reads it, or carry text a person cannot see that is meant for an AI model. Opening the PDF is the only step that touches
its bytes; everything after (chunking, requirement finding, embedding, indexing) works on the document Docling returns. The defenses follow that split. Setup is in
[Deployment](DEPLOYMENT.md#reading-pdfs-from-outside), the duties in [Operations](OPERATIONS.md#files-from-outside-what-you-own), the settings in [Configuration](CONFIGURATION.md), the design and its
history in [the intake plan](plans/HOSTILE_PDF_INTAKE_PLAN.md).

| Layer | What it does | State |
|---|---|---|
| Intake checks (`services/intake_service.py`) | Admin-only upload; plain file name, `%PDF-` at byte 0, 100 MB and 1,500-page caps. The page count is read in an isolated child (no keys or service addresses, empty working folder, no file writes, memory/CPU/open-file limits). | On |
| Sealed reader (`pipeline/sealed_read.py`) | Docling runs in a separate child with a scrubbed environment and no model-hub access; only its JSON document comes back, validated against the document model, with a size cap. Docling's models are in the Docker image (fetched at build time), or fetched once at first start on a source install, so no one maintains a models folder. | Off by default (`REQBOT_SEALED_READ`) |
| Container wall (`deploy/wall_runner.py`, `pipeline/wall_client.py`) | The read, and the upload's page count, happen in a throwaway container: no network, read-only filesystem, no capabilities, no secrets, unprivileged user, memory/CPU/process caps. A small separate runner starts the containers, and it does not hold the Docker socket either: a narrow guard (`deploy/docker_guard.py`) is the only holder, and refuses everything except creating and managing that one sealed shape. The app exchanges files with the runner through a spool folder and never gets the Docker socket. Output is two or three named files, size-capped, framed on a pipe. If the wall is on and the runner is down, reads fail; they never fall back. | Off by default (`REQBOT_SEALED_WALL_DIR`); on in the enterprise setup |
| Hidden-text check (`pipeline/hidden_text.py`) | No model. Runs inside the reader on the PDF's own page content and finds text that is invisible (render mode 3), the page's own color, transparent, under 2 pt, or off the page, with an exemption for the text layer of a full-page scan. Only counts, pages and reasons leave the reader, never document text. By default a file with hidden text is **held**: the ingest job stops before anything is indexed and an admin approves or leaves it rejected. An approval names the exact file (its digest), and the reader reads one private copy of the PDF, so a swapped file is held again. | On with the sealed reader; `REQBOT_HIDDEN_TEXT` = `hold` / `report` / `drop` |
| Invisible-character scrub (`core/text_scrub.py`) | Removes Unicode tag characters, bidirectional overrides, zero-width and stray control characters from the text before chunking. Visible wording is never changed (no Unicode normalization). | Always on |
| Adversarial tests | A decompression bomb, fake headers, encrypted, truncated and looping files must fail cleanly. | Test suite |

**Not built.** Customer accounts, tagging each upload with its owner and keeping uploads in a separate collection from the curated library; a Qdrant API key and quotas; a signed, versioned
runner image. Until the first of these exists, **do not accept uploads from the open internet**: the wall protects the machine, but nothing yet separates one uploader's text from another's in
search.

**Limits.** A full-page picture is trusted to carry a scan's text layer, so invisible text under a forged scan is not reported (the model-side defense is that document text is data and is never
given tools). A reader that has been compromised can lie about its own audit result, so the check is a tripwire against ordinary hidden text, not a guarantee. The check was run over the 97 library
PDFs on 2026-12-18 ([Measured quality](QUALITY.md#hidden-text-check)).

### The public checklist service

A PDF in, an Excel checklist out, and nothing kept ([plan](plans/PUBLIC_CHECKLIST_PLAN.md)). A calling server holds a **service key** (`core/service_keys.py`; it names the server, never a person) and uses three routes
(`api/routes/public_checklists.py`): submit, status, and a one-time download. A submission is streamed into a private scratch folder (`core/scratch.py`: owner-only, unguessable name, no file name kept) and queued
as a `checklist` job (`services/job_service.py`: waiting cap, one per person per key, states queued / running / ready / failed / expired). The job runs `reqbot checklist-run` (`cli/reqbot.py`): the normal pipeline with
indexing off and the sealed reader forced on (hidden text is refused, not held), then the existing checklist code, then everything but the workbook is deleted. The workbook is handed over once, and then the folder, the
record and the log are gone; a sweep removes anything uncollected after an hour. A ticket is long and random, only its digest is stored, and it works only with the key that made it. An optional callback tells the
caller's server a job has ended (one POST, only to a host listed for that key, no content, a hard five-second limit). Nothing in this path writes to the library or the search index.

## Deployment boundaries

The default API listener is loopback, with no application authentication.
The MCP server is a subprocess using stdio. The optional network door (`reqbot mcp --http`) serves the same read-only tools over HTTP to other machines, only with a valid per-tool access code, and is not running unless started; see the [network MCP diagram](diagrams/13_network_mcp.md).
The web GUI requires a frontend build. See [Deployment](DEPLOYMENT.md),
[Connecting AI tools](AI_TOOLS.md), and [API](API.md) for those interfaces.
