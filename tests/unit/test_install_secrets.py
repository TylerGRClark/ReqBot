"""Each install gets its own database key and connector code (deploy/make_secrets.py), and each is used only where it belongs."""
import importlib.util
import os
import stat
from pathlib import Path

import pytest

from core import mcp_codes, qdrant_access

ROOT = Path(__file__).resolve().parent.parent.parent
spec = importlib.util.spec_from_file_location("make_secrets", ROOT / "deploy" / "make_secrets.py")
make_secrets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(make_secrets)


def test_a_secret_is_made_once_readable_and_different_every_time(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    assert make_secrets.make(first) and make_secrets.make(second)
    value = first.read_text()
    assert len(value) == 64 and value != second.read_text()
    assert stat.S_IMODE(first.stat().st_mode) == 0o440
    assert make_secrets.make(first) is False and first.read_text() == value


def test_an_empty_file_left_by_a_broken_start_is_replaced(tmp_path):
    target = tmp_path / "key"
    target.write_text("")
    assert make_secrets.make(target) and len(target.read_text()) == 64


def test_nobody_outside_the_readers_group_can_open_a_secret_or_its_folder(tmp_path):
    folder = tmp_path / "volume"
    folder.mkdir(mode=0o755)
    target = folder / "key"
    target.write_text("k" * 64)
    target.chmod(0o444)      # as an earlier version left it
    make_secrets.restrict(folder, 0o750, os.getgid())
    assert make_secrets.make(target) is False
    make_secrets.restrict(target, 0o440, os.getgid())
    assert stat.S_IMODE(folder.stat().st_mode) == 0o750 and stat.S_IMODE(target.stat().st_mode) == 0o440


def test_the_compose_file_lets_each_reader_in():
    text = (ROOT / "docker-compose.example.yml").read_text(encoding="utf-8")
    assert f'group_add: ["{make_secrets.READERS}"]' in text
    assert f"--uid {make_secrets.READERS} --user-group" in (ROOT / "Dockerfile").read_text(encoding="utf-8")


@pytest.fixture
def database(monkeypatch, tmp_path):
    key = tmp_path / "key"
    key.write_text("generated-key")
    monkeypatch.delenv(qdrant_access.KEY_ENV, raising=False)
    monkeypatch.setenv(qdrant_access.KEY_FILE_ENV, str(key))

    def configured(url):
        monkeypatch.setattr(qdrant_access.config, "load", lambda: type("C", (), {"qdrant_url": url})())
        return qdrant_access.auth(url)
    return configured


def test_the_generated_key_goes_to_the_bundled_database_only(database):
    assert database("http://qdrant:6333") == {"api_key": "generated-key"}
    assert database("https://db.example.com:6333") == {}
    assert database("http://qdrant.example.com:6333") == {}


def test_a_key_the_owner_sets_wins(database, monkeypatch):
    monkeypatch.setenv(qdrant_access.KEY_ENV, "mine")
    assert database("http://qdrant:6333") == {"api_key": "mine"}


def test_the_generated_connector_code_is_accepted_unless_the_owner_sets_one(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_codes, "CODES_PATH", tmp_path / "none.json")
    path = tmp_path / "code"
    path.write_text("g" * 64)
    monkeypatch.setenv(mcp_codes.ENV_CODE_FILE, f"connect-front={path}")
    monkeypatch.setenv(mcp_codes.ENV_CODES, "connect-front=")
    assert mcp_codes.verify("g" * 64) == "connect-front" and mcp_codes.rejected_from_environment() == []
    monkeypatch.setenv(mcp_codes.ENV_CODES, "connect-front=" + "o" * 30)
    assert mcp_codes.verify("o" * 30) == "connect-front" and mcp_codes.verify("g" * 64) is None
