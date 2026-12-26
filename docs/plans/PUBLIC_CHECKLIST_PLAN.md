# Public checklist from an uploaded PDF: plan

*2026-12-18. Steps 1 to 5 and 7 of section 5 are built (the stateless run and scratch space: `reqbot checklist-run`, `core/scratch.py`; the job kind with limits, states, one-time download and expiry: `services/job_service.py`; the service keys: `core/service_keys.py`, `reqbot service-key`; the three routes: `api/routes/public_checklists.py`; callbacks: `send_checklist_callback` in the job service); the rest is not.* The owner's idea: a person uploads a PDF, ReqBot runs its normal pipeline, and the person gets an Excel checklist back. **Nothing is kept**: no account, no profile, no search index, no copy of the file or of what was extracted. This builds on [the hostile-PDF intake work](HOSTILE_PDF_INTAKE_PLAN.md) (the sealed reader, container wall and hidden-text check are what make accepting a stranger's PDF safe) and on `ingest --no-index` and the checklist export, which already exist.

## Scope and boundary

- ReqBot is a back end. It does **not** build a customer's web page, styling or sign-in. It offers a small service interface (section 3) that any front end can call.
- Sign-in belongs to whoever fronts ReqBot. Today that is the existing checklists front door (an email-code login limited to `@us.af.mil` addresses, then a thin gateway that re-checks the signed-in email and rate-limits). A customer site with its own login (for example a CAC-protected one) would call the same interface from its server. ReqBot authenticates the **calling server** with a service key, never an end user, and is not meant to face the internet directly.
- Long-term goal: adapt this to whatever front end a customer already runs. Until a customer's contract is known, the interface below is our proposal, kept small and conventional (ticket, status, one-time download, optional callback).

## Decisions made

| Decision | Choice |
|---|---|
| Storage | None. The run happens in a private working folder that is deleted when the result is downloaded or after a time limit. No Qdrant write, no library write. |
| Files with hidden text | Dropped with a plain reason. No admin is present to approve one, so this job kind forces `REQBOT_HIDDEN_TEXT=drop`. |
| Waiting | The caller gets a ticket at once; a long job is polled, or ReqBot calls back. No request is held open for minutes. |
| Starting limits (owner, 2026-12-18) | 100 pages per upload; one job running at a time overall; at most 5 waiting; one active job per submitter; result kept 1 hour. All adjustable by environment setting. |
| Email-me-when-done | Not built. It means storing addresses and sending mail; a customer front end can do it with the callback. |

## 1. What a job does

1. Accept the PDF (streamed, size cap, `%PDF-` check, page-count check in the sealed reader or wall, exactly as admin intake does).
2. Make a private working folder (owner-only permissions) under a configured scratch location. Nothing in it is shared with the library.
3. Run the existing pipeline with indexing off (`--no-index`) into that folder, with the hidden-text policy forced to `drop`, in the container wall if configured.
4. Build the checklist from that folder with the existing checklist code, and write the Excel file.
5. Delete everything else at once: the PDF, chunks, extracted rows, run folder, and per-job log text that could contain document content (the job record keeps only state, step, timestamps and a plain failure reason).
6. Keep the Excel file until it is downloaded once or the retention time passes, then delete it too. A startup sweep removes anything older than the retention time that a crash left behind.

## 2. State and deletion

States: `queued`, `running`, `ready`, `failed`, `expired`. A `failed` job keeps only a plain reason (for example "this PDF contains text a reader cannot see", "more than 100 pages", "could not be read") and is itself removed after the retention time. Download returns the file once (a second request answers 404, same as an unknown ticket). Tickets are long random strings, never sequential, and a ticket is only valid for the key that created it.

## 3. The service interface (proposal)

| Call | Purpose |
|---|---|
| `POST /api/v1/checklists` (PDF as the request body, `filename` query, optional `callback_url`) | Returns `202` with `{ticket, status_url}`; `413` too large, `422` not a PDF / too many pages / unreadable, `429` queue full or this submitter already has a job, `503` wall down. |
| `GET /api/v1/checklists/{ticket}` | `{state, ...}`: queued (position, estimate), running (step, percent, time left), ready (expires_at), failed or expired (reason). |
| `GET /api/v1/checklists/{ticket}/result` | The `.xlsx`, once; then the job is deleted. |
| Callback | When a job reaches `ready` or `failed`, ReqBot sends one signed `POST` to `callback_url` (only if the key is configured to allow callbacks, and only to hosts on that key's allow-list) with the ticket and state, never content. |

Requests carry a service key (`Authorization: Bearer`), kept in a keys file with one entry per integrator: name, hash of the key, per-key limits, allowed callback hosts. A submitter identity string supplied by the calling server is used only to apply the one-active-job rule; ReqBot does not verify or store it beyond the job. Keys are created and revoked with a `reqbot` command, and shown once.

## 4. Safety and abuse

- **The file:** the sealed reader and container wall, as for admin uploads. Strict hidden-text drop. Invisible-character scrub. The job runs one at a time, so a hostile file cannot crowd out others.
- **The output:** a checklist goes only to the caller that submitted it. Nothing is shared between submitters, so there is no cross-user poisoning and no per-customer separation to build.
- **Compute:** the real cost is the model work. The limits above cap it; every limit is a setting; a global switch turns the whole service off (the routes answer 503).
- **No document text in logs.** The usage record is: time, key name, submitter string, ticket, page count, state, seconds. Questions about content are not possible because nothing is retained.
- **Callbacks** are an outbound request to a customer-chosen host: allow-listed per key, no redirects followed, short timeout, no content in the body.
- Remaining risk, stated plainly: a determined sender can still spend the capacity of the one job slot with valid 100-page documents. The per-submitter limit and the front end's own sign-in are the controls; a customer front end must rate-limit its own users.

## 5. Build steps (each a small PR, tests first, docs in the same PR)

1. **Scratch area and the stateless run:** private working folder, pipeline run with indexing off and policy forced, checklist built from it, everything deleted, plus the startup sweep. Test that nothing remains and nothing reaches the library or index.
2. **Job kind and state:** `checklist` job kind in the job service, with `ready`/`expired` handling, one-time download, retention.
3. **Service keys:** keys file, `reqbot` command to create/revoke/list, bearer check, per-key limits.
4. **The interface:** the three routes, error codes and limits, API.md.
5. **Callbacks:** signing, allow-list, tests for redirects and timeouts.
6. **Gateway upload page** (outside this repository; thin).
7. **Docs and operator duties:** Operations (what a public service adds: key handling, capacity, the off switch), Deployment (scratch location, wall), Configuration (every new setting).

Stop-and-ask items touched: a new public-facing component and its keys file. No stored-record format or Qdrant change.

## 6. Tests that must pass before it is offered

A hostile PDF (hidden text, decompression bomb, encrypted, oversize) is refused with a plain reason and leaves nothing behind; a clean PDF returns a workbook that opens; after download or expiry the folder is empty; a second download and a wrong key's request both answer 404; the 6th waiting job gets 429; a second job from the same submitter gets 429; a crash mid-job leaves nothing after the sweep; the library's document count and the index are unchanged after a job.

## Open questions

- Which sign-in and key arrangement a customer's own site will want (until we see their contract, the above is a proposal).
- Whether callbacks are needed at all for the first customer.
- Where the capacity lives in production (the heavy work should run on the fast host, not the slow one).
