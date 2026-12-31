# Developer architecture reference

For a component and pipeline overview, read [Architecture](docs/ARCHITECTURE.md).
The pipeline is named by job (PDF reading, chunking, requirement finding, ...); the older
letters still seen in older documents and log lines are translated by the naming map in
the [pipeline redesign plan](docs/plans/PIPELINE_REDESIGN_PLAN.md), which also says where it is going.
For setup, commands, and defaults, use the [documentation index](docs/README.md).
This page maps implementation ownership and change dependencies for contributors.

## Package and module map

| Package/module | Responsibility |
|---|---|
| `cli/reqbot.py` | argparse entry point; command handlers, CLI formatting, ingest/index/reindex orchestration. |
| `cli/console.py` | Interactive shell and session settings over command handlers. |
| `core/config.py` | stdlib configuration loader and authority registry. |
| `core/profiles.py` | Domain profile discovery and schema validation. |
| `core/doc_styles.py` | Document styles (`doc_styles/*.json`): loader and validation. A style says how one kind of document is laid out and numbered; see [Document styles](docs/DOCUMENT_STYLES.md). |
| `core/style_detection.py` | Chooses a document style automatically (`--style auto`, the default) from the first page's text and the file name, using the families in `doc_styles/detection.json`; a style you name is never overridden, and an unrecognized type gets `general`. |
| `core/reference_grammar.py` | The shared numbering rules (pure, no model): labels each item of a document with the paragraph or control reference it sits under (`Encl A, 5.k`, `AC-2(1)`, `IA-5(8)`), for the outline, control-ID, and table-of-controls families. |
| `core/text_scrub.py` | Removes invisible characters (tag characters, bidirectional overrides, zero-width, stray controls) from text read out of an untrusted PDF; never changes visible wording. |
| `core/access.py` | The admin access code: who may start jobs from the browser or the CLI. |
| `core/mcp_codes.py` | Access codes for the network MCP door. |
| `core/private_file.py` | Saves the access code and key files, keeping their owner. |
| `core/artifact_resolver.py` | Anchored artifact suffix parsing and latest-run/fresh-tier selection. |
| `core/doc_titles.py` | Reads and writes a document's title file (`<doc_key>_title.json`) beside its requirements; the library listing carries the title. |
| `core/constants.py` | Shared context UUID namespace. |
| `core/ask.py` | Query rewriting, dense/sparse/HyDE retrieval, filtering, RRF, context lookup, and optional synthesis. |
| `core/synthesis.py` | Local/remote/disabled synthesis abstraction and prompts. |
| `core/reranker.py` | The FlashRank cross-encoder wrapper from the WP-43 experiment (not used by search). Search re-ranking calls the re-ranker service (`rerank_server/`) when `rerank_url` is set; see [Deployment](docs/DEPLOYMENT.md). |
| `services/ask_service.py` | Canonical structured search envelope over core retrieval. |
| `services/docs_service.py` | Normalized-artifact inventory and source-PDF resolution. |
| `services/status_service.py` | Service health, model availability, and artifact inventory. |
| `services/trace_service.py` | Requirement lookup, same-reference matches, linked context. |
| `services/compare_service.py` | Exact citation or hybrid topic comparison. |
| `services/evidence_service.py` | Evidence retrieval/grouping, context, and optional synthesis. |
| `services/checklist_service.py` | Artifact-backed checklist envelope, stable item IDs, and review flags. |
| `services/checklist_audit.py` | Audit-sheet fields derived from the document's own text: citation, section heading, parent paragraph, applies-to, passage, hint flags. |
| `services/audit_questions.py` | Draft audit questions (Ollama) written to a sidecar file and read back by the checklist. |
| `services/heading_repair.py` | Repairs a chunk's stale heading path at read time from its own paragraph numbers (rules, no model). |
| `services/requirement_kind.py` | Rule-based kind of each checklist row (duty, prohibition, description, ...); gates which rows get a draft question. |
| `services/criticality.py` | Rough criticality hint for checklist rows, never a rating. |
| `services/tier_tag.py` | Reads the compliance tier a document assigns to a requirement ("(T-0)" to "(T-3)"). |
| `services/bundles.py` | Named lists of publications that make up one checklist workbook. |
| `services/intake_service.py` | Admin intake: uploads, the inbox folder, and the same-file rules. |
| `services/job_service.py` | Background jobs (ingest, draft questions, rebuild): one at a time, state under `<processed_dir>/.jobs/`. |
| `services/library_service.py` | Removing a document from the library (never a delete: moved to a trash folder). |
| `services/setup_service.py` | First-run setup checks shared by `reqbot setup` and the setup screen. |
| `services/config_service.py` | Shared configuration read/write path for init and settings API. |
| `api/app.py` | FastAPI assembly, CORS, route registration, and SPA static-file serving. |
| `api/deps.py` | Shared request checks (admin access) for the API routes. |
| `api/routes/` | Request models, interface validation, service calls, HTTP error mapping. Includes the admin routes for access, intake, jobs, library removal, and first-run setup. |
| `mcp_server/server.py` | FastMCP stdio tools over the services, with interface input validation. |
| `mcp_server/network.py` | The network door: the same read-only tools over HTTP for AI tools on other machines, with access codes. |
| `mcp_server/request_log.py` | One JSON line per network tool call. |
| `models/` | Reserved package; currently no populated shared schema implementation. |
| `profiles/` | Packaged domain profile JSON files; test fixtures are excluded from package data. |
| `doc_styles/` | Packaged document style JSON files (`general`, `outline-dod`, `nist-controls`, `control-tables`); test fixtures are excluded from package data. |
| `rerank_server/` | The optional re-ranker service (a cross-encoder over HTTP, loaded on demand and released when idle). Runs from the main image. |

