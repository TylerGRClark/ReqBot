# Command-line reference

[Documentation index](README.md) · [Deployment](DEPLOYMENT.md) · [Configuration](CONFIGURATION.md)

After installing the package, use `reqbot`. From an active source checkout,
`python3 cli/reqbot.py` accepts the same subcommands. An installed package
uses its installed Python files; reinstall after source edits, or use an editable
install for development.

```bash
reqbot --help
reqbot --version
reqbot ask --help
```

Pass options after their subcommand. Every subcommand accepts `--help`.
Unless listed otherwise, service URL flags default to the effective
[configuration](CONFIGURATION.md).

## Commands at a glance

| Command | Purpose |
|---|---|
| `init` | Configure service connections, models, and synthesis. |
| `status` | Display service reachability, available/configured models, and artifacts. |
| `ingest` | Process a PDF and index its requirements/context. |
| `batch` | Ingest PDFs in a directory. |
| `docs` | List processed documents and normalized requirement counts. |
| `titles` | Find each document's title from its cover page (also done automatically after an ingest). |
| `ask` | Retrieve requirements and optionally generate an answer. |
| `trace` | Look up a requirement's provenance and related citations. |
| `compare` | Compare a control or topic across documents. |
| `evidence` | Export a grouped evidence pack. |
| `checklist` | Export a checklist from processed requirement artifacts. |
| `questions` | Write draft audit questions for a document's checklist rows (local model; shown by `checklist`). |
| `bundle` | One workbook with a tab per publication, from a named bundle (a starter list you can edit) or a list of documents. |
| `reindex` | Rebuild indexes from processed artifacts without extraction. |
| `index` | Index one requirement JSONL file directly. |
| `index-context` | Index one source-chunk JSONL file directly. |
| `service-key` | Create, list or revoke the service keys of the public checklist interface, one per calling server. |
| `checklist-run` | Internal, for the public checklist service: one PDF in, one Excel checklist out, nothing else kept (see below). |
| `jobs` | Long-running jobs: list, show, cancel, retry, add an ingest, or run the queue (`worker`). |
| `token` | Create, show or replace the admin access code that lets a request start or manage jobs. |
| `remove` | Remove a document from the library: its run folders go to a trash folder and its rows leave search. Needs `--yes`. |
| `serve` | Start the HTTP API and built web GUI, and run queued jobs in the background. |
| `mcp` | Start the MCP server: stdio for a local AI client, or `--http` to serve other machines. |
| `mcp-code` | Create, list or revoke the access codes of the network MCP door. |
| `setup` | Deprecated alias for `init`. |

## init and setup

```bash
reqbot init
```

The wizard configures Qdrant/Ollama URLs, models, and local/remote/disabled
synthesis, then writes `~/.config/reqbot/config.json`. Services must already
be running; the wizard does not install them or pull models.

`reqbot setup` runs the same flow. Its legacy `--advanced` option is accepted
but has no effect.

```bash
reqbot init --check
```

Tests the saved configuration and changes nothing: both services answer, every
model ReqBot will ask for is installed (with the `ollama pull` command for a
missing one), and the documents folder is writable. Exit code 0 when ready, 1
when not. A model that is only needed for an optional feature (draft questions,
written answers, understanding questions in Ask) is reported but does not make
the result "not ready". It is the same check the web setup wizard runs.

## status and docs

```bash
reqbot status
reqbot docs
```

Both accept `--ollama-url URL` and `--qdrant-url URL`. `status` uses the URLs
for connectivity checks; `docs` reads local artifacts instead.

`status` returns exit code 0 even when it reports a service as unreachable.
Inspect the printed reachability or the API status fields for monitoring.
`docs` counts the latest normalized JSONL per document under `processed_dir`;
it does not verify that those files were indexed into Qdrant.

## titles

```bash
reqbot titles                       # documents that have no title yet
reqbot titles --force               # look again at the ones a model titled (never a hand-set title)
reqbot titles --doc afi17-203 --model qwen2.5:14b
```

