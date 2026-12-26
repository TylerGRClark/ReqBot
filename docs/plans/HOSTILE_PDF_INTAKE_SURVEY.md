# Hostile PDF intake: step 1 survey (read-only findings)

*2026-12-17. Step 1 of [HOSTILE_PDF_INTAKE_PLAN.md](HOSTILE_PDF_INTAKE_PLAN.md). Nothing in the product was changed to produce this. Checked against `main` at 86cd022 on the development host.*

## 1. Every place a PDF is opened or parsed

| Where | What it does | Sealed in the plan? |
|---|---|---|
| `services/intake_service.py` `page_count()` (called by `UploadWriter.finish()` and `check_pdf_file()`) | Opens the PDF with PDFium in a child process with memory/CPU limits only; inherits the app's environment, files and network. Runs before any job exists. | **No today.** Move into the sealed worker (step 2). |
| `pipeline/section_parser.py` `_run_docling()` | Docling `DocumentConverter.convert()`; returns a live `DoclingDocument` object | Yes: this is the sealed worker's main job |
| `pipeline/reference_labels.py` `add_references()` | Takes the PDF path and reads the PDF again (document-style references, run after ingest or as a repair) | Must also be sealed: same worker, different entry |
| `pipeline/chunk_text.py`, `pipeline/section_parser.py` command-line entry points | Developer-run, open the PDF | Same code path; covered once the library function is sealed |
| `eval/*` scripts (`docling_spike.py` and others) | Developer experiments, not in the product | Out of scope; note in docs that they must not be pointed at customer files |

Not found: any PDF page rendering in `api/`, `services/`, `mcp_server/` or `cli/`; no PDF.js or similar in the frontend; no other PDF library in product code (pdfminer, PyMuPDF, pdfplumber and pypdf are not imported by product code).

## 2. What the pipeline needs back from the PDF

Step A (Docling read) and Step B (chunking) run **in one process** and share a live `DoclingDocument` object (`pipeline/run_pipeline.py`, "ancestry_result is passed in-process"). After Step B nothing reads the PDF again except `add_references`.

**Consequence for the design:** the seal boundary falls cleanly after Step A. The sealed worker runs Docling and writes the document as JSON (docling-core can save and reload its document model as JSON); the trusted side loads it with schema validation and continues with Step B onward. This replaces the in-process hand-off. Step 2 must prove the reloaded document gives byte-identical chunks to today's on the library.

## 3. What the host offers

- Bare-metal Linux host (no virtualization layer), kernel 6.8, `/dev/kvm` present (a Firecracker-style option exists but is not needed for v1).
- Docker is installed and running. `bubblewrap` works for this user (a network-less, PID-separated process started and exited cleanly), so lightweight sealing without a daemon is possible.
- Docling is **not** installed on the host's Python; the product runs from the `reqbot:latest` image, which installs Docling at the pinned version 2.94.0.

## 4. Findings that change the plan

1. **The app container cannot safely start the sealed worker itself.** Starting a sibling container needs the Docker socket, which is root-equivalent on the host and would defeat the purpose. Options: (a) a small host-side runner service that watches a queue folder and starts the sealed container, with the app only writing the file and reading the result; (b) `bubblewrap` inside the existing container (needs user namespaces enabled in the container; test before choosing). Recommendation: (a). Decision needed before step 2.
2. **No-network worker needs its models baked in.** Docling downloads layout and table models on first use. A sealed worker with no network must have them in the image. Add a build step and a check; this is also a patch-cadence item.
3. **Today's pipeline runs with the app's whole environment.** The live web container runs as root with host networking and read-only mounts of the processed library and the config directory. A parser exploit in an ingest job would land there. Container-level hardening of the main app (non-root, no host networking where possible) is worth its own small change.
4. **Qdrant has no API key.** It listens only on `127.0.0.1` (6333/6334) in its own container, version 1.17.1, and answers requests without credentials. Fine for a single-host setup today; required before any multi-user exposure. Changing this alters how the app connects: stop-and-ask.
5. **A public-facing container already exists** (`reqbot-public` behind a Cloudflare tunnel). It has one mount and runs as a non-root user behind a small gateway; it does not take uploads. The hostile-upload path must stay separate from it. Note for the sysadmin docs: the tunnel's credential is visible to anyone who can run `docker inspect` on this host; rotate it if that is a concern.
6. **`add_references` needs the same seal** as ingest, or it reintroduces the exposure.

## 5. Stop-and-ask items now concrete

- A new always-running host-side runner service (new component, sysadmin duty).
- A customer identifier and trust marker on stored records (record-format change), and the Qdrant payload fields that go with it.
- Qdrant API key and strict-mode limits (changes how the app connects; may require a restart).
- A separate collection for customer uploads (index behavior change).

## 6. Proposed order from here (small PRs)

1. This survey (docs only).
2. Move the page-count/open check behind a single function that runs in a separate, resource-limited process with a scrubbed environment (no secrets, no network where the host allows it). Interface for the later sealed worker. Tests that the web process no longer imports PDFium.
3. Sealed-worker contract: the JSON hand-off between Step A and Step B, with a byte-identical comparison test on small public fixtures. Behind a switch, off by default.
4. Hidden-text check, report-only (needs the library run; asks the owner to review hits).
5. Text scrub.
6. Adversarial test set (bomb, encrypted, fake header, oversize, hidden text, invisible characters).
7. The items in section 5 above, each asked first.
8. Docs cleanup, including the sysadmin runbook.
