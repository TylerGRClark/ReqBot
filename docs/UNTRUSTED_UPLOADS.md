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
| **Container wall:** the read happens in a sealed container (no network, read-only filesystem, no capabilities, no secrets, unprivileged user, memory/CPU/process caps), started by a small separate runner. Only two named files come back, size-capped. A wall that is on but whose runner is down fails closed. | `REQBOT_SEALED_WALL_DIR` plus the runner | **Off by default**; on in the enterprise setup |
| Adversarial test files (decompression bomb, fake headers, encrypted, truncated, looping page tree) fail cleanly | test suite | On |

## Not built yet

Customer tagging and separate storage for uploads from outside; a Qdrant API key and quotas; dropping a document that hides text (needs a review of real documents first); a signed, versioned runner image. **Do not accept uploads from the open internet until those are done.** With the container wall on, a flaw in the PDF libraries is trapped in a throwaway container with no network and no secrets; the remaining risks are on the storage and search side.

## Turning on the sealed reader

1. Download Docling's models once, about 1.3 GB (the Docker image does not include them): `docling-tools models download -o /path/to/models`.
2. Set, for the ingest process: `REQBOT_SEALED_READ=1` and `DOCLING_ARTIFACTS_PATH=/path/to/models` (a read-only mount is fine).
3. Give ingest at least 6 GB of memory. Docling used about 5 GB and four cores on a 3-page test. Do not set `REQBOT_SEALED_READ_MEMORY_MB` small.
4. Ingest one known PDF and compare with an in-process run. On a 3-page test the document and chunks were identical and the sealed read took about the same time.

Settings (environment only): `REQBOT_SEALED_READ_TIMEOUT_SECONDS` (3600), `REQBOT_SEALED_READ_MAX_JSON_MB` (300), `REQBOT_SEALED_READ_MEMORY_MB` (none). Full list in [Configuration](CONFIGURATION.md).

## Turning on the container wall

The wall adds one small always-on process, the runner (a few megabytes while idle; the 5 GB reader exists only while a PDF is being read). It is off unless you set `REQBOT_SEALED_WALL_DIR`.

