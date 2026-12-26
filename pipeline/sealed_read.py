"""Reading a PDF in a separate, locked-down process (docs/plans/HOSTILE_PDF_INTAKE_PLAN.md, step 2).

Docling opens the PDF; a crafted file can attack Docling or the libraries under it. With the switch on (`REQBOT_SEALED_READ=1`), Docling runs in a child process
that gets none of the app's environment, an empty working folder, no network access to model hubs, and resource limits, and the only thing that comes back is the
document as JSON in a folder the parent made. The parent loads that JSON through the document model's own validation, with a size cap. Everything after the read
(chunking, clause labeling, embedding, indexing) works on the loaded document and never touches the PDF.

This module is the *contract* (the JSON hand-off and the child's limits). The stronger wall (a container with no network and a read-only filesystem) is a later step
and plugs in by replacing `_spawn`. The switch is off by default and the in-process path is unchanged.

Child entry point: `python -m pipeline.sealed_read <pdf> <out.json> [--max-pages N]`.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger("reqbot.sealed_read")

ENV_SWITCH = "REQBOT_SEALED_READ"
ENV_TIMEOUT = "REQBOT_SEALED_READ_TIMEOUT_SECONDS"
ENV_MAX_JSON_MB = "REQBOT_SEALED_READ_MAX_JSON_MB"
ENV_MEMORY_MB = "REQBOT_SEALED_READ_MEMORY_MB"
ENV_HIDDEN_POLICY = "REQBOT_HIDDEN_TEXT"            # hold (default) | report | drop
ENV_HIDDEN_APPROVED = "REQBOT_HIDDEN_TEXT_APPROVED"  # the sha256 of the PDF an admin has seen the warning for and chosen to go ahead with
HELD_EXIT_CODE = 20                                  # the ingest command's exit code for "stopped for a person to decide"
HIDDEN_TEXT_FILE = "hidden_text.json"
MAX_HIDDEN_TEXT_JSON_BYTES = 2 * 1024 * 1024
MAX_HIDDEN_TEXT_FINDINGS = 5000
DEFAULT_TIMEOUT_SECONDS = 3600
DEFAULT_MAX_JSON_MB = 300
# Only what the interpreter and the already-downloaded models need. Nothing here is a secret. API keys, Qdrant/Ollama addresses and tokens never reach the child.
CHILD_ENV_KEEP = ("PATH", "LANG", "LC_ALL", "LD_LIBRARY_PATH", "HOME", "HF_HOME", "XDG_CACHE_HOME", "TORCH_HOME", "DOCLING_ARTIFACTS_PATH", "OMP_NUM_THREADS")
CHILD_ENV_FORCE = {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1"}


def enabled() -> bool:
    """The sealed reader is on if the switch says so, or if the container wall is configured (the wall is a stronger form of it)."""
    from pipeline import wall_client
    return os.environ.get(ENV_SWITCH, "").strip().lower() in ("1", "true", "yes", "on") or wall_client.enabled()


class HiddenTextHeld(RuntimeError):
    """A PDF with text a reader cannot see: stopped before anything is indexed. `held` is True when an admin may approve it, False when policy says drop."""

    def __init__(self, message: str, held: bool, sha256: str = ""):
        super().__init__(message)
        self.held = held
        self.sha256 = sha256  # the digest of the PDF that was read: an approval is only good for a file with this digest


def _snapshot(src: Path, dest: Path) -> str:
    """Copy the PDF to `dest` and return the digest of exactly the bytes copied ("" if it cannot be read: the read itself will then fail and say so). The reader is
    handed the copy, so the digest an approval names and the content that is read cannot differ, whatever happens to the original path meanwhile."""
    import hashlib
    h = hashlib.sha256()
    try:
        with open(src, "rb") as f, open(dest, "xb") as out:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
                out.write(block)
    except OSError:
        return ""
    return h.hexdigest()


def hidden_text_policy() -> str:
    value = os.environ.get(ENV_HIDDEN_POLICY, "").strip().lower()
    return value if value in ("hold", "report", "drop") else "hold"


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, ""))
        return value if value > 0 else default
    except ValueError:
        return default


def child_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in CHILD_ENV_KEEP if k in os.environ}
    env.update(CHILD_ENV_FORCE)
    return env


def _limits_prelude() -> str:
    # The reader stays in the caller's process group, so cancelling or stopping the ingest job (which signals that group) stops it too. As a backstop, the
    # kernel kills it if its parent dies for any other reason (Linux only; skipped elsewhere).
    lines = ["import resource",
             "try:\n    import ctypes\n    ctypes.CDLL(None).prctl(1, 9)   # PR_SET_PDEATHSIG, SIGKILL\nexcept Exception:\n    pass",
             "resource.setrlimit(resource.RLIMIT_CORE, (0, 0))",
             "resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 1024))"]
    mem = _env_int(ENV_MEMORY_MB, 0)
    if mem:   # off unless asked: Docling's model libraries map a lot of address space, so a tight cap here breaks it. The real memory wall is the container's.
        lines.append(f"resource.setrlimit(resource.RLIMIT_AS, ({mem} << 20, {mem} << 20))")
    return "\n".join(lines) + "\n"


def _spawn(pdf: Path, out_json: Path, max_pages: Optional[int], timeout: float) -> subprocess.CompletedProcess:
    """Run the reader: in the container wall if REQBOT_SEALED_WALL_DIR is set (pipeline/wall_client.py), otherwise as a local child process."""
    from pipeline import wall_client
    if wall_client.enabled():
        return wall_client.run(pdf, out_json, max_pages, timeout)
    return _spawn_local(pdf, out_json, max_pages, timeout)


def _spawn_local(pdf: Path, out_json: Path, max_pages: Optional[int], timeout: float) -> subprocess.CompletedProcess:
    """The reader as a separate local process (scrubbed environment, empty working folder)."""
    code = _limits_prelude() + "import sys\nfrom pipeline.sealed_read import _child_main\nsys.exit(_child_main(sys.argv[1:]))\n"
    args = [str(pdf), str(out_json)] + (["--max-pages", str(max_pages)] if max_pages else [])
    repo_root = str(Path(__file__).resolve().parent.parent)
    env = child_env()
    env["PYTHONPATH"] = repo_root   # so the child finds this package; the empty working folder holds nothing to import
    with tempfile.TemporaryDirectory(prefix="reqbot-sealed-cwd-") as cwd:
        return subprocess.run([sys.executable, "-c", code, *args], capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd)


def read_document(pdf_path: Path | str, max_pages: Optional[int] = None) -> tuple[Any, float]:
    """(DoclingDocument, seconds): the document from a sealed child's JSON. Raises RuntimeError on any failure, with no PDF content in the message."""
    pdf = Path(pdf_path).resolve()
    timeout = float(_env_int(ENV_TIMEOUT, DEFAULT_TIMEOUT_SECONDS))
    cap = _env_int(ENV_MAX_JSON_MB, DEFAULT_MAX_JSON_MB) * 1024 * 1024
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="reqbot-sealed-out-") as out_dir:
        out_json = Path(out_dir) / "document.json"
        snap_dir = Path(out_dir) / "input"
        snap_dir.mkdir()
        snap = snap_dir / "document.pdf"
        digest = _snapshot(pdf, snap)   # one private copy, hashed as it is copied; the reader reads the copy
        try:
            r = _spawn(snap if digest else pdf, out_json, max_pages, timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"Docling conversion failed: the sealed reader ran longer than {int(timeout)} seconds and was stopped") from None
        if r.returncode != 0:
            err = r.stderr or ""
            if "outgoing traffic has been disabled" in err or "artifacts_path" in err:
                raise RuntimeError("Docling conversion failed: the sealed reader has no network, and Docling's models are not on disk (the official Docker image includes them). Download them once with "
                                   "`docling-tools models download -o <folder>` and set DOCLING_ARTIFACTS_PATH=<folder> (see docs/CONFIGURATION.md).")
            tail = err.strip().splitlines()[-1:] or [""]
            raise RuntimeError(f"Docling conversion failed: the sealed reader exited with code {r.returncode}. {tail[0][:200]}")
        if not out_json.is_file():
            raise RuntimeError("Docling conversion failed: the sealed reader produced no document")
        size = out_json.stat().st_size
        if size > cap:
            raise RuntimeError(f"Docling conversion failed: the sealed reader's document is {size // (1024 * 1024)} MB, over the {cap // (1024 * 1024)} MB limit")
        try:
            from docling_core.types.doc import DoclingDocument
            doc = DoclingDocument.load_from_json(out_json)   # validated against the document model; a malformed file raises
        except Exception as e:
            raise RuntimeError(f"Docling conversion failed: the sealed reader's document did not validate ({type(e).__name__})") from e
        report = load_hidden_text_report(Path(out_dir) / HIDDEN_TEXT_FILE)
    if report is not None and report.findings:
        # The summary has no document text; reasons and pages are enough to look at the file.
        log.warning("Hidden text found in %s: %s", pdf.name, report.summary())
        policy = hidden_text_policy()
        approved = bool(digest) and os.environ.get(ENV_HIDDEN_APPROVED, "") == digest  # the approval names the exact file the admin was shown
        if policy == "drop":
            raise HiddenTextHeld(f"Rejected: {report.summary()} Policy is to reject files with hidden text.", held=False, sha256=digest)
        if policy == "hold" and not approved:
            raise HiddenTextHeld(f"Held for review: {report.summary()} An admin can approve or reject this file.", held=True, sha256=digest)
    return doc, round(time.time() - t0, 1)


