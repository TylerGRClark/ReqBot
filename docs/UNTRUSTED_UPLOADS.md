# Running ReqBot for files from outside

[Documentation index](README.md) · [Configuration](CONFIGURATION.md) · [Operations](OPERATIONS.md) · [Build plan](HOSTILE_PDF_INTAKE_PLAN.md)

A PDF from an unknown source can attack the software that reads it, or carry text a person cannot see that is meant for an AI model. This page says what ReqBot does about that **today**, what you must do as the operator, and what is not built yet. The full design and the order of work are in the [build plan](HOSTILE_PDF_INTAKE_PLAN.md); this page describes only what exists.

## What protects an upload today

| Protection | Where | State |
|---|---|---|
| Only an admin can upload; plain file name, `%PDF-` at byte 0, 100 MB size cap, 1,500 page cap | intake (`services/intake_service.py`) | On |
| The page count is read in an isolated child: no keys or service addresses, an empty working folder, no writing files, memory/CPU/open-file limits | intake | On |
| Docling reads the PDF in a separate child (scrubbed environment, no model-hub access); only its JSON document comes back, validated, with a size cap | `REQBOT_SEALED_READ=1` | **Off by default** |
| Text a reader cannot see (invisible, white on the page, transparent, under 2 pt, off the page) is found and logged | runs inside the sealed reader | On when the sealed reader is on; **report only** |
| Invisible characters (tag characters, bidirectional overrides, zero-width characters, stray control characters) are removed from the text before chunking; visible wording is never changed | every ingest | On |
| Adversarial test files (decompression bomb, fake headers, encrypted, truncated, looping page tree) fail cleanly | test suite | On |

## Not built yet

A container wall around the reader (no network, read-only filesystem, no secrets); a runner service to start it; separate storage and customer tagging for uploads from outside; a Qdrant API key and quotas; dropping a document that hides text (needs a review of real documents first). Until the wall exists, the sealed reader is a separate process, not a separate machine: a flaw in the PDF libraries could still reach what that process can reach. **Do not accept uploads from the open internet on this basis.**

## Turning on the sealed reader

1. Download Docling's models once, about 1.3 GB (the Docker image does not include them): `docling-tools models download -o /path/to/models`.
2. Set, for the ingest process: `REQBOT_SEALED_READ=1` and `DOCLING_ARTIFACTS_PATH=/path/to/models` (a read-only mount is fine).
3. Give ingest at least 6 GB of memory. Docling used about 5 GB and four cores on a 3-page test. Do not set `REQBOT_SEALED_READ_MEMORY_MB` small.
4. Ingest one known PDF and compare with an in-process run. On a 3-page test the document and chunks were identical and the sealed read took about the same time.

Settings (environment only): `REQBOT_SEALED_READ_TIMEOUT_SECONDS` (3600), `REQBOT_SEALED_READ_MAX_JSON_MB` (300), `REQBOT_SEALED_READ_MEMORY_MB` (none). Full list in [Configuration](CONFIGURATION.md).

## What you will see, and what to do

| Log line or error | Meaning | Do this |
|---|---|---|
| `Hidden text found in <file>: This PDF contains text a reader cannot see: ...` | The file hides text. The document was still read (report only). | Open the PDF and look at the pages named. If it is not a harmless artifact (a scanner's text layer, a watermark), treat the file as hostile: remove the document by id and tell the uploader why. Note the reason and page for the tuning review. |
| `Removed N invisible character(s) from M text item(s) (U+XXXX xN, ...)` | Invisible characters were stripped from the text. | Normal in small numbers. Many tag characters (U+E00xx) or bidirectional overrides (U+202E) in a policy document is a strong sign of tampering. |
| `the sealed reader has no network, and Docling's models are not on disk` | Step 1 or 2 above was skipped. | Download the models and set `DOCLING_ARTIFACTS_PATH`. |
| `the sealed reader ran longer than N seconds and was stopped` | Timeout. | Check the file's page count and the host's load; raise the timeout only for a trusted file. |
| `the sealed reader's document is N MB, over the ... limit` or `did not validate` | The child returned something unexpected. | Treat as suspicious: keep the file, do not retry in-process, look at the job log. |
| Upload refused: `not_pdf`, `too_large`, `too_many_pages`, `unreadable` | Intake checks. | Expected for bad files; the message says why. |

## Operator duties this adds

- **Patching:** the host kernel and container runtime; the ReqBot image (rebuild when Docling, pypdfium2 or their libraries get security fixes; they are pinned in `pyproject.toml`, so a fix is a deliberate version bump).
- **Models:** keep the downloaded models folder with the deployment; re-download when Docling is upgraded.
- **Watching:** the ingest log for the warnings above; failed ingest jobs; disk space under the processed folder.
- **Reviewing:** someone looks at every hidden-text warning and decides. Until a drop rule exists, nothing is refused automatically.
- **Capacity:** the sealed reader needs about 5 GB per running read, and jobs run one at a time, so a queue builds under load.

## Known limits

- The hidden-text audit trusts a page that is one full-page picture to carry a scan's text layer, so invisible text under a forged scan is not reported. The defense for that case is on the model side: document text is data and is never given tools.
- The audit has only been run on hand-built files and about 680 pages of ordinary PDFs (no findings). Its false-positive rate on the full library is unmeasured, which is why it only reports.
- A reader that has been compromised can lie about its own audit result. The audit is a tripwire against ordinary hidden text, not a guarantee.
