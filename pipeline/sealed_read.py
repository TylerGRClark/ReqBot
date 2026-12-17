"""Reading a PDF in a separate, locked-down process (docs/HOSTILE_PDF_INTAKE_PLAN.md, step 2).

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
DEFAULT_TIMEOUT_SECONDS = 3600
DEFAULT_MAX_JSON_MB = 300
# Only what the interpreter and the already-downloaded models need. Nothing here is a secret. API keys, Qdrant/Ollama addresses and tokens never reach the child.
CHILD_ENV_KEEP = ("PATH", "LANG", "LC_ALL", "LD_LIBRARY_PATH", "HOME", "HF_HOME", "XDG_CACHE_HOME", "TORCH_HOME", "DOCLING_ARTIFACTS_PATH", "OMP_NUM_THREADS")
CHILD_ENV_FORCE = {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1"}


def enabled() -> bool:
    return os.environ.get(ENV_SWITCH, "").strip().lower() in ("1", "true", "yes", "on")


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
    """Run the reader child. The seam a container-based wall replaces."""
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
        try:
            r = _spawn(pdf, out_json, max_pages, timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"Docling conversion failed: the sealed reader ran longer than {int(timeout)} seconds and was stopped") from None
        if r.returncode != 0:
            tail = (r.stderr or "").strip().splitlines()[-1:] or [""]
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
    return doc, round(time.time() - t0, 1)


def _child_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Convert one PDF to a Docling document JSON (sealed child).")
    parser.add_argument("pdf", type=Path)
    parser.add_argument("out_json", type=Path)
    parser.add_argument("--max-pages", type=int, default=None)
    args = parser.parse_args(argv)
    from pipeline.section_parser import _run_docling_in_process
    doc, _seconds = _run_docling_in_process(args.pdf, args.max_pages)
    doc.save_as_json(args.out_json)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    sys.exit(_child_main(sys.argv[1:]))