1. Do steps 1 and 3 above (models, memory). The runner mounts the models folder read-only into each container.
2. Create the spool folder and a shared group: the runner's user and the app's user must both be in it (or run both as the same user). Mode `2770`, group-owned. The runner sets the modes of its own subfolders explicitly (so the shell's `umask` does not matter).
3. Give **only the runner's user** access to Docker. Never the app's user: Docker access is root on the host, and keeping it away from the app is the reason the runner exists.
4. Start the runner: `python3 deploy/wall_runner.py --spool /var/lib/reqbot/wall --models /var/lib/reqbot/models --image reqbot:latest`, or install `deploy/reqbot-wall-runner.service`.
5. Set `REQBOT_SEALED_WALL_DIR=/var/lib/reqbot/wall` for the app (in Docker, mount the same folder, as in `docker-compose.example.yml`).
6. Ingest a known PDF. Check `docker ps` shows a `reqbot-wall-<id>` container while it runs and none afterward.

What happens at the edges:
- The upload page-count check also runs inside the wall (about a second per file), so with the wall on no PDF is ever opened by the app or by a child of the app.
- If an admin cancels an ingest, or the app dies, the runner notices within about 20 seconds (the app refreshes a mark in `alive/` every 2 s while it waits) and kills that container, so a cancelled read does not keep the machine busy. Verified with a real 23-page PDF: the container was gone 20 s after the app was killed, long before the read would have finished.
- Page counts have their own lane in the runner, so an upload's quick check never waits behind a conversion that can run for an hour. Reads run one at a time; a read waiting its turn is not timed out for the time it spends waiting (up to `REQBOT_SEALED_WALL_QUEUE_SECONDS`, default 6 hours).
- On startup the runner stops any wall containers left over from a previous run that crashed.
- If the runner is down when a PDF arrives, the upload is refused with a plain "wall is not running" message (HTTP 503); nothing is read outside the wall.

To turn the wall off, unset `REQBOT_SEALED_WALL_DIR` and stop the runner. The runner image must contain the same ReqBot code as the app (rebuild both together).

Verified on a development host with real Docker: a hostile PDF went through in about 20 seconds; from inside the container, network and DNS access, writing to the app, input, models and system folders, running programs from temp space, reaching the Docker socket or the host's files, and raising privileges were all blocked. Only the output folder was writable.

## What you will see, and what to do

| Log line or error | Meaning | Do this |
|---|---|---|
| `Held for review: This PDF contains text a reader cannot see: ...` (the job shows "held for review") | The file hides text. Nothing was indexed. By default (`REQBOT_HIDDEN_TEXT=hold`) the job stops and waits for an admin. | Open the PDF and look at the pages named. If it is a harmless artifact (a scanner's text layer, a watermark), approve it (the "Approve and continue" button on the job in the Jobs list, or `POST /api/jobs/<id>/approve-hidden-text`). The approval names the exact file that was held (by its digest), so a file replaced in the meantime is held again; the job runs again and goes through. Otherwise leave it: a held job that is never approved is a rejected file. Remove the stored upload and tell the uploader why. |
| `Rejected: This PDF contains text a reader cannot see: ...` | `REQBOT_HIDDEN_TEXT=drop` is set, so no approval is possible. | Nothing to approve. Tell the uploader why. |
| `Hidden text found in <file>: ...` | Same finding, written to the log in every mode (`report` mode only logs it). | As above. |
| `Removed N invisible character(s) from M text item(s) (U+XXXX xN, ...)` | Invisible characters were stripped from the text. | Normal in small numbers. Many tag characters (U+E00xx) or bidirectional overrides (U+202E) in a policy document is a strong sign of tampering. |
| `the sealed reader has no network, and Docling's models are not on disk` | Step 1 or 2 above was skipped. | Download the models and set `DOCLING_ARTIFACTS_PATH`. |
| `the sealed reader ran longer than N seconds and was stopped` | Timeout. | Check the file's page count and the host's load; raise the timeout only for a trusted file. |
| `the sealed reader's document is N MB, over the ... limit` or `did not validate` | The child returned something unexpected. | Treat as suspicious: keep the file, do not retry in-process, look at the job log. |
| `The container wall is switched on but its runner is not running` (upload error `wall_down`) | The runner is stopped or its heartbeat is older than a minute. | Start it (`systemctl status reqbot-wall-runner`, then its log). The app never reads without the wall while it is on. |
| Upload refused: `not_pdf`, `too_large`, `too_many_pages`, `unreadable` | Intake checks. | Expected for bad files; the message says why. |

## Operator duties this adds

- **The runner:** keep it running (a systemd unit restarts it); watch its log; patch Docker and the host kernel promptly, since the wall depends on them; rebuild the image whenever ReqBot or Docling changes.
- **Patching:** the host kernel and container runtime; the ReqBot image (rebuild when Docling, pypdfium2 or their libraries get security fixes; they are pinned in `pyproject.toml`, so a fix is a deliberate version bump).
- **Models:** keep the downloaded models folder with the deployment; re-download when Docling is upgraded.
- **Watching:** the ingest log for the warnings above; failed ingest jobs; disk space under the processed folder.
- **Reviewing:** someone looks at every file held for hidden text and decides: approve it, or leave it rejected. A held file waits (it is not indexed) until someone does. Strict installs can set `REQBOT_HIDDEN_TEXT=drop` so nothing needs a decision. Note the warning shows pages, reason and character counts, not the hidden words themselves.
- **Capacity:** the sealed reader needs about 5 GB per running read, and jobs run one at a time, so a queue builds under load.

## Known limits

- The hidden-text audit trusts a page that is one full-page picture to carry a scan's text layer, so invisible text under a forged scan is not reported. The defense for that case is on the model side: document text is data and is never given tools.
- The audit has only been run on hand-built files and about 680 pages of ordinary PDFs (no findings). Its false-positive rate on the full library is unmeasured, which is why it only reports.
- A reader that has been compromised can lie about its own audit result. The audit is a tripwire against ordinary hidden text, not a guarantee.