Reads the text of each document's first page (already stored with its chunks), asks the model for the title, and keeps the answer only if its words appear on that page in that order.
The saved title is the page's own wording (all-capitals titles are tidied, acronyms kept; a label such as `ACCESSIBILITY:` running into the title is dropped; a leading publication number is ignored; a typo on the cover is kept, because it is the cover's). Two layouts are read straight from the page without trusting the model: a guidance memorandum's `SUBJECT:` line (the title is what follows the instruction number, shown with `(Guidance Memorandum)` after it) and an Air Force cover's capitalised line before `ACCESSIBILITY:`. If the first page is blank or says "Intentionally Blank", the next pages with text are read too. If the page does not
support a clear title, none is saved and the library shows the file name instead, which is better than a wrong one. The title goes in a small file beside the requirements
(`<doc_key>_title.json`), not into any requirement record; to set one by hand, write `{"title": "...", "source": "manual"}` there and it is never replaced. An ingest does this
automatically and quietly (a failure never fails the ingest). The default model is the configured default model; a larger one such as `qwen2.5:14b` is slightly more reliable on odd covers.

## ingest

```bash
reqbot ingest /path/to/policy.pdf
reqbot ingest /path/to/policy.pdf --no-index --output-dir /path/to/run
```

Default output is `<processed_dir>/<pdf_stem>_<YYYYMMDD>_<HHMMSS>/`.
Requirements and source context are indexed automatically after the pipeline.

| Option | Behavior/default |
|---|---|
| `--output-dir DIR` | Explicit artifact directory; otherwise create a timestamped run. |
| `--extraction-model MODEL` | Requirement-finding (Step C) model: it labels each clause of the document (duty, prohibition, permission, not a requirement, unsure); defaults to configured extraction role. The labels were measured with `ornith:35b`. |
| `--model MODEL` | Model for requirement finding; when supplied, wins over `--extraction-model`. |
| `--profile NAME` | Domain profile; default `cybersecurity`. |
| `--style NAME` | Document style, how this kind of document is laid out and numbered. Default `auto`: chosen from the first page and the file name, `general` (no document-type rules) when the type is not recognized. A style you name always wins. Styles: `general`, `outline-dod`, `nist-controls`, `control-tables`. See [Document styles](DOCUMENT_STYLES.md). |
| `--max-chunks N` | Label only the first N chunks in requirement finding (Step C), for inspection/testing; produces a partial corpus. |
| `--no-index` | Write artifacts without indexing. |
| `--replace` | Replace this document in the search index: once the new run is fully indexed and every point is verified present, remove the document's earlier points (matched by its PDF name) that the new run no longer has. Never before, so the document is never missing from search; a failure leaves the old points and a retry converges. Needs the whole document: not with `--max-chunks` or `--no-index`. Without it ingest only adds and overwrites, as before. |
| `--progress-json` | Also print one JSON progress line per step on stdout, for the job runner (`{"step":"finding","done":120,"total":427}`); the log stays on stderr. Without it the output is unchanged. |
| `--enrichment-model`, `--skip-enrichment`, `--skip-description-gate` | Accepted, with no effect: enrichment and the description check no longer exist. |
| `--ollama-url URL` | Override the Ollama connection. |
| `--qdrant-url URL` | Override the Qdrant connection. |

