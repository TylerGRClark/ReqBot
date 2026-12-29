# Operations runbook

[Documentation index](README.md) · [Deployment](DEPLOYMENT.md) · [CLI](CLI.md)

This guide covers an installed deployment. Use `reqbot` from the active
environment; `python3 cli/reqbot.py` is equivalent from a source checkout.
See [Deployment](DEPLOYMENT.md) for installation and model preparation.

## Check health and corpus state

```bash
reqbot status
reqbot docs
reqbot ask "Find requirements in my library"
```

Check that Ollama and Qdrant are reachable and the configured model names are
installed. A successful `status` exit code alone is not a health signal:
the command returns 0 even when its output says a service is unreachable.

`docs` reads the latest normalized artifacts under configured `processed_dir`.
Search and trace exercise the live Qdrant index. Counts can differ after a
failed index, an artifact-only ingest, or a partial reindex.

For containers, prefix commands with `sudo podman compose exec reqbot`.
`localhost` inside a container refers to that container. Inspect effective
settings through `GET /api/config` when URLs or paths are unexpected.

## Ingest a document

```bash
reqbot ingest /path/to/policy.pdf
reqbot docs
reqbot ask "A requirement topic from this PDF"
```

Keep the original PDF and the complete output run directory. Default artifact
directories are `<processed_dir>/<pdf_stem>_<YYYYMMDD>_<HHMMSS>/`.
Use `--no-index` to inspect artifacts before indexing, or `--output-dir` for
an explicitly managed run directory.

Read logs for rejected quotes and failed batches. See [Architecture](ARCHITECTURE.md) for artifacts
and validation boundaries.

On an Ollama host with GPU support, `ollama ps` or its API helps inspect model
placement. This is independent of Docling's parsing work on the ReqBot host.

## Run an ingest as a background job

For a long document, queue the ingest instead of holding a terminal:

```bash
reqbot jobs add ingest /path/to/policy.pdf
reqbot serve                  # the server runs the queue, one job at a time
# or, without a server:
reqbot jobs worker            # the queue in the foreground (Ctrl+C to stop)
reqbot jobs list              # state and progress; reqbot jobs show <id> for the log
```

The job writes the same run folder a direct `reqbot ingest` writes, so everything
else (`docs`, `checklist`, `questions`, `reindex`) treats it the same way. Its state
and log are under `<processed_dir>/.jobs/` (inside the folder the Compose example
already mounts).

- **One at a time.** Whichever runner started it, only one job runs; the rest wait
  in the order they were queued.
- **A job whose runner died.** The next runner to start stops any process the dead
  one left behind, waits for it to be gone, and marks the job `interrupted`; only
  then does the queue move. `reqbot jobs retry <id>` runs it again in the same run
  folder, so finished chunks are not paid for twice (reading and chunking the PDF
  are repeated).
- **Wrong address, missing model.** Before the work starts, the runner asks the
  model machine and Qdrant to answer and checks the models exist. The job fails
  at once, naming which one did not, instead of failing at the last step.
- **Cancel.** `reqbot jobs cancel <id>` stops the whole process group; the run
  folder is kept.

### From the web page