### Pipeline modules

| Module | Pipeline step / responsibility |
|---|---|
| `pipeline/run_pipeline.py` | In-process stage sequencing, resume boundaries, stage failure/fallback behavior. |
| `pipeline/section_parser.py` | PDF reading: Docling PDF conversion and ancestry/page/parent metadata. |
| `pipeline/sealed_read.py` | Reads the PDF in a separate locked-down child (or the container wall) and returns only a validated JSON document; applies the hidden-text policy (`hold` / `report` / `drop`) and hashes the one private copy the reader reads. |
| `pipeline/hidden_text.py` | No-model audit for text a reader cannot see (render mode 3, page-colored, transparent, tiny, off-page); counts and reasons only. |
| `pipeline/wall_client.py` | The app's side of the container wall: hands a PDF to the runner through the spool folder and collects the named result files; fails closed. |
| `deploy/docker_guard.py` | The only holder of the Docker socket: a narrow gate that allows creating and managing the sealed-reader container shape and refuses everything else. |
| `deploy/wall_runner.py` | The container wall's runner: standalone; runs each read in a sealed container, through the guard. See [Architecture](docs/ARCHITECTURE.md#files-from-outside). |
| `pipeline/chunk_text.py` | Chunking: HybridChunker, breadcrumbs, section exclusions, and chunk artifacts. Under a document style with a reference grammar it also records `reference_spans` on each chunk. |
| `pipeline/reference_labels.py` | Paragraph references under a document style: labels the reader's items, records where each sits in a chunk, and (as a command) adds references to an already-ingested document without a model run. |
| `pipeline/clauses.py` | Requirement finding, part 1: cuts a chunk's raw text into clauses (sentences, list and table lines) with exact offsets, by rule. |
| `pipeline/clause_labeling.py` | Requirement finding, part 2: the frozen labeling prompt (`pipeline/prompts/clause_label_v4.txt`), four clauses per Ollama call, resume ledger, one row per clause not labeled NOT_REQUIREMENT, source reference by rule. |
| `pipeline/parse_and_normalize.py` | Normalizing and checking: refuses an old-format extraction file, checks each clause against its offsets, junk filters, deduplication, the explained layer, document/requirement identity. |
| `pipeline/sentence_expand.py` | Sentence helpers (tidy, sentence split, completeness) and the explained layer: the clause without its list marker, with its lead-in from `pipeline/lead_in.py`, or for a table row its caption and column headers from `pipeline/table_header.py`. |
| `pipeline/aggregate_and_export.py` | Totals and final file; records the document style used in the stats. |
| `pipeline/progress.py` | Machine-readable progress lines for long commands (used by the job service). |
| `pipeline/index_replace.py` | Replaces a document in the index without a gap. |
| `pipeline/bundle_export.py` | One workbook per bundle: a Contents sheet, then one checklist sheet per publication. |
| `pipeline/doc_title.py` | A document's title from its cover page: the model's answer is kept only if the page contains it; saved by `core/doc_titles.py` beside the requirements. |
| `pipeline/embed_and_index.py` | Search indexing: dense/sparse requirement vectors, Qdrant schema and payloads. |
| `pipeline/embed_context_index.py` | Search indexing: dense/sparse context vectors and linked chunk identity. |
| `pipeline/checklist_export.py` | CSV/JSON/Markdown/XLSX serialization and spreadsheet formula handling. |
| `pipeline/repair_ligatures.py` | Text repair helper. |

### Frontend

`frontend/src/App.tsx` owns browser routes. Views cover search, trace, compare,
evidence, corpus/detail, checklist generation/preview, system health, settings,
and not-found handling. `frontend/src/api/client.ts` owns HTTP wrappers;
`types.ts` defines their TypeScript response/request types.

Components own presentation: app shell/navigation, result cards, provenance
display, checklist table/review flags/export controls, status/errors/loading,
and synthesis output. Hooks and utilities contain shared browser behavior.

