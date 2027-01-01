# Configuration reference

[Documentation index](README.md) · [Deployment](DEPLOYMENT.md) · [CLI](CLI.md)

Run `reqbot init` for guided setup. Settings are stored in
`~/.config/reqbot/config.json` for the account running ReqBot. In a container,
that is the container account's home directory, not your host account's home.

## Precedence and inspection

The configuration loader applies these layers in order:

1. Built-in defaults.
2. Recognized keys in `~/.config/reqbot/config.json`.
3. Supported `REQBOT_*` environment variables.

Command-line flags override the loaded value for that command where a flag is
available. There is no general `--config` flag or configurable config-file path.

`reqbot status` shows service reachability and configured model roles. For a
complete effective configuration, start `reqbot serve` and request:

```bash
curl -sS http://127.0.0.1:8000/api/config
```

The response has `config` and `env_overridden` fields. Saving a file setting does
not override an active environment variable. Set environment variables before
starting the CLI, API, or MCP process; restart a running process after changing
its environment. Start a new CLI/shell session after changing its config file.
API and MCP requests load configuration on each call.

## Supported settings

Defaults below are from [core/config.py](../core/config.py). **None** in the last
column means no dedicated `REQBOT_*` override is implemented.

| Setting | Built-in default | Purpose | Environment override |
|---|---|---|---|
| `ollama_url` | `http://localhost:11434` | Ollama for embeddings, extraction, enrichment, rewrite, and local synthesis. | `REQBOT_OLLAMA_URL` |
| `qdrant_url` | `http://localhost:6333` | Qdrant requirements/context indexes. | `REQBOT_QDRANT_URL` |
| `default_model` | `llama3.1:8b-instruct-q4_K_M` | Fallback for the three inheriting model roles below. | `REQBOT_DEFAULT_MODEL` |
| `extraction_model` | `null` → `default_model` | Requirement finding (Step C): the model labels each clause of the document. `reqbot init` suggests `gemma4:26b` (about 16 GB), the model the current prompt was measured with ([QUALITY](QUALITY.md)); an existing configuration is never changed. | `REQBOT_EXTRACTION_MODEL` |
| `enrichment_model` | `null` → `default_model` | Unused: enrichment was removed. The key is still accepted so older config files load. | `REQBOT_ENRICHMENT_MODEL` |
| `rewrite_model` | `null` → `default_model` | Search query rewriting and HyDE hypotheses. | `REQBOT_REWRITE_MODEL` |
| `synthesis_model` | `qwen2.5:14b` | Local answer/evidence synthesis. | `REQBOT_SYNTHESIS_MODEL` |
| `embedding_model` | `nomic-embed-text` | Dense embeddings for indexing and querying. | `REQBOT_EMBEDDING_MODEL` |
| `rerank_url` | unset | Address of the optional re-ranker service (see DEPLOYMENT.md). When set, search uses it automatically and falls back to the normal order with a warning if it is down; unset leaves search unchanged. | `REQBOT_RERANK_URL` |
| `top_k` | `20` | Default result limit for CLI `ask` and `compare`. | `REQBOT_TOP_K` |
| `min_score` | `0.02` | Default RRF score cutoff for CLI search and MCP search. | `REQBOT_MIN_SCORE` |
| `processed_dir` | `~/documents/processed` | Durable processed artifacts; `~` expands for the running account. | `REQBOT_PROCESSED_DIR` |
| `authority_registry` | `null` → `~/.config/reqbot/authority.json` | Optional document authority metadata. | None |
| `synthesis_backend` | `local` | Answer generation: `local`, `remote`, or `none`. | `REQBOT_SYNTHESIS_BACKEND` |
| `remote_provider` | `anthropic` | Remote provider: `anthropic` or `openai`. | None |
| `remote_model` | `claude-sonnet-4-6` | Model identifier used for remote synthesis. | None |
| `api_key_env` | `ANTHROPIC_API_KEY` | Name of the environment variable containing the provider key. | None |
| `questions_model` | `qwen2.5:14b` | Model that drafts audit questions. | `REQBOT_QUESTIONS_MODEL` |
| `criticality_model` | the questions model | Model that scores criticality. | `REQBOT_CRITICALITY_MODEL` |
| `connections` | none | Other model servers, by name (see "Model connections"). | `REQBOT_CONNECTIONS` (JSON) |
| `role_connections` | none | Which of those servers each job uses; a job not listed uses `ollama_url`. | `REQBOT_ROLE_CONNECTIONS` (`job=name,...`) |

