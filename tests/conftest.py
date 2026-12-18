"""Shared pytest configuration and fixtures.

sys.path injection: adds repo root so `from services.foo import ...` works
without an installed package. Tech debt — permanent fix is `pip install -e .`.
"""
import sys
from pathlib import Path

# Repo root onto sys.path so package imports resolve without installation.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _never_download_docling_models(monkeypatch, tmp_path_factory):
    """A test must never start the 1.3 GB model download that `reqbot ingest` and `reqbot serve` do on a fresh install (pipeline/docling_models.py)."""
    monkeypatch.setenv("DOCLING_ARTIFACTS_PATH", str(tmp_path_factory.getbasetemp() / "no-models"))
