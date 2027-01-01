"""Handing an earlier install's folders to the services that no longer run as the administrator (deploy/make_secrets.py)."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "deploy"))
import make_secrets  # noqa: E402


@pytest.fixture
def chowns(monkeypatch):
    """Record ownership changes instead of making them (a real one needs the administrator)."""
    seen = []
    monkeypatch.setattr(make_secrets.os, "chown", lambda path, uid, gid, **kw: seen.append((Path(path), uid, gid, kw.get("follow_symlinks", True))))
    return seen


def test_everything_changes_hands_children_first_and_links_are_not_followed(tmp_path, chowns):
    root = tmp_path / "storage"
    (root / "a" / "b").mkdir(parents=True)
    (root / "a" / "b" / "f").write_text("x")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("x")
    (root / "link").symlink_to(outside)
    assert make_secrets.hand_over(root, 10003, 10001) == 5
    paths = [c[0] for c in chowns]
    assert paths.index(root / "a" / "b" / "f") < paths.index(root / "a" / "b") < paths.index(root / "a") < paths.index(root)
    assert all(not follow for *_, follow in chowns) and not any(outside in p.parents or p == outside for p in paths)


def test_what_already_belongs_to_the_service_is_left_alone(tmp_path, chowns):
    (tmp_path / "f").write_text("x")
    assert make_secrets.hand_over(tmp_path, os.getuid(), os.getgid()) == 0 and chowns == []


def test_the_job_folder_is_emptied_rather_than_walked(tmp_path, chowns):
    spool = tmp_path / "wall"
    (spool / "incoming" / "job").mkdir(parents=True)
    (spool / "incoming" / "job" / "document.pdf").write_text("x")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    (spool / "run").symlink_to(outside)
    (spool / "runner.heartbeat").write_text("")
    (spool / "notes.txt").write_text("not ours")
    assert make_secrets.hand_over_spool(spool, 10002, 10001) is True
    assert [p.name for p in spool.iterdir()] == ["notes.txt"] and (outside / "keep").exists()
    assert [c[0] for c in chowns] == [spool] and spool.stat().st_mode & 0o777 == 0o750


def test_a_job_folder_already_handed_over_keeps_its_jobs(tmp_path, chowns):
    (tmp_path / "incoming").mkdir()
    assert make_secrets.hand_over_spool(tmp_path, os.getuid(), os.getgid()) is False
    assert (tmp_path / "incoming").is_dir() and chowns == []


def test_an_interrupted_clean_up_is_done_again(tmp_path, chowns, monkeypatch):
    (tmp_path / "incoming").mkdir()
    real = make_secrets.shutil.rmtree

    def fail(path):
        raise OSError("stopped")

    monkeypatch.setattr(make_secrets.shutil, "rmtree", fail)
    with pytest.raises(OSError):
        make_secrets.hand_over_spool(tmp_path, os.getuid() + 1, os.getgid())
    assert chowns == []                       # the folder has not changed hands, so the next start still sees it as the earlier runner's
    monkeypatch.setattr(make_secrets.shutil, "rmtree", real)
    assert make_secrets.hand_over_spool(tmp_path, os.getuid() + 1, os.getgid()) is True and not (tmp_path / "incoming").exists()
