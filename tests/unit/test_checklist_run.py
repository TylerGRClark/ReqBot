"""The stateless checklist run and its scratch space (docs/PUBLIC_CHECKLIST_PLAN.md, step 1): a PDF in, a workbook out, nothing else kept."""
import os
import shutil
import stat
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from cli.reqbot import cmd_checklist_run
from core import scratch
from pipeline import sealed_read

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "sample_normalized_reqs.jsonl"


def _args(pdf, job):
    return SimpleNamespace(pdf=str(pdf), job_dir=str(job), profile="cybersecurity", extraction_model="m", ollama_url="http://o:1")


def _fake_run(seen=None):
    def run(pdf, out_dir, **kwargs):
        if seen is not None:
            seen["policy"] = os.environ.get(sealed_read.ENV_HIDDEN_POLICY)
            seen["approved"] = os.environ.get(sealed_read.ENV_HIDDEN_APPROVED)
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        target = out / "SYNTH_requirements_normalized.jsonl"
        shutil.copy(FIXTURE, target)
        (out / "SYNTH_chunks.jsonl").write_text("{}\n")
        return str(target)
    return run


@pytest.fixture
def job(tmp_path):
    root = tmp_path / "scratch"
    d = scratch.make_job_dir(root)
    pdf = d / "upload.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    return d, pdf


def _listing(path):
    return sorted(str(p.relative_to(path)) for p in path.rglob("*"))


def test_a_good_pdf_leaves_only_the_workbook_and_touches_nothing_else(tmp_path, job, monkeypatch):
    d, pdf = job
    monkeypatch.setenv(sealed_read.ENV_HIDDEN_APPROVED, "a" * 64)
    seen = {}
    outside_before = _listing(tmp_path / "outside") if (tmp_path / "outside").exists() else []
    with patch("pipeline.run_pipeline.run", side_effect=_fake_run(seen)), patch("pipeline.embed_and_index.run") as index, patch("pipeline.embed_context_index.run") as ctx:
        rc = cmd_checklist_run(_args(pdf, d))
    assert rc == 0
    index.assert_not_called()
    ctx.assert_not_called()                                   # nothing is indexed
    assert _listing(d) == ["result.xlsx"]                     # the PDF, the run folder and every working file are gone
    assert seen["policy"] == "drop" and seen["approved"] is None   # hidden text is refused, and no stray approval can release it
    assert (d / "result.xlsx").read_bytes()[:2] == b"PK"      # a real workbook
    assert outside_before == []


def test_a_file_with_hidden_text_is_refused_with_a_plain_reason_and_leaves_nothing(job):
    d, pdf = job
    held = sealed_read.HiddenTextHeld("Rejected: This PDF contains text a reader cannot see: white on white (40 characters; page 3).", held=False)
    with patch("pipeline.run_pipeline.run", side_effect=held):
        assert cmd_checklist_run(_args(pdf, d)) == 1
    assert _listing(d) == ["reason.txt"]
    assert "cannot see" in (d / "reason.txt").read_text()


def test_any_other_failure_gives_a_generic_reason_and_never_the_message(job, caplog):
    d, pdf = job
    with patch("pipeline.run_pipeline.run", side_effect=RuntimeError("Docling failed on: SECRET-DOCUMENT-TEXT")), caplog.at_level("DEBUG"):
        assert cmd_checklist_run(_args(pdf, d)) == 1
    assert _listing(d) == ["reason.txt"]
    assert "SECRET" not in (d / "reason.txt").read_text() and "SECRET" not in caplog.text
    assert "could not be turned into a checklist" in (d / "reason.txt").read_text()


def test_a_pdf_outside_the_job_folder_is_never_deleted(tmp_path, job):
    d, _ = job
    other = tmp_path / "elsewhere.pdf"
    other.write_bytes(b"%PDF-1.4")
    with patch("pipeline.run_pipeline.run", side_effect=_fake_run()):
        assert cmd_checklist_run(_args(other, d)) == 0
    assert other.is_file()


def test_a_missing_job_folder_is_an_error_and_creates_nothing(tmp_path):
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    assert cmd_checklist_run(_args(pdf, tmp_path / "nope")) == 2
    assert not (tmp_path / "nope").exists()


# -- scratch space ---------------------------------------------------------------------------------------------

def test_job_folders_are_owner_only_unique_and_unguessable(tmp_path):
    root = tmp_path / "s"
    a, b = scratch.make_job_dir(root), scratch.make_job_dir(root)
    assert a != b and a.parent == root and len(a.name) >= 36
    assert stat.S_IMODE(root.stat().st_mode) == 0o700 and stat.S_IMODE(a.stat().st_mode) == 0o700


def test_wipe_removes_a_folder_and_a_link_but_never_follows_the_link(tmp_path):
    keep = tmp_path / "keep"
    keep.mkdir()
    (keep / "f").write_text("x")
    d = tmp_path / "d"
    d.mkdir()
    (d / "link").symlink_to(keep)
    assert scratch.wipe(d) and not d.exists()
    assert (keep / "f").read_text() == "x"
    assert scratch.wipe(tmp_path / "never-existed")


def test_sweep_removes_old_entries_keeps_fresh_ones_and_never_follows_links(tmp_path, monkeypatch):
    root = tmp_path / "s"
    old, fresh = scratch.make_job_dir(root), scratch.make_job_dir(root)
    (old / "result.xlsx").write_bytes(b"x")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious").write_text("keep")
    (old / "link").symlink_to(outside)
    then = time.time() - 7200
    for p in (old / "result.xlsx", old / "link", old):
        os.utime(p, (then, then), follow_symlinks=False)
    assert scratch.sweep(root) == 1
    assert not old.exists() and fresh.exists() and (outside / "precious").read_text() == "keep"
    assert scratch.sweep(tmp_path / "no-such-root") == 0


def test_the_result_time_and_the_root_are_settings(tmp_path, monkeypatch):
    monkeypatch.delenv(scratch.ENV_RESULT_SECONDS, raising=False)
    assert scratch.result_seconds() == 3600
    for bad in ("", "x", "0", "-5"):
        monkeypatch.setenv(scratch.ENV_RESULT_SECONDS, bad)
        assert scratch.result_seconds() == 3600
    monkeypatch.setenv(scratch.ENV_RESULT_SECONDS, "90")
    assert scratch.result_seconds() == 90
    monkeypatch.delenv(scratch.ENV_DIR, raising=False)
    assert scratch.root(tmp_path) == tmp_path / ".checklist-scratch"
    monkeypatch.setenv(scratch.ENV_DIR, str(tmp_path / "x"))
    assert scratch.root(tmp_path) == tmp_path / "x"