The old `--index` flag is still accepted but does nothing: indexing is already
the default. For resume, use the [direct pipeline procedure](OPERATIONS.md#resume-an-interrupted-run);
there is no CLI `ingest --skip-to` flag.

## batch

```bash
reqbot batch /path/to/pdfs
reqbot batch /path/to/pdfs --extraction-model gemma4:26b
```

Processes immediate `*.pdf` and `*.PDF` files in the directory, not recursive
subdirectories. Accepts `--extraction-model`, `--model`, `--ollama-url`, and
`--qdrant-url` (and the three no-effect flags listed under `ingest`), with the same role/URL behavior as `ingest`.

Unlike `ingest`, it has no `--profile`, `--output-dir`, `--max-chunks`, or
`--no-index` option. It uses the default profile and indexes each completed PDF.

## ask

```bash
reqbot ask "What are the access control requirements?"
reqbot ask "encryption at rest" --context --json
reqbot ask "incident response" --document-id policy --synthesize
```

Retrieval is the default; generated answers require `--synthesize` and an
enabled synthesis backend.

| Option | Behavior/default |
|---|---|
| `--top-k N` | Maximum results; configured `top_k`, built-in 20. |
| `--min-score F` | RRF cutoff; configured `min_score`, built-in 0.02; 0 disables the cutoff. |
| `--synthesize` | Generate an answer from retrieved requirements. |
| `--model MODEL` | Override the synthesis model, using the configured backend. |
| `--domain-tag TAG` | Repeatable tag filter. |
| `--requirement-type TYPE` | Repeatable type filter. |
| `--document-id DOC` | Repeatable **doc_key or source_pdf** filter, resolved against Qdrant. |
| `--json` | Emit structured retrieval output. |
| `--context` | Include linked source-chunk text in results and synthesis context. |
| `--no-rewrite` | Disable LLM keyword rewriting. |
| `--no-hyde` | Disable the hypothetical-requirement retrieval leg. |
| `--rewrite-model MODEL` | Override the configured rewrite/HyDE model. |
| `--context-collection NAME` | Source-context collection; default `grc_context`. |
| `--ollama-url URL`, `--qdrant-url URL` | Override service connections. |

Despite the flag name, search's `--document-id` expects a filename stem or
source PDF filename, not the PDF-content hash. Unknown values fail explicitly.
`--no-rewrite` and `--no-hyde` are independent; use both to avoid those query
model calls. Dense embedding and sparse retrieval still run.

## trace

```bash
# Use an ID returned by ask.
reqbot trace REQ-returned-id --context
reqbot trace REQ-returned-id --json
```

Accepts `--json`, `--context`, and `--qdrant-url URL`.
Returns provenance, other requirements sharing the reference, and optionally
linked source text. The requirement must exist in Qdrant.

## compare

```bash
reqbot compare "AC-2"
reqbot compare "encryption at rest" --markdown
reqbot compare "incident response" --document-id CONTENT-HASH-1 --document-id CONTENT-HASH-2 --json
```

The positional argument is **one control ID or free-text query**. The CLI does
not take two document names plus a topic; the API/MCP expose that interface.

Accepts `--top-k N` (configured default, for semantic retrieval), `--json`,
`--markdown`, repeatable `--document-id ID`, `--ollama-url URL`, and
`--qdrant-url URL`. Here, unlike `ask`, the document filter uses the
**content-derived document_id** from search/trace payloads.

Recognized control IDs use an exact citation match; free text uses hybrid
retrieval. Results select representatives per document/reference, rather than
listing every obligation. Shared citations do not establish equivalent scope.

## evidence

```bash
reqbot evidence "incident response" --output evidence.md
reqbot evidence "access control" --document-id policy --format json --output evidence.json
```

| Option | Behavior/default |
|---|---|
| `--format FORMAT` | `markdown` (default) or `json`. |
| `--output FILE` | Write to file instead of stdout. |
| `--context` | Include surrounding source text. |
| `--top-k N` | Retrieval limit; fixed default 20. |
| `--document-id DOC` | Repeatable doc_key/source_pdf filter. |
| `--domain-tag TAG`, `--requirement-type TYPE` | Repeatable classification filters. |
| `--ollama-url URL`, `--qdrant-url URL` | Override service connections. |

The CLI requests evidence synthesis using the configured backend; it has no
per-command `--synthesize` or disable-synthesis flag. Set
`synthesis_backend=none` for retrieval-only evidence. API/MCP evidence instead
default to `synthesize=false`. Evidence packs collect requirements and source
references; they do not assert that your organization has implemented a control.

## questions

```bash
reqbot questions --doc policy
reqbot checklist --doc policy --format xlsx --output checklist.xlsx   # the Audit Question column is now filled
```

Writes one draft yes/no audit question per checklist row to `<doc>_audit_questions.jsonl` beside the document's requirements, using the local Ollama model (default `qwen2.5:14b`; `--model`, `--ollama-url`). Rows that look like fragments, definitions or descriptions get no question, and neither do rows whose kind states no duty to check (set `REQBOT_QUESTION_GATE=off` to ask about those too). A question that mentions a number, acronym or name not found in the row's own text is kept and marked in the row's notes. Questions are drafts for the auditor to check; rerunning reuses unchanged rows and retries failed ones. Building a checklist never calls a model.

The same command then adds a rough criticality rating, a second model call per row (skip it with `--no-criticality`), written to `<doc>_criticality.jsonl`. The model reads how serious a miss would be as a 1 to 5 score (its own probability-weighted reading, averaged over three wordings); the checklist shows only a word, by the row's rank among the document's scored rows: Critical (top 5%), High (next 20%), Medium (next 35%), Low (the rest). Critical and High together are the top quarter that the tests support as a "look first" filter. The word is in a separate "Criticality (rough)" column in the spreadsheet (`criticality` in CSV and JSON), next to but apart from the compliance tier. It is a rough filter for where to look first, not a severity rating: it ranks rows within one document, so a document's Critical rows are not comparable to another's, and a small model is coarser than a large one. Rows the questions job withholds a question from get no rating. With Ollama the score comes from the model's token probabilities; an OpenAI-style server that gives none is asked for a 0 to 100 number instead (see [CONFIGURATION.md](CONFIGURATION.md#model-connections)). Checklists made before any ratings exist are unchanged. Plan and evidence: [CRITICALITY_FLAG_PLAN.md](plans/CRITICALITY_FLAG_PLAN.md).

## checklist

```bash
reqbot checklist --doc policy --format csv --output checklist.csv
reqbot checklist --doc policy --format xlsx --output checklist.xlsx
```

Requires `--doc DOC_KEY` (PDF stem shown by `docs`). Accepts `--profile NAME`
(default `cybersecurity`), `--format csv|json|md|xlsx` (default `csv`), and
`--output FILE`. XLSX requires an output file.

Checklists read processed artifacts rather than searching Qdrant. They include
quote/citation/page provenance, the document's own surrounding passage, an
"applies to" heading where the structure names one, and specific hints (in plain
words, in the Heads-up column). The sheet is one list in document order with a Status dropdown
(not-started, in-progress, compliant, non-compliant, not-applicable) and a Notes
column. The Excel sheet opens with the document's name and a line of facts (when it was made, how many items, how many have a heads-up), then the column groups, each in its own color, in reading order: Locate (Ref, the citation, comes first, then Tier), Ask (Requirement and Audit Question, plus a rough Criticality column when the checklist carries one), Record (Status, Notes), Context (Passage, Pages) and Review (Heads-up: plain words on what to double-check, such as "Doesn't say who must do this" or "From a table; check the full row"; the cell is amber when it has a note and empty on a row that looks clean). Section, Applies to, Parent para., Reasons and the trace columns (item and requirement IDs, confidence, tags) are left off the sheet and stay in the CSV, JSON and Markdown exports. A row is only as tall as its requirement, question and hints need: a long passage is cut off at that height and read in full by clicking its cell (the whole text is in the cell, and Excel's formula bar shows it). Rows alternate in color by a conditional-format rule, so the stripes stay even after sorting or filtering. The Status cell is colored by what is chosen, and the sheet prints landscape with its headers repeated and the document's name and the page number in the footer.
Assessor fields begin empty; generation does
not complete an assessment.

## bundle

```bash
reqbot bundle --list
reqbot bundle --name <bundle> --output bundle.xlsx
reqbot bundle --docs afi17-203 afi10-2402 --output two.xlsx
```

Builds one XLSX workbook: a Contents sheet first, then one checklist sheet per publication that is loaded. A bundle is only a list of document keys. `--list` shows the known bundles (starters plus your own in `~/.config/reqbot/bundles.json`, or the file named by `REQBOT_BUNDLES`; yours win by name). `--name` picks one; `--add` and `--remove` change it for this run; `--save NAME` stores the result in your own bundles file; `--docs` skips named bundles and takes document keys directly. `--output FILE` (.xlsx) is where the workbook goes. `--profile` works as for `checklist`. Nothing here decides which publications apply to a unit; the starters are a place to begin.

## reindex

```bash
reqbot reindex
reqbot reindex --requirements-only
```

Reads selected requirement artifacts and matching chunks beneath configured
`processed_dir`. No extraction is rerun. Uses the current
embedding model. Accepts `--requirements-only`, `--ollama-url URL`, and
`--qdrant-url URL`.

The artifact-selection and per-collection alias-swap behavior is documented in
[Operations](OPERATIONS.md#rebuild-the-search-indexes). Reindex after an embedding
model change, and preserve artifact modification times when restoring backups.

## index and index-context

```bash
reqbot index /path/to/policy_requirements_gated.jsonl
reqbot index-context /path/to/policy_chunks.jsonl --document-id CONTENT-HASH --source-pdf policy.pdf
```

Both accept `--recreate`, `--batch-size N` (effective default 32),
`--ollama-url URL`, and `--qdrant-url URL`.
`index-context` also accepts `--document-id ID` and `--source-pdf NAME`.
For manually indexed context, use the document_id from the requirements so
trace/context can join them. If omitted, context indexing derives a filename ID.

These are low-level collection operations. **`--recreate` replaces the target
collection**, affecting other indexed documents; it is not a single-document
refresh. Prefer `reindex` for a complete library rebuild.

## remove

```bash
reqbot remove --doc afi17-203          # says what would happen; changes nothing
reqbot remove --doc afi17-203 --yes    # does it
```

Removing is never a delete. The document's run folders (`<doc>_<date>_<time>` under the
processed folder) are moved to `<processed_dir>/.trash/<removal time>/`, and its rows are
taken out of both search collections (the requirements and the source-text chunks);
nothing else changes, and the original PDF is not touched. It is refused while an
ingest or draft-questions job for that document is queued or running. The search
index is cleaned first and the folders moved second, so a failure in between leaves
the document listed and running the command again finishes the job. To put a
document back, move its folders out of the trash and run `reqbot reindex`.

## checklist-run

```bash
reqbot checklist-run /path/to/job/upload.pdf --job-dir /path/to/job
```

Runs the whole pipeline on one PDF **without indexing it**, builds the checklist from the result, writes `result.xlsx` into `--job-dir`, and deletes the PDF (when it is inside the job folder) and every working file. If the PDF cannot be turned into a checklist, `reason.txt` is written instead: a plain sentence that never contains document text. The command switches the sealed reader on for itself (the hidden-text check lives there, and an untrusted PDF is never read in this process); it refuses to run if the reader is switched off with `REQBOT_SEALED_READ=0`. A PDF with hidden text is refused (nobody is present to approve it). It prints only fixed words to its error output, and turns off all other logging for the run, because the pipeline logs headings from the document. Exit codes: 0 done, 1 refused or failed (see `reason.txt`), 2 the job folder is missing. The service that calls this makes the job folder (owner-only, unguessable name) and removes it after the result is downloaded or `REQBOT_CHECKLIST_RESULT_SECONDS` has passed ([Configuration](CONFIGURATION.md)). Plan: [Public checklist plan](plans/PUBLIC_CHECKLIST_PLAN.md).

## service-key

```bash
reqbot service-key add checklists-gateway --callback-host results.example.mil
reqbot service-key list
reqbot service-key revoke checklists-gateway
```

A service key identifies the **calling server** of the public checklist interface (a customer's web site, or our own gateway), never an end user; the caller's own sign-in decides who a person is. `add` prints the key once (only a hash is saved, in `~/.config/reqbot/service_keys.json`, mode 600); the server sends it as `Authorization: Bearer <key>` and must keep it off browsers. `--callback-host` (repeatable, plain host names only) lists the hosts ReqBot may call back when a job finishes; a key with none gets no callbacks. `revoke` takes effect on the next request with no restart. Keys can also be supplied as `REQBOT_SERVICE_KEYS="name=key,name2=key2"` (each key at least 24 characters) for a container with no persistent config folder. Plan: [Public checklist plan](plans/PUBLIC_CHECKLIST_PLAN.md).

## jobs and token

A job is a long-running command that runs in the background, one at a time, with
its state and log saved under `<processed_dir>/.jobs/`. Only commands ReqBot
builds itself can be queued (the full ingest of one PDF, draft audit questions for one
document, and a rebuild of the search library); nothing is run
through a shell and no caller supplies a command line.

```bash
reqbot jobs add ingest /path/to/policy.pdf        # queue it (add --no-index, --max-chunks N)
reqbot jobs add ingest policy.pdf --questions      # and queue its draft audit questions when it has succeeded
reqbot jobs add questions --doc afi17-203          # draft audit questions for one document
reqbot jobs add reindex                            # rebuild the search library (--requirements-only)
reqbot jobs list                                  # newest first, 20 by default (--limit N); --json for scripts
reqbot jobs show JOB-20261012-012154-24c122       # state, progress, end of the log
reqbot jobs cancel JOB-...                        # a queued job at once; a running one is stopped
reqbot jobs retry JOB-...                         # same command, same run folder
reqbot jobs worker                                # run the queue in the foreground
```

The queue is run by `reqbot serve` (a thread of the server) or by `reqbot jobs
worker`; either one, one job at a time, whichever started it. A job that was
running when its runner died is stopped (a child process can outlive its server)
and marked `interrupted`; `retry` runs it again in the same run folder, where
requirement finding reuses the clause labels it already has. Before it starts, the
runner checks that the model machine, the model and Qdrant answer, and fails the
job at once naming the one that does not.

`reqbot token` creates the admin access code (saved in
`~/.config/reqbot/access.json`, readable by you only; `REQBOT_ADMIN_TOKEN`
overrides it, for a container). `--rotate` replaces it. The job and upload routes
of the HTTP API need it, see [API](API.md#jobs).

`reqbot token --open` is for a network you trust: it stops asking for a code, so
anyone who can reach the server can add documents and start jobs (the server
prints a warning at start when it listens beyond this machine). `reqbot token
--require` undoes it. The same can be set in a container with
`REQBOT_ADMIN_OPEN=1`. There is no web route that can turn it on.

## serve and mcp

```bash
reqbot serve
reqbot serve --host 127.0.0.1 --port 8000
```

`serve` accepts `--host` (default `127.0.0.1`) and a positive `--port`
(default 8000). The built GUI is at `/`, Swagger at `/api-docs`, and endpoints
under `/api/`. A frontend build is optional for API use. The server also runs
the job queue in a background thread (see [jobs](#jobs-and-token)); `--no-runner`
turns that off when a separate `reqbot jobs worker` does the work.

`reqbot mcp` starts the stdio server and is normally launched by an AI client.
With `--http` it serves the same read-only tools over HTTP to other machines:
`--host` (default `127.0.0.1`), `--port` (default 8765) and `--allow-host NAME`
(repeatable; the host names callers use, other `Host` headers are refused). It
refuses to start until an access code exists: `reqbot mcp-code add NAME` creates
one and shows it once, `reqbot mcp-code list` shows names and dates, and
`reqbot mcp-code revoke NAME` cuts one tool off at its next request. Both need the
`mcp` extra. See [Connecting AI tools](AI_TOOLS.md#serve-the-library-to-other-machines).

## Interactive shell

Run `reqbot` with no command, then use `help` or `help ask` for shell-specific
syntax. `show` displays session settings; `set` changes them and `unset`
clears filters. `exit` or `quit` closes the shell.

The shell also provides corpus helpers such as `tags`, `analyze`, and
`authority`; these are not standalone CLI subcommands. Session settings are
not equivalent to writing the persistent configuration file.

## Output and errors

Commands normally report operational failures with exit code 1 and messages
on stderr. Argument errors are reported by argparse (exit code 2).
As noted above, `status` does not fail its exit code for unreachable services.

JSON formats differ between CLI commands and HTTP endpoints. Use the
[API reference](API.md) for the HTTP envelopes; do not assume a CLI JSON export
can substitute unchanged for an HTTP response.
