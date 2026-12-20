"""Unit tests for services/status_service.py's configured_models field (WP-25.6b).

configured_models reports which model ReqBot is actually configured to use per
role, distinct from ollama.models (what's merely installed on the server).
"""
import sys
from pathlib import Path
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from services import status_service


class _FakeResp:
    def __init__(self, json_data=None, status_code=200):
        self._json = json_data or {}
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"status {self.status_code}")

    def json(self):
        return self._json


def _fake_get(url, timeout=5):
    if "/api/tags" in url:
        return _FakeResp({"models": []})
    if "/collections" in url:
        return _FakeResp({"result": {"collections": []}})
    raise requests.RequestException(f"unexpected url in test: {url}")


def test_configured_models_passthrough(tmp_path):
    configured = {
        "extraction": "extract-model",
        "enrichment": "enrich-model",
        "rewrite": "rewrite-model",
        "synthesis": "synth-model",
    }
    with patch("requests.get", side_effect=_fake_get):
        result = status_service.check(
            "http://ollama:11434", "http://qdrant:6333", tmp_path, configured
        )
    assert result["configured_models"] == configured


def test_configured_models_defaults_to_empty_dict_when_omitted(tmp_path):
    with patch("requests.get", side_effect=_fake_get):
        result = status_service.check("http://ollama:11434", "http://qdrant:6333", tmp_path)
    assert result["configured_models"] == {}


def _run(root, doc, stamp, lines, mtime):
    """One extraction run of a document: a folder with its normalized file."""
    import os
    folder = root / f"{doc}_{stamp}"
    folder.mkdir(parents=True)
    path = folder / f"{doc}_requirements_normalized.jsonl"
    path.write_text("".join('{"requirement_id": "R%d"}\n' % i for i in range(lines)), encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


def test_status_counts_each_document_once_from_its_latest_run(tmp_path):
    """A re-extracted document leaves its older run on disk; the status must not count both, or it disagrees with the index and the document list."""
    _run(tmp_path, "afi17-101", "20261001_000000", 7, 1_000_000)
    newest = _run(tmp_path, "afi17-101", "20261201_000000", 5, 2_000_000)
    _run(tmp_path, "dafi36-2903", "20261201_000000", 3, 1_500_000)
    with patch("requests.get", side_effect=requests.ConnectionError("down")):
        result = status_service.check("http://ollama:11434", "http://qdrant:6333", tmp_path)
    entries = [(Path(d["path"]).parent.name, d["count"]) for d in result["processed_documents"]]
    assert entries == [("afi17-101_20261201_000000", 5), ("dafi36-2903_20261201_000000", 3)]   # two documents, one entry each, the newer run of the re-extracted one
    assert newest.exists()
    # and it agrees with the document list the API and the connector show
    from services import docs_service
    listing = docs_service.list_docs(tmp_path)
    assert (listing["total_docs"], listing["total_reqs"]) == (len(entries), sum(c for _, c in entries))
