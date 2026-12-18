"""Docling's models, fetched for you (docs/DEPLOYMENT.md, "Reading PDFs from outside").

Docling needs its layout, table and OCR models (about 1.3 GB). The sealed reader and the container wall have no network, so the models must already be on disk before a PDF is read.
Nobody should have to remember that, so:

- The Docker image holds them (downloaded when the image is built; `DOCLING_ARTIFACTS_PATH` is already set inside it), and the container wall uses the image's copy.
- On any other install, `ensure()` downloads them once, the first time ReqBot starts (`reqbot serve`, or a job's `reqbot ingest`), into a per-Docling-version folder in the user's
  cache, and points `DOCLING_ARTIFACTS_PATH` at it. A folder the operator already chose (`DOCLING_ARTIFACTS_PATH`) is left alone.

The download runs here, in the trusted process that has a network; the sealed reader only ever reads the finished folder.
"""
from __future__ import annotations

import fcntl
import logging
import os
import shutil
from pathlib import Path

log = logging.getLogger("reqbot.docling_models")

ENV_PATH = "DOCLING_ARTIFACTS_PATH"
MARKER = ".reqbot-complete"


def default_dir() -> Path:
    from importlib.metadata import PackageNotFoundError, version
    try:
        v = version("docling")
    except PackageNotFoundError:
        v = "unknown"
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "reqbot" / f"docling-models-{v}"


def _download(dest: Path) -> None:
    from docling.utils.model_downloader import download_models
    download_models(output_dir=dest, progress=False)


def ensure() -> Path | None:
    """The folder holding Docling's models, downloading them first if this install does not have them yet. None when nothing is needed here (the container wall uses the
    models inside the image). Raises RuntimeError with a plain message when the download cannot be done."""
    from pipeline import wall_client
    if wall_client.enabled():
        return None
    chosen = os.environ.get(ENV_PATH, "").strip()
    if chosen:
        return Path(chosen)
    dest = default_dir()
    if (dest / MARKER).is_file():
        os.environ[ENV_PATH] = str(dest)
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest.parent / ".docling-models.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)   # a server and a job starting together download once
        if (dest / MARKER).is_file():
            os.environ[ENV_PATH] = str(dest)
            return dest
        # Every download holds this lock, so any staging folder still here belongs to an attempt that died (a restart, a cancelled job): about 1.3 GB each, never reused.
        for abandoned in dest.parent.glob(dest.name + ".part-*"):
            shutil.rmtree(abandoned, ignore_errors=True)
        part = dest.with_name(dest.name + f".part-{os.getpid()}")
        log.info("Downloading Docling's models (about 1.3 GB, one time) to %s", dest)
        try:
            _download(part)
            (part / MARKER).write_text("ok\n", encoding="utf-8")
            shutil.rmtree(dest, ignore_errors=True)   # an earlier attempt without the marker is not trusted
            os.replace(part, dest)
        except Exception as e:
            shutil.rmtree(part, ignore_errors=True)
            raise RuntimeError(
                f"Docling's models could not be downloaded ({type(e).__name__}). ReqBot needs a one-time download of about 1.3 GB. On a host without internet access, run "
                "`docling-tools models download -o <folder>` on a connected host, copy the folder over, and set DOCLING_ARTIFACTS_PATH=<folder>.") from e
    os.environ[ENV_PATH] = str(dest)
    log.info("Docling's models are ready in %s", dest)
    return dest
