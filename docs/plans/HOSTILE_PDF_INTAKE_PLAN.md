# Hostile PDF intake: build plan

*2026-12-17. Source: the owner's research report "Securing Untrusted PDF Ingestion for Text Extraction and Qdrant Vector Pipelines" (23 pages; read in full). **Status, 2026-12-18:** the sealed reader, container wall, hidden-text check (changed to hold-and-approve, below), invisible-character scrub and adversarial tests are built and merged; the finished behavior is described in [Architecture](../ARCHITECTURE.md#files-from-outside), [Deployment](../DEPLOYMENT.md#reading-pdfs-from-outside) and [Operations](../OPERATIONS.md#files-from-outside-what-you-own). **Not built:** customer accounts, per-customer tagging and a separate collection for uploads (parked: they need authentication and authorization, a project of its own), a Qdrant API key and quotas, a signed runner image. The text below is the original design and is kept for the reasoning. Treat the research's CVE numbers and prices as unverified until checked; the design logic stands without them.*

## Decisions already made (project owner, 2026-12-17)

1. **One path for every file.** No "is this file suspicious" router. Rejected: pixel-flatten + OCR for any file (loses exact wording; text fidelity is not negotiable) and the hybrid two-track router (a judging layer he does not want).
2. **Full-strength extraction.** Docling runs as it does today, inside the sealed worker. No quality trade for safety.
3. **Light resources.** No new virtual machine per file. One sealed worker, one file at a time, wiped after each.
4. **A simple hidden-text check is wanted** (no model). If a file has hidden text, the document is **dropped with a plain error message** saying why, shown to admins and, where relevant, to the uploader. *(Changed 2026-12-18: by default the file is instead held for an admin to approve or leave rejected, because honest scans, watermarks and forms can trip the check; 3 of the 97 library PDFs did. A strict setting still drops outright.)*
5. **Sysadmin workload must be understood and documented** (see section 7). Documentation is updated with the change, plus a closing cleanup pass.

## 1. Where things stand today (checked in code)

- Only admins upload; there is no end-user upload (`services/intake_service.py`, `api/routes/intake.py`, all admin-only). Internet customers uploading is the new thing.
- Already in place: plain file name, `%PDF-` at the start, size cap (100 MB), page cap (1,500), page count read in a memory/CPU-limited child process.
- **A second exposed parser, found in review (Codex, P1):** the page count is read with PDFium in `services/intake_service.py` (`page_count()`, called from `UploadWriter.finish()` on upload and `check_pdf_file()` on inbox import) *before* any job is queued. That child process has only memory/CPU limits and inherits the app's environment, files and network. Sealing Docling alone would leave this door open.
- Docling and the rest of the pipeline run as the web job worker's child process **with the app's full environment** (config, Ollama/Qdrant addresses, any keys). That is the gap: a parser exploit today lands next to everything.
- Qdrant is local (127.0.0.1:6333). Whether it has an API key is unverified; check in step 1.

## 2. Design: the sealed worker

Split reading from everything else.

- **Sealed side (untrusted PDF touches only this):** a container (or small VM if the host allows) running Docling, with no network, read-only filesystem, small temp space with no execute, all capabilities dropped, non-root, memory/CPU/process caps, a hard kill timer, and no keys or config. The PDF goes in; only the structured result comes out.
- **Every PDF parser is inside the seal, with no exceptions:** the page-count/open check moves into the sealed worker too. Only byte-level checks stay outside (name, `%PDF-` at byte 0, size cap while streaming), because they never interpret PDF structure. The upload/inbox step stores the file untouched; the sealed worker's first act is to open it, count pages, and report back (page cap and "does it open" enforced from that report, as a job failure with a plain message). The screen that shows page count after upload waits for that report.
- **Trusted side (everything after):** chunking, clause labeling, embedding, Qdrant, model calls. Never sees the PDF bytes.
- **What crosses the boundary:** Docling's structured document (JSON: text, headings, tables, page numbers) with a size cap, parsed by plain JSON code and schema-checked. Not a pickle, not a binary. If the JSON is malformed or over the cap, the job fails.
- **Reuse, don't reinvent:** the job queue already launches the pipeline as a child process (`services/job_service.py`). The sealed step becomes the first stage of that job; later stages are unchanged.
- **Built (container wall):** a standalone host-side runner (`deploy/wall_runner.py`) starts one sealed container per PDF; the app talks to it only through a spool folder (`pipeline/wall_client.py`, `REQBOT_SEALED_WALL_DIR`). Owner decision 2026-12-17: an always-on runner (idle cost a few megabytes) with a setting to turn the wall off, on in the enterprise setup.
- **Open question (step 1 answers it):** does the current pipeline need the PDF again after reading (page images for the source-page viewer, add-references)? If so, the sealed worker also returns page images as plain pixel data, or the viewer renders from the stored PDF in a second sealed call. Must be settled before building.
- **Why a container is acceptable but not ideal:** the research says plain containers share the host kernel and have had escapes. Host kernel patching is the mitigation, and a KVM-based option (Firecracker/Kata) or running the worker on a separate small machine is the upgrade path. Decision for the owner at step 1 (see section 8).

## 3. Hidden-text check (no model)

Runs inside the sealed worker on the PDF's own page content, before the PDF is discarded. Drop the document if any text is:
- invisible by render mode (mode 3), except a page that is entirely a scan with an OCR text layer;
- white (or the page color) on the page, or fully transparent;
- tiny (under about 2 pt effective size);
- placed outside the visible page area;
- hidden behind another object (later, if cheap).

