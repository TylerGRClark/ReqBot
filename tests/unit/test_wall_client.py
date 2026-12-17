"""pipeline/wall_client.py with the real runner logic (deploy/wall_runner.py) on the other side of the spool folder; only Docker is faked."""
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from pipeline import sealed_read, wall_client

_spec = importlib.util.spec_from_file_location("wall_runner", Path(__file__).resolve().parents[2] / "deploy" / "wall_runner.py")
wr = importlib.util.module_from_spec(_spec)
sys.modules["wall_runner"] = wr
_spec.loader.exec_module(wr)


@pytest.fixture
def spool(tmp_path, monkeypatch):
    s = tmp_path / "spool"
    for sub in ("incoming", "work", "done"):
        (s / sub).mkdir(parents=True)
    (s / wall_client.HEARTBEAT_NAME).touch()
    monkeypatch.setenv(wall_client.ENV_WALL_DIR, str(s))
    return s


@pytest.fixture
def pdf(tmp_path):
    f = tmp_path / "a.pdf"
    f.write_bytes(b"%PDF-1.4 fake")
    return f


def start_runner(spool, tmp_path, executor):
    cfg = wr.Config(spool=spool, models=tmp_path, retention_seconds=3600)
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            for job in wr.pending_jobs(cfg):
                wr.run_job(cfg, job, executor)
            time.sleep(0.05)

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return stop


def frame(files):
    header = json.dumps({"files": [{"name": n, "size": len(b)} for n, b in files.items()]}).encode() + b"\n"
    return wr.FRAME_MAGIC + header + b"".join(files.values())


def ok_executor(cmd, timeout, kill, stdout_file, stdout_cap):
    stdout_file.write_bytes(frame({"document.json": b'{"doc": 1}', "hidden_text.json": b'{"pages_checked": 1, "findings": []}'}))
    return 0, ""


def test_the_two_sides_agree_on_the_protocol():
    assert wall_client.PROTOCOL_VERSION == wr.PROTOCOL_VERSION
    assert (wall_client.INPUT_NAME, wall_client.REQUEST_NAME, wall_client.RESULT_NAME) == (wr.INPUT_NAME, wr.REQUEST_NAME, wr.RESULT_NAME)
    assert wall_client.OUTPUT_NAMES == wr.OUTPUT_NAMES and wall_client.HEARTBEAT_NAME == wr.HEARTBEAT_NAME
    assert wall_client.HEARTBEAT_MAX_AGE_SECONDS > 3 * wr.HEARTBEAT_SECONDS


def test_the_wall_is_off_unless_a_folder_is_set(monkeypatch):
    monkeypatch.delenv(wall_client.ENV_WALL_DIR, raising=False)
    monkeypatch.delenv(sealed_read.ENV_SWITCH, raising=False)
    assert not wall_client.enabled() and not sealed_read.enabled()
    monkeypatch.setenv(wall_client.ENV_WALL_DIR, "/somewhere")
    assert wall_client.enabled() and sealed_read.enabled()          # the wall implies the sealed reader


def test_a_pdf_goes_through_the_wall_and_the_outputs_land_where_the_reader_expects(spool, pdf, tmp_path):
    stop = start_runner(spool, tmp_path, ok_executor)
    try:
        out = tmp_path / "work" / "document.json"
        out.parent.mkdir()
        r = wall_client.run(pdf, out, 5, 30)
    finally:
        stop.set()
    assert r.returncode == 0
    assert out.read_text() == '{"doc": 1}' and out.with_name("hidden_text.json").exists()
    assert list((spool / "done").iterdir()) == [] and list((spool / "incoming").iterdir()) == []      # nothing left behind


def test_the_request_the_runner_sees_carries_the_page_limit(spool, pdf, tmp_path):
    seen = {}

    def spy(cmd, timeout, kill, stdout_file, stdout_cap):
        seen["cmd"] = cmd
        return ok_executor(cmd, timeout, kill, stdout_file, stdout_cap)

    stop = start_runner(spool, tmp_path, spy)
    try:
        wall_client.run(pdf, tmp_path / "document.json", 7, 30)
    finally:
        stop.set()
    assert seen["cmd"][-2:] == ["--max-pages", "7"]


def test_a_failure_in_the_wall_comes_back_as_a_nonzero_result_with_its_message(spool, pdf, tmp_path):
    stop = start_runner(spool, tmp_path, lambda *a: (1, "RuntimeError: outgoing traffic has been disabled"))
    try:
        r = wall_client.run(pdf, tmp_path / "document.json", None, 30)
    finally:
        stop.set()
    assert r.returncode == 1 and "outgoing traffic has been disabled" in r.stderr
    assert not (tmp_path / "document.json").exists()


def test_a_wall_with_no_running_runner_fails_closed_without_creating_a_job(spool, pdf, tmp_path):
    old = time.time() - 3600
    os.utime(spool / wall_client.HEARTBEAT_NAME, (old, old))
    with pytest.raises(RuntimeError, match="runner is not running"):
        wall_client.run(pdf, tmp_path / "document.json", None, 30)
    assert list((spool / "incoming").iterdir()) == []
    (spool / wall_client.HEARTBEAT_NAME).unlink()
    with pytest.raises(RuntimeError, match="runner is not running"):
        wall_client.run(pdf, tmp_path / "document.json", None, 30)


def test_a_wall_that_never_answers_times_out_and_removes_the_unclaimed_pdf(spool, pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(wall_client, "RESULT_GRACE_SECONDS", 0)
    monkeypatch.setattr(wall_client, "POLL_SECONDS", 0.05)
    with pytest.raises(subprocess.TimeoutExpired):
        wall_client.run(pdf, tmp_path / "document.json", None, 0.2)
    assert list((spool / "incoming").iterdir()) == []


def test_a_malformed_result_is_not_trusted(spool):
    d = spool / "done" / ("a" * 32)
    d.mkdir()
    for body in ('{"version": 9, "ok": true, "returncode": 0}', '{"version": 1, "ok": "yes", "returncode": 0}', "not json", '{"version": 1, "ok": true}'):
        (d / wall_client.RESULT_NAME).write_text(body)
        assert wall_client._result(spool, "a" * 32) is None


def test_the_spawn_seam_uses_the_wall_when_configured_and_a_local_child_otherwise(spool, pdf, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(wall_client, "run", lambda *a: calls.append("wall") or subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(sealed_read, "_spawn_local", lambda *a: calls.append("local") or subprocess.CompletedProcess([], 0, "", ""))
    sealed_read._spawn(pdf, tmp_path / "o.json", None, 5)
    monkeypatch.delenv(wall_client.ENV_WALL_DIR)
    sealed_read._spawn(pdf, tmp_path / "o.json", None, 5)
    assert calls == ["wall", "local"]


def test_the_runner_keeps_a_heartbeat_while_it_serves(tmp_path):
    cfg = wr.Config(spool=tmp_path / "spool", models=tmp_path)
    wr.serve(cfg, once=True)
    assert wall_client.runner_alive(cfg.spool)
