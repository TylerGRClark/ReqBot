"""Saving access codes and keys keeps the file readable by the server, whoever runs the command."""
import json
import os
import stat

import pytest

from core import private_file


@pytest.fixture
def as_root(monkeypatch):
    """Pretend to be root and record the ownership changes (a real one needs root)."""
    calls = []
    monkeypatch.setattr(private_file.os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(private_file.os, "fchown", lambda fd, uid, gid: calls.append((uid, gid)), raising=False)
    return calls


def test_the_file_is_owner_only_and_no_temporary_file_is_left(tmp_path):
    path = tmp_path / "codes.json"
    private_file.write_private_json(path, {"codes": []})
    assert json.loads(path.read_text(encoding="utf-8")) == {"codes": []}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert os.listdir(tmp_path) == ["codes.json"]


def test_root_saving_hands_the_file_back_to_its_owner(tmp_path, as_root):
    private_file.write_private_json(tmp_path / "codes.json", {})
    info = tmp_path.stat()
    assert as_root == [(info.st_uid, info.st_gid)]


def test_a_failed_handover_leaves_the_old_file(tmp_path, monkeypatch, as_root):
    path = tmp_path / "codes.json"
    path.write_text('{"old": true}', encoding="utf-8")

    def refuse(fd, uid, gid):
        raise PermissionError("not allowed")

    monkeypatch.setattr(private_file.os, "fchown", refuse, raising=False)
    with pytest.raises(PermissionError):
        private_file.write_private_json(path, {"new": True})
    assert path.read_text(encoding="utf-8") == '{"old": true}'
    assert os.listdir(tmp_path) == ["codes.json"]
