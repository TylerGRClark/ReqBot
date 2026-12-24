"""The database key goes to the configured address and nowhere else."""
from types import SimpleNamespace

import pytest

from core import qdrant_access as qa
from services import job_service, setup_service, status_service


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(qa.config, "load", lambda: SimpleNamespace(qdrant_url="https://db.example:6333"))


def test_without_a_key_nothing_is_added(monkeypatch):
    monkeypatch.delenv(qa.KEY_ENV, raising=False)
    assert qa.auth("https://db.example:6333") == {} and qa.headers("https://db.example:6333") == {}


def test_the_key_goes_to_the_configured_address_only(monkeypatch):
    monkeypatch.setenv(qa.KEY_ENV, "s3cret")
    assert qa.auth("https://db.example:6333/") == {"api_key": "s3cret"}
    assert qa.headers("https://db.example:6333") == {"headers": {"api-key": "s3cret"}}
    assert qa.auth("https://elsewhere.example:6333") == {} and qa.headers("http://db.example:6333") == {}


def test_the_settings_check_and_job_preflight_send_it_without_following_redirects(monkeypatch):
    monkeypatch.setenv(qa.KEY_ENV, "s3cret")
    seen = []

    def get(url, **kw):
        seen.append(kw)
        return SimpleNamespace(status_code=200, json=lambda: {"result": {"collections": []}})

    monkeypatch.setattr(setup_service.requests, "get", get)
    monkeypatch.setattr(job_service.requests, "get", get)
    assert setup_service.test_qdrant("https://db.example:6333")[0]
    assert job_service.preflight({"qdrant_url": "https://db.example:6333"}) is None
    assert [(k["headers"], k["allow_redirects"]) for k in seen] == [({"api-key": "s3cret"}, False)] * 2


def test_status_presents_the_key(monkeypatch, tmp_path):
    monkeypatch.setenv(qa.KEY_ENV, "s3cret")
    seen = []

    def get(url, **kw):
        seen.append((url, kw.get("headers")))
        raise status_service.requests.RequestException()

    monkeypatch.setattr(status_service.requests, "get", get)
    status_service.check("http://ollama:11434", "https://db.example:6333", tmp_path)
    assert ("https://db.example:6333/collections", {"api-key": "s3cret"}) in seen


def test_every_place_that_connects_to_the_database_presents_the_key():
    """The first real three-machine run found connections made under another import name; this looks at every construction, whatever it is called."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    missed, found = [], 0
    for folder in ("api", "cli", "core", "mcp_server", "pipeline", "services"):
        for path in (root / folder).rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            names = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "qdrant_client" for a in n.names if a.name == "QdrantClient"}
            for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in names):
                found += 1
                if not any(k.arg is None and "qdrant_access.auth(" in ast.unparse(k.value) for k in call.keywords):
                    missed.append(f"{path.relative_to(root)}:{call.lineno}")
    assert found >= 8 and not missed, missed