The Library page has the same thing for an admin: choose **Add documents** and a side panel opens (it stays open next to the list, and
`/library?add=1` opens it directly). Drop PDFs (or a whole folder) on it, or "Choose files", "Choose a folder", or "Import from inbox". It asks for the
admin access code once (`reqbot token` prints it) and remembers it in that browser;
with `reqbot token --open` it asks for nothing. A file whose name is already in the
library with different content is not decided silently: the screen asks whether to
replace it or keep both. Replace removes the old copy's stale rows from search only after the new copy is completely in and every row is verified present, so the document is never missing from search; if the new run had a chunk that failed or was cut off, the old rows are kept and the log says to run it again. While a job runs a strip across the top of the Library page shows its step (and how many
wait), with **History** to open the panel's activity list. Each file you drop shows its own job's progress in the panel and clears itself a few seconds after it is done (a skipped file a little later; one that failed stays, with the reason, until you choose **Clear finished**). The activity list shows: the latest few jobs, **Show older** for more, Cancel and Retry, and the end of each log. A PDF that hides text from a reader shows as **Held for review** with an **Approve and continue** button (see [Files from outside](#files-from-outside-what-you-own)); nothing is added to the library until you approve. The server runs the queue
(`reqbot serve`). A tick box above the drop zone, "Also write draft audit questions", queues each document's draft-questions job as soon as its ingest has succeeded (the command line equivalent is `reqbot jobs add ingest FILE --questions`); it is off by default because the question writer is a second, larger model and the run takes longer, and the same job can always be started later from the document's checklist page.

### Draft questions and a library rebuild as jobs

The two other long commands run the same way and show up in the same job list. From the web page an admin starts them with **Write draft audit questions** on a document's checklist screen (the table reloads when it finishes) and **Rebuild the library** on System (asks for a confirmation first); both show their progress and why they failed, and can be cancelled.

**First run and health checks.** A new server shows a prompt at the top of every page, "ReqBot has not been set up on this server yet", that leads to `/setup`: a five-step guided page (the two services and whether they answer, the models and the `ollama pull` command for a missing one, who writes answers, the documents folder and admin protection, a review of what will change). It must be opened on the server machine itself, like Settings, and it saves through the same writer as `reqbot init`. The admin access code or trusted-network mode is only ever switched on the server with `reqbot token`; the page shows which is on and the command. `reqbot init --check` runs the same checks from a terminal and exits 1 when something required is missing.

To take a document out of the library, open it from the Library page and choose **Remove this document…**, then type its name to confirm (the command line is `reqbot remove --doc NAME`, which only says what would happen until `--yes` is added). Its saved runs move to a dated folder under `.trash` inside the processed folder, and its rows leave both search collections; nothing is deleted. To put a document back, move its folders out of `.trash` and run **Rebuild the library**. It is refused while an ingest or draft-questions job for that document is queued or running. A folder whose name starts with a dot (the trash, `.uploads`, `.jobs`, `.inbox`) is not part of the library: it is never listed, searched, or read by a rebuild, so a removed document stays out until you put it back. Nothing prunes `.trash`; empty it by hand when you are sure.

```bash
reqbot jobs add questions --doc afi17-203   # draft audit questions; unchanged rows are reused
reqbot jobs add reindex                     # rebuild the search library, no re-extraction
```

A rebuild builds each collection beside the live one and swaps it in only when
complete, so searches keep working throughout. The requirements collection is
swapped first and the context collection second; if the second fails, the job
fails and its log says the new requirements are already live beside the old
context. Run the rebuild again to bring the context up to date.

## Add paragraph references to an ingested document

A document ingested without a [document style](DOCUMENT_STYLES.md) can be given exact paragraph or control references later, with no model run:

```bash
python3 pipeline/reference_labels.py --pdf raw_pdfs/"DODI 8410.03.pdf" \
    --run-dir ~/documents/processed/"DODI 8410.03_<timestamp>" --style outline-dod
```

It re-reads the PDF (Docling needed), adds the references to the stored chunks and records, and replaces the files only when every record is otherwise identical (same IDs, order, and fields); the old files stay beside them as `*.before-references`. It refuses a run that has an enriched or gated requirements file, or one made before a later normalizing improvement (then run normalizing again first). Afterwards rebuild the checklist and refresh the index's citation field (payload only, no re-embedding). To undo, restore the `*.before-references` files.

## Resume an interrupted run

Resume in the **same run directory** to keep the requirement-finding step's (Step C) clause labels (its resume ledger, `<doc>_raw_responses.jsonl`).
From a source checkout, use the original PDF:

```bash
python3 pipeline/run_pipeline.py /path/to/policy.pdf \
  --output-dir /path/to/existing_run \
  --skip-to C \
  --ollama-url http://localhost:11434 \
  --extraction-model gemma4:26b
```

Replace the URL and model names with those from the original run. The direct
script has its own defaults; it does not inherit the CLI config for service
URLs, model roles, or `processed_dir`. Its default output path is relative to
the repository. Always specify the existing output directory for resume.

The direct script's `--skip-to` takes a letter or the step name: `pdf-reading` (A), `chunking` (B), `requirement-finding` (C), `normalizing` (D), `totals` (E).

| Resume option | Required existing artifacts / behavior |
|---|---|
| `--skip-to A` (PDF reading) | Run all stages. |
| `--skip-to B` (chunking) | The parser runs to obtain the in-memory Docling document, then chunks again. |
| `--skip-to C` (requirement finding) | Existing chunks; label the clauses, reusing labels already in the ledger. This is also how a run folder from before clause labeling (October 2026) is brought up to date: the chunk file is reused, the PDF is not read again. |
| `--skip-to D` (normalizing and checking) | Existing chunks and extracted requirements from clause labeling; normalize, check, and export. An extraction file from the old list-writing step is refused: run from `--skip-to C` instead. |
| `--skip-to E` (totals and final file) | Existing normalized requirements; aggregate without rerunning normalizing. |

The original PDF is still required because the script checks its existence and
normalization uses its content identity. A label is reused only when the clauses,
the model and the frozen prompt are unchanged, so another model means a full
re-labeling. The direct script has no profile flag and uses `cybersecurity`.

On resume, requirement finding redoes any batch of clauses whose request failed
and skips batches it finished. A batch whose answer could not be read after two
tries is finished: its clauses are kept as UNSURE (flagged `labeled_unsure` on the
checklist). If any batch fails, the run stops with an error after writing the
finished rows and the ledger, and the log lists the chunks that have no rows: run
again in the same folder to retry only those batches. The same happens if the
model server cannot be reached or not one batch could be labeled, so a partly
labeled document is never normalized or indexed as if it were complete.

Other direct-script options are `--model` (alias for `--extraction-model`),
`--max-chunks`, `--timeout` (per-request seconds, default 120), and `--qdrant-url`.
The direct script does **not** index unless `--index` is supplied.
Its `--index` path uses indexing-module defaults, so for a deployment with a
custom embedding model, finish the resume and use configured `reqbot reindex`
over its processed directory instead.

Use `--skip-to D` to rerun normalizing and checking; `--skip-to E` selects normalized
input and is not a shortcut for exporting an existing gated artifact.
Preserve originals before a rerun if you need to compare outcomes.

## Rebuild the search indexes

```bash
reqbot reindex
```

This re-embeds existing artifacts with the configured embedding model, rebuilding
requirements and source context. It does not rerun extraction.

Artifact selection is based on **modification times**, not directory timestamps:

1. Group files by PDF stem and run directory.
2. Choose the run whose requirement artifacts have the most recent modification.
3. Within it, prefer gated, then enriched, then normalized, but skip a higher tier
   if it is older than a lower tier.

This prevents an old gated artifact from masking a more recent normalization
rerun. The [shared resolver](../core/artifact_resolver.py) defines this rule.

Each collection is built in a temporary collection. Before its live alias is
switched, reindex checks that the replacement holds every point it should (one per
distinct requirement ID, or per document chunk). If any are missing, for example
because an embedding failed and was skipped, the replacement is deleted, the missing
items are logged, and the live index stays as it was. After a successful check the
alias is switched and the old backing collection is removed. Requirements and
context are rebuilt **sequentially**, not as one transaction. If requirements
succeed and context fails, the new requirements remain live while old context
remains live. Inspect logs and retry after fixing the context failure.

A document with no chunks file is skipped with a warning that names it; its context
will be absent from the new context index. Real context indexing
errors abort that context replacement; if no context documents can be indexed,
the command reports failure. Initial migration of a plain collection to an alias
can create a brief availability gap.

For an artifact-only requirements change with unchanged embeddings/context:

```bash
reqbot reindex --requirements-only
```

Do not use that shortcut after changing the embedding model: both indexes need
the new vectors. Reindex excludes files outside configured `processed_dir`;
an ingest using a separate `--output-dir` may need its artifacts moved into the
managed library before a full rebuild.

### Single-file indexing

```bash
reqbot index /path/to/policy_requirements_gated.jsonl
reqbot index-context /path/to/policy_chunks.jsonl \
  --document-id CONTENT-HASH-FROM-REQUIREMENTS \
  --source-pdf policy.pdf
```

These commands directly upsert records. They do not promise removal of obsolete
points left by earlier versions of a document. Prefer a full rebuild when you
need the index to match the artifact library exactly.
`--recreate` replaces an entire target collection; it is not a single-document
cleanup option.

## Back up and restore

Back up original PDFs, all processed run directories, and the ReqBot config and
authority registry. Qdrant can be rebuilt, but its snapshots can reduce recovery
time when managed by your Qdrant deployment.

For default source-install paths, after a completed run:

```bash
tar -czf reqbot-artifacts.tar.gz -C "$HOME" documents/processed .config/reqbot
tar -tzf reqbot-artifacts.tar.gz
```

Change the paths for custom deployments and back up PDFs separately. Quiesce
artifact writers before taking a backup; copying files during ingestion can
produce an inconsistent run. Archive tools should retain file modification
times because the resolver relies on them.

Restore into a staging directory first:

```bash
mkdir -p ~/reqbot-restore
tar -xzf reqbot-artifacts.tar.gz -C ~/reqbot-restore
```

Inspect the restored files, put them at the intended configured paths while
preserving timestamps, verify model/service configuration, then run
`reqbot reindex`, search, and trace. Restore Ollama models/caches separately if
the replacement host cannot download them.

For Compose, artifacts are in the host bind mount; Qdrant storage is a named
volume. `sudo podman compose down -v` deletes named volumes, so it is not a routine
restart command for a library you intend to retain.

## Update an installation

For a source package, install the intended revision with `pip install .` from
that checkout, in the same virtual environment as the existing install.
Rebuild the GUI before a non-editable package install so its package data includes
the new frontend. For an editable development install, rebuilding updates the
checkout's served files.

For containers, preserve mounts and file-only configuration, rebuild/recreate the
ReqBot service, and verify status/search/trace afterward. Container replacement
can lose unmounted model caches or config.

A code upgrade does not automatically regenerate old extraction artifacts.
Reindex updates vectors/payloads from existing files; re-ingest only when you
intend to refresh extraction or validation outputs.

### Moving from Qdrant 1.17 to 1.21

Qdrant only reads storage written by the version just before it, so 1.21 is not started on a 1.17 index. The index is built from your documents folder, so make a new one instead (about 16 minutes for 100,000 requirements
on a machine with a GPU). Search is unavailable until the rebuild finishes; the documents and checklists are untouched.

```
sudo podman compose stop qdrant && sudo podman compose rm -f qdrant
sudo podman volume rm <project>_qdrant-storage        # the old index only; `sudo podman volume ls` shows the name
sudo podman compose up -d --build
sudo podman compose exec reqbot reqbot reindex
```

To be able to go back, keep a copy of the volume before removing it.

## Files from outside: what you own

If PDFs reach ReqBot from sources you do not control, set up the sealed reader and the container wall ([Deployment](DEPLOYMENT.md#reading-pdfs-from-outside)); what they do is in [Architecture](ARCHITECTURE.md#files-from-outside).
**Do not accept uploads from the open internet** until customer separation exists (it is not built).

**Deciding on a held file.** By default (`REQBOT_HIDDEN_TEXT=hold`) a PDF that hides text stops its ingest job before anything is indexed. In the Jobs list it shows **Held for review**. Open the job's log
to see the pages, the kind of hiding (white on white, tiny, off the page, invisible) and the character counts; the hidden words themselves are not shown. Open the PDF at those pages.
- Harmless (a scanner's text layer, a watermark, form labels, dotted lines in a table of contents): press **Approve and continue** (or `POST /api/jobs/<id>/approve-hidden-text`). The job runs again and goes
  through. The approval names the exact file that was held, so a file replaced in the meantime is held again.
- Not harmless: leave it. A held job that is never approved is a rejected file. Remove the stored upload and tell the uploader why.
Strict installs set `REQBOT_HIDDEN_TEXT=drop`: such files are rejected with no approval possible. `report` only logs.

**Recurring duties.**

| Duty | How often | Check | If it fails |
|---|---|---|---|
| Review held files | As they appear (they wait, unindexed, until someone decides) | Jobs list: **Held for review** | Approve or leave rejected, as above |
| Keep the wall runner running | Always | With Compose: `sudo podman compose ps wall-runner docker-guard` (they restart themselves; if the guard is down the runner cannot start readers, so reads fail closed, and `sudo podman compose logs docker-guard` lists every request it refused); otherwise `systemctl status reqbot-wall-runner`. `sudo podman ps` shows no stale `reqbot-wall-*` containers | Start it; reads fail closed (upload error `wall_down`, HTTP 503) until it is up |
| Patch the host kernel and Podman (or Docker) | Promptly: the wall depends on them | Your normal patch tooling | A container wall is only as strong as the kernel under it |
| Rebuild the ReqBot image | When Docling, pypdfium2 or their libraries get a security fix, and after any ReqBot update (runner and app images must match) | They are pinned in `pyproject.toml`, so a fix is a deliberate version bump | Rebuild and restart both |
| Watch the logs | Weekly, or alert on it | Ingest log for `Held for review`, `Rejected`, `Removed N invisible character(s)`; failed jobs; disk under the processed folder | See the table below |
| Plan capacity | When uploads queue | The sealed reader needs about 5 GB per running read; jobs run one at a time | Add memory, or accept the queue |

**What you will see.**

| Log line or error | Meaning | Do this |
|---|---|---|
| `Held for review: This PDF contains text a reader cannot see: ...` | Hidden text; nothing indexed. | Decide, as above. |
| `Rejected: This PDF contains text a reader cannot see: ...` | `REQBOT_HIDDEN_TEXT=drop`: no approval possible. | Tell the uploader why. |
| `Hidden text found in <file>: ...` | The same finding, logged in every mode. | As above. |
| `Removed N invisible character(s) from M text item(s) (U+XXXX xN, ...)` | Invisible characters were stripped from the text. | Normal in small numbers. Many tag characters (U+E00xx) or bidirectional overrides (U+202E) in a policy document is a strong sign of tampering. |
| `Docling's models could not be downloaded` | First start on a source install with no internet access. | Download them on a connected host, copy the folder over, set `DOCLING_ARTIFACTS_PATH` (the message gives the command). The container image never needs this. |
| `the sealed reader has no network, and Docling's models are not on disk` | A custom setup without the models; the official image and a normal source install have them. | Run the download command in the message. |
| `the sealed reader ran longer than N seconds and was stopped` | Timeout. | Check the page count and the host's load; raise the timeout only for a trusted file. |
| `the sealed reader's document is N MB, over the ... limit` or `did not validate` | The reader returned something unexpected. | Treat as suspicious: keep the file, do not retry in-process, read the job log. |
| `The container wall is switched on but its runner is not running` (`wall_down`) | The runner is stopped or its heartbeat is over a minute old. | Start it, then read its log. The app never reads without the wall while it is on. |
| Upload refused: `not_pdf`, `too_large`, `too_many_pages`, `unreadable` | Intake checks. | Expected for bad files; the message says why. |

### Running the public checklist service

If a front end (our checklists gateway, or a customer's site) turns uploaded PDFs into Excel checklists through the [public checklist interface](API.md#public-checklist-interface-service-key), these are the duties
it adds on top of the ones above. Nothing is stored: a PDF, its working files and the job record are deleted when the workbook is downloaded or after an hour, so there is no library, customer data or backup to
look after. What you own is the doors and the capacity.

| Duty | How often | Check | If it fails |
|---|---|---|---|
| Keep service keys safe | When someone joins or leaves, and if a key may have leaked | `reqbot service-key list` (names, creation dates and callback hosts, never the keys) | `reqbot service-key revoke NAME` stops that server on its next request; create a new key and give it to the server (only) |
| Callback hosts | When a customer's address changes | The list column in `service-key list` | A host not listed is never called; removing one stops callbacks at once |
| Keep the job runner running | Always | The server (`reqbot serve`) or `reqbot jobs worker` is up | While it is down, jobs wait and uncollected results are not swept (the sweep runs inside the runner, at start and every 5 minutes) |
| Run the hostile-file test | Before opening the service to outsiders, and after any change to Docling, Pillow, Docker or the wall | `python3 tests/hostile/generate.py ./samples` then `python3 tests/hostile/run_hostile.py --base http://127.0.0.1:8000 --key <key> --samples ./samples --stack <compose folder>` (32 hostile and broken files; about 10 minutes) | Any line marked FAIL is a safety problem: do not open the service until it is understood. 2026-12-19: 32 of 32 passed on the stack described in the deployment notes |
| Capacity | When people wait | One job runs at a time, shared with admin ingests; at most `REQBOT_CHECKLIST_MAX_WAITING` (5) wait, one per person per key; a job takes minutes (about 20 seconds for 3 pages on a fast machine, far longer on a slow one) | Raise the limits only with more hardware; a full queue answers 429 and the caller can try later |
| The model machine | Always | The jobs list shows failed "Checklist from an uploaded PDF" jobs; callers see "could not make this checklist right now" | Check that Ollama answers and has the extraction model; details are in the job's error, which callers never see |
| The off switch | In an incident | `REQBOT_PUBLIC_CHECKLISTS=off` and restart `reqbot serve`: the routes answer 503 | Waiting jobs still finish; remove a key to stop one caller only |
| Scratch space | Rarely | Folders under `REQBOT_CHECKLIST_SCRATCH_DIR` (default `<processed>/.checklist-scratch`): owner-only, unguessable names, empty when idle | A folder older than `REQBOT_CHECKLIST_RESULT_SECONDS` with no job is leftover from a crash; the sweep removes it, and it is safe to delete by hand |
| Put it behind a front end | Once | ReqBot should not face the internet directly: the caller's server holds the key and does the end-user sign-in | See [Deployment](DEPLOYMENT.md#serving-the-public-checklist-interface) |

What is in the logs: the command prints only fixed words and turns off all other logging while it runs, because the pipeline logs headings from the document; the job record keeps the state, a short digest of the
submitter, the caller's key name and timestamps, never the file's name or text. A PDF with hidden text is refused with a plain reason the caller can show, and is never held for approval (nobody is there to approve it).

## Troubleshooting

| Symptom | Next check |
|---|---|
| `reqbot` runs an old version | Inspect `command -v reqbot` and `reqbot --version`; check PATH and reinstall the intended revision. |
| `pip` refuses to install (`externally-managed-environment`) | Install inside a virtual environment; see [Deployment](DEPLOYMENT.md#source-installation). |
| Ingest fails at PDF reading (Step A) with `libGL.so.1` or `libxcb.so.1` not found | Install the system libraries: `sudo apt install libgl1 libglib2.0-0`. The container image does not need them. |
| Ollama model not found | Compare configured roles to `ollama list` on the configured service. |
| Browser root returns no GUI | Build frontend before package install; API may still be available at `/api-docs`. |
| Browser shows old frontend | Reload/hard-refresh; for a packaged install, rebuild and reinstall/recreate. |
| Document listed, no search results | Check indexing logs, collection reachability, filters, and query topic. |
| Trace has no context | Verify matching chunks exist and were indexed using the requirements' document_id. |
| Reindex chose an unexpected run | Compare artifact modification times, including stale higher-tier files. |
| Embedding mismatch or dimension error | Restore intended model settings or rebuild both indexes with the new model. |
| Settings update returns 403 | The API requires a loopback client; container/proxy connections may not qualify. |
| Offline ingest downloads/fails | Warm and transfer the missing assets, then repeat network-disabled qualification. |

Remote workspace port forwarding is a separate layer from ReqBot's listener:
forward port 8000 through that workspace tool, and inspect its tunnel if the
server responds locally but your browser cannot connect.