def load_hidden_text_report(path: Path):
    """The hidden-text audit the sealed child wrote, checked field by field (it comes from the side that touched the PDF), or None if absent or unusable.
    Only counts cross the boundary: no document text."""
    from pipeline import hidden_text
    try:
        if not path.is_file() or path.stat().st_size > MAX_HIDDEN_TEXT_JSON_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "error" in data:
            if isinstance(data, dict):
                log.info("Hidden-text audit could not run (%s)", str(data.get("error"))[:60])
            return None
        pages, raw_findings = data["pages_checked"], data["findings"]
        if not isinstance(pages, int) or not isinstance(raw_findings, list):
            return None
        # More findings than the cap is never a reason to say nothing: keep the first ones and say there were more.
        report = hidden_text.HiddenTextReport(pages_checked=pages, truncated=bool(data.get("truncated")) or len(raw_findings) > MAX_HIDDEN_TEXT_FINDINGS)
        for f in raw_findings[:MAX_HIDDEN_TEXT_FINDINGS]:
            page, reason, chars = f["page"], f["reason"], f["characters"]
            if not (isinstance(page, int) and isinstance(chars, int) and reason in hidden_text.REASONS and page >= 1 and chars >= 0):
                return None
            report.findings.append(hidden_text.Finding(page=page, reason=reason, characters=chars))
        return report
    except (OSError, ValueError, KeyError, TypeError):
        return None