**Built (report-only):** `pipeline/hidden_text.py`, with `python -m pipeline.hidden_text file.pdf ...` to run it on any PDF; nothing in ingest calls it yet. The original library PDFs are not on the development host, so tuning against all 120 documents needs the owner to run the tool where the PDFs are (or copy a sample over); until then it is verified on hand-built PDFs, one per trick. Result is a reason code plus a plain sentence, for example: "Page 14 contains text that is invisible to a reader (white on white), 212 characters." Stored on the job; shown in the admin screen and, for customer uploads, a short customer-safe version. **Risk to test first:** legitimate documents may trip it (OCR layers, watermarks, form fields). Run it over all 120 library documents before turning drop-on-detect on; a document that trips needs a human decision, not a silent drop. Start in "report only" mode, then switch to "drop".

## 4. Text scrub (trusted side, always on, no judgment)

Before chunking, remove characters a reader cannot see: Unicode "tag" characters (invisible ASCII), bidirectional overrides and isolates, direction marks, zero-width space, word joiner, byte-order mark inside text, and control characters other than tab, newline and carriage return. **Decision (replaces the research's NFKC step):** no Unicode compatibility normalization, because it rewrites visible text (a trademark sign becomes "TM", a superscript two becomes "2") and a quote would stop matching the source page. Soft hyphens and zero-width joiners/non-joiners are kept. Built as `core/text_scrub.py` (step 4); the scrub happens before extraction, so the root-text rule still holds.

## 5. Treat document text as data

- Model calls that read document text get no tools and no network, and the prompt marks document text as quoted data. Output is checked by code (the clause labeler already requires exact label IDs and checks quotes against the text).
- Customer uploads go into a **separate collection** from the curated library, never mixed, so five crafted passages cannot skew everyone's search. Per-customer separation by a server-side filter, never by trusting the caller.
- Every stored record carries: document id, customer id, file hash, ingest time, and the intake route. One filtered delete removes a whole document. Retention: set an expiry for untrusted uploads.
- Qdrant: confirm it is bound to the local address only and set an API key; set write/size limits so a flood cannot fill it. Details in the research, Stage 5.

## 6. Build steps (each its own small PR, tests first)

1. **Read-only survey (no code change):** a complete inventory of every place a PDF is opened or rendered anywhere (CLI, API, jobs, source-page viewer, MCP, scripts), not only Docling; the page-count check is already one known case; map exactly what Docling needs and returns, what later steps re-read from the PDF, the Qdrant auth state, and host kernel/container versions. Settle the open question in section 2. Report to the owner.
2. **Sealed worker, behind a switch, off by default:** includes moving the page-count/open check out of `intake_service.py` into the sealed worker, and a test proving no PDF parser (PDFium, Docling, any other) is imported or run in the web/API process or the job parent; run Docling in the container, return the JSON, compare output byte-for-byte against today's on the library's PDFs (must be identical or explained). Speed measured and reported.
3. **Hidden-text check, report-only:** run over the whole library, review every hit with the owner, tune, then enable drop-with-message.
4. **Text scrub** with a before/after diff on the library (expect near-zero changes).
5. **Collection separation and tenant tagging, Qdrant hardening.**
6. **Adversarial test set** the research recommends: a decompression bomb, an encrypted PDF, a file with a fake extension or image header, an oversize upload, a PDF with hidden white text and invisible characters, and a cross-customer search leak test. All must fail safely (clean error, no crash, no leftover files, no leak).
7. **Make it the default and update docs (section 7).**

Stop-and-ask items touched: a new component (the sealed worker), a JSONL/record field addition (customer id, trust tier), and Qdrant payload changes. Each needs the owner's approval at its step.

## 7. What this adds to the sysadmin workload (and documentation)

Expected new duties, to be confirmed in step 1 and written up as we go:
- **Patching:** host kernel, container runtime, and the sealed worker image (rebuild when Docling or its libraries get a security fix). Cadence to be set.
- **Watching:** an alert when the sealed worker is killed for time or memory, when a file is dropped for hidden text, and when disk or Qdrant limits are near.
- **Reviewing drops:** someone looks at dropped-document messages and decides on appeals.
- **Secrets:** Qdrant API key rotation; confirm the sealed worker holds none.
- **Capacity:** one file at a time means a queue; how long customers wait; when to add a second worker.
- **Backups and retention:** uploads expire; what is kept for forensics and for how long.
- **Incident steps:** what to do if the sealed worker misbehaves (stop it, wipe it, delete a document by id).

**Documentation rule:** every PR in section 6 updates the matching docs in the same PR (OPERATIONS, DEPLOYMENT, CONFIGURATION, ARCHITECTURE, API for new error codes, GETTING_STARTED if setup changes), with a short "what this adds for the sysadmin" note.

**Closing documentation cleanup (final step, after step 7):** a dedicated pass that
1. reads every doc against the final behavior and fixes drift;
2. adds one new runbook page, "Running ReqBot for untrusted uploads", listing every duty above with how often, how to check, and what to do when it fails;
3. adds the new settings and error codes to CONFIGURATION and API;
4. updates the diagrams and the repo's architecture pages;
5. refreshes the project state notes and the host facts in the onboarding docs;
6. gives the owner a one-page "what you now own" summary for sign-off before launch.

## 8. Decisions for the owner, one at a time as we reach them

- Container only, or add a stronger VM-style wall (or a separate small machine) for the sealed worker?
- Hidden-text drop: drop the whole document, or only when more than a small amount of hidden text? (Start: report-only, then ask.)
- Who sees the drop reason: admins only, or the uploader too?
- Retention period for untrusted uploads.