The loader also exposes `authority`, derived from the registry. It is not a
persisted config setting.

Adding documents from the web page is limited by environment variables only, so a
browser-editable settings screen cannot raise them: `REQBOT_MAX_UPLOAD_MB` (default
100), `REQBOT_MAX_PDF_PAGES` (default 1500) and `REQBOT_INBOX_DIR` (default
`<processed_dir>/.inbox`). The page count behind the page cap is read with
`pypdfium2`, which `pyproject.toml` pins by name (`==5.5.0`, the version in the
known-good set; it also arrives through Docling's standard install).

**Names the web server answers to.** `reqbot serve` refuses a request sent under a name it does not know, so that a web page cannot reach it through your browser under the
page's own domain. IP addresses, single-word names, names under `.local`, `.localhost`, `.internal` and `.home.arpa`, and the machine's own name always work. If you reach
ReqBot by any other name (behind a reverse proxy, or a VPN's DNS), list it in `REQBOT_ALLOWED_HOSTS`, comma separated.

`REQBOT_CHECKLIST_SCRATCH_DIR` (default `<processed folder>/.checklist-scratch`) is where the public checklist service works: each job gets an owner-only folder with an unguessable name, and
nothing there is ever written to the library or the search index. `REQBOT_CHECKLIST_RESULT_SECONDS` (default 3600) is how long a finished result, or a failure reason, is kept if nobody downloads
it; after that a sweep (at start and every five minutes while the job runner is up) deletes the folder and the job's record. `REQBOT_SERVICE_KEYS` (optional) supplies service keys for the public checklist interface as `name=key,name2=key2`; otherwise they are kept, hashed, in `~/.config/reqbot/service_keys.json`
(see [`reqbot service-key`](CLI.md#service-key)). `REQBOT_CHECKLIST_MAX_PAGES` (default 100) caps the pages of a public checklist upload (`REQBOT_MAX_UPLOAD_MB` caps its size, as for admin uploads), and
`REQBOT_PUBLIC_CHECKLISTS=off` switches the whole [public checklist interface](API.md#public-checklist-interface-service-key) off (it answers 503). `REQBOT_CHECKLIST_SECONDS_FIXED` (default 14) and `REQBOT_CHECKLIST_SECONDS_PER_PAGE` (default 3.5) drive the time estimates a waiting caller is shown (measured on a 16-core host with an 8-billion-parameter
model: 3 pages took 24 s and 22 pages 89 s); raise them for a slower machine or a bigger model. `REQBOT_CHECKLIST_MAX_WAITING` (default 5) is how many
public checklist jobs may wait; one more is refused. A submitter with a checklist already waiting or running is refused a second. See the [public checklist plan](plans/PUBLIC_CHECKLIST_PLAN.md).

`REQBOT_HIDDEN_TEXT` decides what happens to a PDF that hides text from a reader (white on white, tiny, off the page, invisible): `hold` (the default) stops the
ingest job and waits for an admin to approve it; `report` only logs it and goes on; `drop` rejects the file with no way to approve. Unrecognised values mean `hold`.
Files without hidden text are never affected.

Reading a PDF is the riskiest step for files from outside. With `REQBOT_SEALED_READ=1`
(off by default) Docling runs in a separate child process instead of inside the
ingest process. The child gets none of the app's environment (no keys, no service
addresses), an empty working folder, no model-hub access (`HF_HUB_OFFLINE=1`), and only its
document comes back, as JSON, checked against the document model and a size cap. Because the
reader has no network, Docling's models must already be on disk, and they are: the Docker image
contains them (downloaded at build time; `DOCLING_ARTIFACTS_PATH` is already set inside it), and a
source install downloads them (about 1.3 GB, once) the first time ReqBot starts, into
`~/.cache/reqbot/docling-models-<version>`. Setting `DOCLING_ARTIFACTS_PATH=<folder>` yourself uses
that folder instead and skips the download (the way to do it on an air-gapped host). The reader also runs the hidden-text audit and logs a warning when a PDF
hides text (report only; the document is still read).
Output is identical to the in-process read. Tuning, all environment-only:
`REQBOT_SEALED_READ_TIMEOUT_SECONDS` (default 3600), `REQBOT_SEALED_READ_MAX_JSON_MB`
(default 300) and `REQBOT_SEALED_READ_MEMORY_MB` (default none; Docling used about
5 GB on a 3-page test, so do not set a small cap). Setup:
[Deployment](DEPLOYMENT.md#reading-pdfs-from-outside); background: [the intake plan](plans/HOSTILE_PDF_INTAKE_PLAN.md).

The stronger form is the container wall (on by default in the Docker Compose example, which sets this and runs the runner for you; `REQBOT_WALL_SPOOL` there picks the shared folder, default `/var/lib/reqbot/wall`): set `REQBOT_SEALED_WALL_DIR=<spool folder>` and the read happens
in a sealed container (no network, read-only filesystem, no capabilities, no secrets, memory and CPU caps,
unprivileged user) started by a separate small runner, `deploy/wall_runner.py`, which is the only thing
that touches Docker. The app only exchanges files through the spool folder. Setting it implies
`REQBOT_SEALED_READ=1`. Unset it to turn the wall off (the sealed reader then runs as a separate process
if `REQBOT_SEALED_READ=1`, or in-process if not). If the wall is on and the runner is not running, the
read fails with a plain message; it never falls back to reading in the app. Setup:
[Deployment](DEPLOYMENT.md#reading-pdfs-from-outside); duties: [Operations](OPERATIONS.md#files-from-outside-what-you-own).

The admin access code (job routes) is deliberately not a config setting: it is
kept in `~/.config/reqbot/access.json` (created by `reqbot token`) or taken from
the environment variable `REQBOT_ADMIN_TOKEN`, so `GET /api/config` and Settings
cannot reveal it.

The network MCP door (`reqbot mcp --http`) is also configured by environment only:
`REQBOT_MCP_CODE_FILE` (`name=/path` to a file holding one code),
`REQBOT_MCP_CODES` (access codes as `name=code,name2=code2`, each code at least 24
characters, for a container; saved codes live in `~/.config/reqbot/mcp_codes.json`,
hashed, created by `reqbot mcp-code add`), `REQBOT_MCP_MAX_CONCURRENT` (calls at
once, default 4, 1 to 32) and `REQBOT_MCP_LOG` (the request log, default
`<processed_dir>/.mcp/requests.jsonl`).

HTTP request defaults are defined by the API request models: for example,
`/api/ask` defaults to `top_k=20` and `min_score=0.02` even if those file settings
have changed. MCP and CLI commands also have some fixed per-command defaults;
consult their references instead of assuming all defaults come from this table.

## Example file

```json
{
  "ollama_url": "http://localhost:11434",
  "qdrant_url": "http://localhost:6333",
  "default_model": "llama3.1:8b-instruct-q4_K_M",
  "extraction_model": null,
  "enrichment_model": null,
  "rewrite_model": null,
  "embedding_model": "nomic-embed-text",
  "synthesis_backend": "none",
  "processed_dir": "~/documents/processed"
}
```

Omitted keys use built-in defaults. Use JSON numbers for numeric settings.
`null` or an empty string for extraction/enrichment/rewrite means inherit
`default_model`; an explicit model name pins that role independently.
`synthesis_model` and `embedding_model` never inherit `default_model`.

The file loader is not a general schema validator. Unknown keys are ignored;
unreadable or malformed JSON falls back to defaults/environment. Malformed
numeric environment values are ignored. Prefer `init` or the settings API to
hand editing, and inspect effective values after edits.

## Local, remote, and retrieval-only operation

- **Local:** install the configured synthesis model in Ollama and use
  `synthesis_backend: "local"`.
- **None:** `synthesis_backend: "none"` disables generated answer text. Local
  embedding and retrieval-related model calls still run.
- **Remote:** install the `remote` extra, choose a provider/model, and supply the
  provider key in the environment of the ReqBot process. Only synthesis uses
  this provider; ingestion and local retrieval model roles still use Ollama.

Example remote settings:

```json
{
  "synthesis_backend": "remote",
  "remote_provider": "anthropic",
  "remote_model": "claude-sonnet-4-6",
  "api_key_env": "ANTHROPIC_API_KEY"
}
```

Do not store the key itself in `config.json`. `api_key_env` names the variable
that contains it. For OpenAI, set the provider, an available model identifier,
and the corresponding key variable together.

API/MCP synthesis routes fall back to local synthesis when remote mode is
configured but the named key variable is missing. CLI synthesis paths also
support a local fallback. Request `synthesize=false` when you only want retrieved
records. Remote synthesis sends selected requirement text to the provider;
`context`/`show_context` can add source text. An external AI client can also send
MCP tool results to its own model provider regardless of ReqBot's synthesis mode.

## A database on another machine

Point `qdrant_url` (or `REQBOT_QDRANT_URL`) at it, **with the port** (`https://db.example.com:6333`; without one ReqBot's parts disagree about which to use). A database that asks for a key gets it from the
environment variable `REQBOT_QDRANT_API_KEY`. The key is never written to the config file and is sent only to the configured address, not to one typed into a settings check or given with `--qdrant-url`.
Use `https` whenever the connection leaves a network you trust: over `http` the key travels unencrypted. For a certificate your system does not already trust, set `REQBOT_QDRANT_CA` to its file. (The bundled database uses `https` with a certificate made for the install.) ReqBot's documents folder stays on the machine ReqBot runs on.

With Docker Compose, put both in the `.env` file beside `docker-compose.yml`; no file needs editing:

```
REQBOT_QDRANT_URL=https://db.example.com:6333
REQBOT_QDRANT_API_KEY=...
```

The bundled database gets a key of its own automatically (`REQBOT_QDRANT_API_KEY_FILE`, read only for the Compose service `qdrant`; see [Deployment](DEPLOYMENT.md#passwords-made-for-your-install)).

The database needs no special settings: a plain Qdrant of the version `docker-compose.example.yml` pins, with a key if you want one. ReqBot creates its own collections. The bundled `qdrant` service still starts and
stays empty; you may remove it, together with the `- qdrant` lines under `depends_on`.

## Model connections

By default every model job uses the Ollama server at `ollama_url`. You can point a job at a different server that speaks the OpenAI-style HTTP API (OpenAI, vLLM,
the llama.cpp server, LM Studio, a company gateway, or Ollama's own `/v1`):

```json
{
  "connections": {
    "gateway": {"type": "openai", "base_url": "https://models.example.com/v1", "api_key_env": "REQBOT_GATEWAY_KEY"}
  },
  "role_connections": {"rewrite": "gateway", "synthesis": "gateway"},
  "rewrite_model": "the-model-id-on-that-server",
  "synthesis_model": "the-model-id-on-that-server"
}
```

Jobs that can be moved:

| Job | What it does | Model setting |
|---|---|---|
| `rewrite` | Query rewriting | `rewrite_model` |
| `hyde` | Follows `rewrite` unless set | `rewrite_model` |
| `synthesis` | Answers and evidence packs | `synthesis_model` |
| `labeling` | Finding the requirements during ingest | `extraction_model` |
| `titles` | Document titles | `default_model` |
| `questions` | Draft audit questions | `questions_model` |
| `criticality` | Criticality scoring | `criticality_model` |
| `embedding` | The search index and search queries (see "Moving embeddings") | `embedding_model` |

Naming any other job is an error. **Criticality** is read from token probabilities where the server gives them (Ollama). An OpenAI-style server that gives none is asked for a number from 0 to 100 instead. That was measured on Gemini Flash-Lite only; a small model on such a server may rank poorly, and `criticality` can be left on Ollama while `questions` moves.

- **What leaves your network.** A moved job sends its text to that server: your question for rewriting, and your question plus the retrieved requirement text for
  synthesis, the document's text for labeling and its cover page for titles. ReqBot logs the server's name the first time. With no `role_connections`, nothing changes.
- **Labeling quality was measured with the local model.** Another model may label differently; compare on a document you know before relying on it. Ingest sends one
  request per few sentences, so mind the server's rate limits.
- **Keys** are read from the environment variable named in `api_key_env`; they are never written to the config file.
- **No silent fall back.** A misspelled connection or job, or a missing key, is an error. A failed rewrite only skips the rewrite (the search still runs with your own
  words); a failed synthesis is reported.
- **Model names** are the usual settings (`rewrite_model`, `synthesis_model`), using the ids of the server you chose.
- Optional per connection: `timeout` (seconds) and `min_output_tokens` (models that reason before answering can use up a small limit and return nothing).
- `synthesis_backend: "none"` still turns answers off; `"remote"` (below) takes precedence over `role_connections`.

### Moving embeddings

Embeddings turn text into the numbers the search index is built from, and numbers from different models or servers do not compare. So moving `embedding` means
rebuilding the whole index: set `role_connections.embedding` and `embedding_model`, then run `reqbot reindex`. The old index keeps serving until the new one is complete; in between, search, compare and evidence use **keywords only** and say so, because
the old numbers do not compare with the new server's.
ReqBot refuses to add documents to an index built by another source. A hosted service receives **every requirement and document chunk** during the rebuild, and each
search question afterwards; check that your publications may be sent there. Optional per connection: `embedding_batch` (texts per request, default 100).

With every role moved, ReqBot needs no local model server (the optional re-ranker is a separate service). `reqbot status`, the System page and the setup check list each other server, whether it answers and which jobs use it (checking asks only for its model list), and stop asking for Ollama when no job needs it.

## Changing models

ReqBot does not pull models automatically. Install the selected models on the
Ollama service before using them.

Changing extraction or enrichment affects later pipeline runs; it does not
rewrite existing JSONL. Changing rewrite or synthesis affects subsequent queries.
Changing **embedding_model** requires rebuilding both indexes:

```bash
reqbot reindex
```

Search responses warn when returned records were embedded with another model.
This is not a guarantee that incompatible vectors can be searched: a vector
dimension mismatch can cause Qdrant to reject the query before results exist.
Keep the old model/config available until the rebuild succeeds.

## Authority registry

An optional registry supplies authority labels/weights for CLI trace, comparison,
evidence display, and interactive-shell inspection. It does not currently
reweight retrieval or add authority fields to indexed payloads.
Its top-level `documents` list contains entries such as:

```json
{
  "documents": [
    {
      "source_pdf": "policy.pdf",
      "authority_weight": 1,
      "document_type": "policy",
      "framework": "example",
      "revision": "1",
      "publication_date": "2026-01-01"
    }
  ]
}
```

`source_pdf` identifies an entry; `authority_weight` defaults to 1 when omitted,
and the other metadata fields default to empty strings. Match the source PDF filename.
A missing/unreadable registry is treated as empty. If a configured path is
missing, the loader also tries the default registry path. Registry edits are
picked up by a new CLI/shell session; reindex is not required.

## Settings API and container persistence

`POST /api/config` partially updates supported settings and writes the file with
owner-only permissions. It accepts only loopback clients and cannot edit
`processed_dir`, `authority_registry`, or derived `authority`. See
[API settings](API.md#configuration-endpoints) for fields and errors.

The example Compose deployment persists processed artifacts, Qdrant storage and the
container's config directory (a named volume, `reqbot-config`, at
`/root/.config/reqbot`), so settings saved through the Settings page or `reqbot init`
survive container replacement. A new install starts with an empty folder. Prefer
Compose environment variables for supported fields; for file-only settings, put the
file in that volume.