FRAME_MAGIC = b"REQBOT-WALL-1\n"        # must match deploy/wall_runner.py (a test checks)


def _write_frame(out, files: list[tuple[str, Path]]) -> None:
    """The container wall's output stream: the magic line, a one-line JSON header naming each file and its size, then those bytes in order. Nothing is written to disk
    outside the container: the runner reads this from the pipe with a hard byte cap."""
    header = json.dumps({"files": [{"name": name, "size": path.stat().st_size} for name, path in files]}).encode("utf-8") + b"\n"
    out.write(FRAME_MAGIC + header)
    for _name, path in files:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
    out.flush()


def _pages_only(pdf: Path) -> int:
    """Count a PDF's pages inside the container and stream {"pages": N} as the frame's only file. Opens the PDF with PDFium and nothing else."""
    import pypdfium2
    stream = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    document = pypdfium2.PdfDocument(str(pdf))
    try:
        count = len(document)
    finally:
        document.close()
    with tempfile.TemporaryDirectory(prefix="reqbot-pages-") as scratch:
        out = Path(scratch) / "pages.json"
        out.write_text(json.dumps({"pages": count}), encoding="utf-8")
        _write_frame(stream, [("pages.json", out)])
    return 0


def _child_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Convert one PDF to a Docling document JSON (sealed child).")
    parser.add_argument("pdf", type=Path)
    parser.add_argument("out_json", help="where to write the document, or - to stream it (and the hidden-text report) on standard output for the container wall")
    parser.add_argument("--max-pages", type=int, default=None)
    parser.add_argument("--pages-only", action="store_true", help="only count the pages and stream that (the upload check); no Docling")
    args = parser.parse_args(argv)
    if args.pages_only:
        return _pages_only(args.pdf)
    stream = None
    if args.out_json == "-":
        stream = os.fdopen(os.dup(1), "wb")
        os.dup2(2, 1)                                    # anything a library prints to standard output goes to the error stream, so the real stream stays clean
    from pipeline.section_parser import _run_docling_in_process
    with tempfile.TemporaryDirectory(prefix="reqbot-sealed-") as scratch:
        out_json = Path(scratch) / "document.json" if stream else Path(args.out_json)
        doc, _seconds = _run_docling_in_process(args.pdf, args.max_pages)
        doc.save_as_json(out_json)
        # Report-only audit for text a reader cannot see, in the same sealed process. Nothing in it, including writing the result, may fail the read.
        hidden_path = out_json.with_name(HIDDEN_TEXT_FILE)
        try:
            from pipeline import hidden_text
            rep = hidden_text.audit_pdf(args.pdf, args.max_pages).aggregated()
            payload = {"pages_checked": rep.pages_checked, "findings": [{"page": f.page, "reason": f.reason, "characters": f.characters} for f in rep.findings]}
        except Exception as e:
            payload = {"error": type(e).__name__}
        try:
            hidden_path.write_text(json.dumps(payload), encoding="utf-8")
        except Exception as e:
            print(f"hidden-text report not written ({type(e).__name__})", file=sys.stderr)
        if stream:
            _write_frame(stream, [("document.json", out_json)] + ([("hidden_text.json", hidden_path)] if hidden_path.exists() else []))
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    sys.exit(_child_main(sys.argv[1:]))