`frontend/dist/` is generated and gitignored. Build with
`bash build/build-frontend.sh`; do not edit output directly.
The API serves the build when present and otherwise serves API-only.
The SPA fallback handles dotted document keys for corpus/checklist/trace routes
without treating them as missing static files.

## Call paths and boundaries

- Interactive shell → CLI command handlers.
- CLI ingest/batch → pipeline orchestrator → stage modules → indexers.
- CLI ask → core query/render wrapper → shared retrieval.
- Other CLI analysis commands → structured services → CLI formatting.
- HTTP routers → config/shared services → HTTP envelopes.
- MCP tools → config/shared services → protocol tool results.
- Browser → HTTP client wrappers → API.
- Search service → `core.ask.retrieve()`; synthesis consumers → `core.synthesis`.
- Reindex/checklist → shared artifact resolver.
- Init/settings API → shared configuration service.

Keep pipeline sequencing in `run_pipeline.py` rather than adding alternate
stage-order implementations in interfaces. Stage/helper imports already exist
(e.g. normalization helpers shared with the checklist and eval scripts); do not assume the stages
form a completely isolated import graph.

Docling's parsed `AncestryResult` is passed in memory from parsing to chunking
to avoid parsing the PDF twice. Durable ancestry/chunk files are still written.
Most later stage boundaries use filesystem artifacts.

Keep retrieval logic in core and presentation in interfaces. CLI JSON rendering
is not uniformly identical to HTTP/MCP response serialization; test the actual
interface contract when changing either.

## Dependencies and configuration

[pyproject.toml](pyproject.toml) declares Python runtime/optional/dev dependencies
and the `reqbot` entry point. [frontend/package.json](frontend/package.json) and
its lockfile define the frontend stack (React, TypeScript, Tailwind, Vite).
The frontend build script enforces the project's supported Node versions.

Base runtime includes Docling, FastEmbed, Qdrant/Ollama clients, FastAPI/uvicorn,
OpenPyXL, requests, aiofiles, and RapidFuzz. Optional integration extras include
remote synthesis SDKs, MCP, MiniCheck, and FlashRank. The
[deployment guide](docs/DEPLOYMENT.md) explains preparation and offline assets.

[Configuration](docs/CONFIGURATION.md) is the canonical defaults/env reference.
URLs and model identifiers should come from configured roles in user entry
points. Direct stage scripts can have their own defaults; document that boundary.
Service URLs describe external processes; ReqBot does not manage their lifecycle.

Processed artifacts and Qdrant backing collections have separate lifecycles.
The Compose example persists Qdrant in a named volume and processed files in a
bind mount. There is no current installer-managed upgrade directory contract.

## Changes that need coordinated review

| Change | Consumers / validation to inspect |
|---|---|
| Config keys/defaults/env map | CLI/init, config service, HTTP settings model, MCP setup, Configuration guide. |
| Normalized payload/schema | Indexers, retrieval/trace/compare/evidence, checklist exports, frontend types. |
| Quote validation or parent reconstruction | Accepted record identities, rejection reasons, downstream readers, representative corpus replay. |
| Artifact names or freshness | Resolver, reindex, checklist, document listing, resume, Operations guide. |
| Chunk identity/hierarchy | Normalization, context index UUIDs, search/trace/evidence context joins. |
| Embedding/vector schema | Both indexers, query services, dimension/provenance warnings, complete reindex. |
| `retrieve()` envelope | Search service and CLI wrapper; preserve results/total/timing/synthesis/warnings consumers. |
| HTTP request/response | Routes, shared services, browser types/wrappers, API guide and API tests. |
| MCP tools/signatures | Client-discovered schemas, MCP tests, AI tools guide. |
| Checklist envelope/export columns | CLI/API/MCP/GUI and assessor tooling; preserve stable IDs and provenance. |
| Frontend routes/static serving | Browser refresh/direct navigation, dotted document keys, installed package and Docker build. |
| Model-dependent behavior | Fresh independent evaluation, affected corpus slices, failure/fallback paths, offline assets. |

Reindex swaps each collection after that build succeeds; requirements/context
are not a single transaction. Source artifacts remain authoritative.
See [Operations](docs/OPERATIONS.md) for recovery semantics.

## Local verification

After installing an editable development environment:

```bash
python3 -m pytest tests/unit/ -q
python3 -m ruff check .
```

For frontend changes, run `npm ci` and `npm run test` in `frontend/`, and build
the frontend. Real model/pipeline evaluation and disconnected deployment
qualification are separate from mocked unit tests and startup smoke tests.

[Contributing](CONTRIBUTING.md) covers licensing and contribution requirements.
Keep user documentation aligned when a public command, setting, artifact,
endpoint, or tool changes.
