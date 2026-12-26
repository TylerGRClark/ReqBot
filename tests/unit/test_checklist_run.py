"""The stateless checklist run and its scratch space (docs/plans/PUBLIC_CHECKLIST_PLAN.md, step 1): a PDF in, a workbook out, nothing else kept."""
import json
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


@pytest.fixture(autouse=True)
def _sealed_off_by_default(monkeypatch):
    monkeypatch.delenv(sealed_read.ENV_SWITCH, raising=False)
    monkeypatch.delenv("REQBOT_SEALED_WALL_DIR", raising=False)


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


def test_the_sealed_reader_is_switched_on_for_the_run_even_when_the_install_has_it_off(job):
    d, pdf = job
    seen = {}

    def run(*a, **k):
        seen["enabled"] = sealed_read.enabled()
        return _fake_run()(*a, **k)

    with patch("pipeline.run_pipeline.run", side_effect=run):
        assert cmd_checklist_run(_args(pdf, job[0])) == 0
    assert seen["enabled"] is True


def test_the_pipeline_is_never_run_when_the_sealed_reader_cannot_be_on(job):
    d, pdf = job
    with patch("pipeline.sealed_read.enabled", return_value=False), patch("pipeline.run_pipeline.run") as run:
        assert cmd_checklist_run(_args(pdf, d)) == 1
    run.assert_not_called()
    assert _listing(d) == ["reason.txt"]


def test_nothing_the_pipeline_logs_reaches_a_log_handler_at_any_level(job, caplog):
    import logging
    d, pdf = job

    def noisy(pdf_path, out_dir, **kwargs):
        for name in ("pipeline.section_parser", "pipeline.chunk_text", "docling", "reqbot.sealed_read"):
            for level in (logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR):
                logging.getLogger(name).log(level, "title from the document: SECRET-HEADING")
        return _fake_run()(pdf_path, out_dir, **kwargs)

    with patch("pipeline.run_pipeline.run", side_effect=noisy), caplog.at_level(logging.DEBUG):
        assert cmd_checklist_run(_args(pdf, d)) == 0
    assert "SECRET-HEADING" not in caplog.text
    assert logging.root.manager.disable == logging.NOTSET       # and normal logging is back afterward


def test_a_logging_threshold_the_caller_had_set_is_restored_not_cleared(job):
    import logging
    d, pdf = job
    logging.disable(logging.ERROR)
    try:
        with patch("pipeline.run_pipeline.run", side_effect=_fake_run()):
            assert cmd_checklist_run(_args(pdf, d)) == 0
        assert logging.root.manager.disable == logging.ERROR
        assert cmd_checklist_run(_args(pdf, d.parent / "missing")) == 2          # the early return restores it too
        assert logging.root.manager.disable == logging.ERROR
    finally:
        logging.disable(logging.NOTSET)


def test_a_failed_write_of_the_workbook_leaves_no_partial_file(job):
    d, pdf = job
    real = Path.write_bytes

    def failing(self, data):
        if self.name.endswith(".part"):
            real(self, data[:10])                  # some bytes land, then the disk "fills"
            raise OSError("no space left on device")
        return real(self, data)

    with patch("pipeline.run_pipeline.run", side_effect=_fake_run()), patch.object(Path, "write_bytes", failing):
        assert cmd_checklist_run(_args(pdf, d)) == 1
    assert _listing(d) == ["reason.txt"]


def test_the_settings_the_run_changes_are_put_back_afterward(job, monkeypatch):
    d, pdf = job
    monkeypatch.setenv(sealed_read.ENV_HIDDEN_POLICY, "report")
    monkeypatch.setenv(sealed_read.ENV_HIDDEN_APPROVED, "b" * 64)
    monkeypatch.delenv(sealed_read.ENV_SWITCH, raising=False)
    with patch("pipeline.run_pipeline.run", side_effect=_fake_run()):
        assert cmd_checklist_run(_args(pdf, d)) == 0
    assert os.environ[sealed_read.ENV_HIDDEN_POLICY] == "report" and os.environ[sealed_read.ENV_HIDDEN_APPROVED] == "b" * 64
    assert sealed_read.ENV_SWITCH not in os.environ


def test_progress_lines_are_printed_only_when_asked_for_and_never_carry_document_text(job, capsys):
    d, pdf = job
    args = _args(pdf, d)
    args.progress_json = True
    with patch("pipeline.run_pipeline.run", side_effect=_fake_run()):
        assert cmd_checklist_run(args) == 0
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    assert {"step": "building"} in [{k: v for k, v in line.items() if k == "step"} for line in lines]
    from pipeline import progress
    assert not progress.enabled()                                                     # and it is switched off again afterward
    d2 = scratch.make_job_dir(d.parent)
    (d2 / "upload.pdf").write_bytes(b"%PDF-1.4")
    with patch("pipeline.run_pipeline.run", side_effect=_fake_run()):
        assert cmd_checklist_run(_args(d2 / "upload.pdf", d2)) == 0
    assert capsys.readouterr().out == ""                                              # without the flag, nothing is printed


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


def test_sweep_survives_a_link_loop_and_a_link_to_the_scratch_root(tmp_path):
    root = tmp_path / "s"
    job = scratch.make_job_dir(root)
    (job / "loop").symlink_to(job)            # a folder linking to itself
    (job / "up").symlink_to(root)             # and to the whole scratch root
    then = time.time() - 7200
    for p in (job / "loop", job / "up", job):
        os.utime(p, (then, then), follow_symlinks=False)
    assert scratch.sweep(root) == 1 and not job.exists() and root.is_dir()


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
