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


@pytest.fixture(autouse=True)
def _short_startup_grace(monkeypatch):
    monkeypatch.setattr(wall_client, "STARTUP_GRACE_SECONDS", 0.05)   # a runner that is not there is found out at once; the grace period itself is tested directly


@pytest.fixture
def spool(tmp_path, monkeypatch):
    s = tmp_path / "spool"
    for sub in ("incoming", "work", "done", "alive"):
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


def ok_executor(cmd, timeout, kill, stdout_file, stdout_cap, should_abort=None):
    stdout_file.write_bytes(frame({"document.json": b'{"doc": 1}', "hidden_text.json": b'{"pages_checked": 1, "findings": []}'}))
    return 0, ""


def test_the_two_sides_agree_on_the_protocol():
    assert wall_client.PROTOCOL_VERSION == wr.PROTOCOL_VERSION
    assert (wall_client.INPUT_NAME, wall_client.REQUEST_NAME, wall_client.RESULT_NAME) == (wr.INPUT_NAME, wr.REQUEST_NAME, wr.RESULT_NAME)
    assert wall_client.OUTPUT_NAMES == wr.OUTPUT_NAMES and wall_client.HEARTBEAT_NAME == wr.HEARTBEAT_NAME
    assert wall_client.MODES == wr.MODES and wall_client.ALIVE_DIR == wr.ALIVE_DIR
    assert wall_client.ALIVE_TOUCH_SECONDS * 3 < wr.ALIVE_MAX_AGE_SECONDS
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

    def spy(cmd, timeout, kill, stdout_file, stdout_cap, should_abort=None):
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


def test_a_job_nobody_picks_up_gives_up_after_the_queue_limit_and_removes_the_unclaimed_pdf(spool, pdf, tmp_path, monkeypatch):
    monkeypatch.setenv(wall_client.ENV_QUEUE_SECONDS, "1")
    monkeypatch.setattr(wall_client, "POLL_SECONDS", 0.05)
    with pytest.raises(subprocess.TimeoutExpired):
        wall_client.run(pdf, tmp_path / "document.json", None, 0.2)
    assert list((spool / "incoming").iterdir()) == []


def test_time_spent_waiting_in_the_queue_does_not_count_against_the_execution_timeout(spool, pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(wall_client, "RESULT_GRACE_SECONDS", 0)
    monkeypatch.setattr(wall_client, "POLL_SECONDS", 0.05)
    out = tmp_path / "document.json"
    started = threading.Event()

    def late_runner():
        time.sleep(1.0)                      # three times the 0.3 s execution timeout, spent waiting for a turn
        started.set()
        stop = start_runner(spool, tmp_path, ok_executor)
        time.sleep(3)
        stop.set()

    threading.Thread(target=late_runner, daemon=True).start()
    assert wall_client.run(pdf, out, None, 0.3).returncode == 0 and started.is_set()


def test_a_job_that_is_running_but_never_finishes_times_out_on_the_execution_clock(spool, pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(wall_client, "RESULT_GRACE_SECONDS", 0)
    monkeypatch.setattr(wall_client, "POLL_SECONDS", 0.05)
    release = threading.Event()

    def stuck(*a, **k):
        release.wait(10)
        return 1, "x"

    stop = start_runner(spool, tmp_path, stuck)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            wall_client.run(pdf, tmp_path / "document.json", None, 0.4)
    finally:
        release.set()
        stop.set()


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


def pages_executor(count):
    def run(cmd, timeout, kill, stdout_file, stdout_cap, should_abort=None):
        assert "--pages-only" in cmd
        stdout_file.write_bytes(frame({"pages.json": json.dumps({"pages": count}).encode()}))
        return 0, ""
    return run


def test_the_page_count_comes_back_from_inside_the_wall(spool, pdf, tmp_path):
    stop = start_runner(spool, tmp_path, pages_executor(42))
    try:
        assert wall_client.count_pages(pdf, 30) == 42
    finally:
        stop.set()
    assert list((spool / "done").iterdir()) == [] and list((spool / "alive").iterdir()) == []


def test_an_unreadable_pdf_in_the_wall_is_a_plain_refusal(spool, pdf, tmp_path):
    stop = start_runner(spool, tmp_path, lambda *a: (1, "PdfiumError: Failed to load document"))
    try:
        with pytest.raises(ValueError, match="could not be read as a PDF"):
            wall_client.count_pages(pdf, 30)
    finally:
        stop.set()


def test_the_intake_page_count_goes_through_the_wall_when_it_is_on(spool, pdf, tmp_path, monkeypatch):
    from services import intake_service

    monkeypatch.setattr(intake_service, "run_probe", lambda *a, **k: pytest.fail("the PDF must not be opened outside the wall"))
    stop = start_runner(spool, tmp_path, pages_executor(7))
    try:
        assert intake_service.page_count(pdf) == 7
    finally:
        stop.set()


def test_the_intake_page_count_reports_a_dead_runner_as_a_service_problem_not_a_bad_file(spool, pdf):
    from services import intake_service

    (spool / wall_client.HEARTBEAT_NAME).unlink()
    with pytest.raises(intake_service.IntakeError) as e:
        intake_service.page_count(pdf)
    assert e.value.code == "wall_down" and e.value.status == 503


def test_the_client_keeps_its_liveness_mark_fresh_while_it_waits_and_removes_it_after(spool, pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(wall_client, "ALIVE_TOUCH_SECONDS", 0.1)
    seen = {}

    def slow(cmd, timeout, kill, stdout_file, stdout_cap, should_abort=None):
        mark = next((spool / "alive").iterdir())
        first = mark.stat().st_mtime
        time.sleep(0.6)
        seen["refreshed"] = mark.stat().st_mtime > first
        return pages_executor(3)(cmd, timeout, kill, stdout_file, stdout_cap)

    stop = start_runner(spool, tmp_path, slow)
    try:
        assert wall_client.count_pages(pdf, 30) == 3
    finally:
        stop.set()
    assert seen["refreshed"] is True and list((spool / "alive").iterdir()) == []


def test_a_runner_stops_a_read_whose_client_died(spool, pdf, tmp_path, monkeypatch):
    """The client stops touching its mark (as a cancelled ingest would); the runner's abort check turns true and the read is stopped."""
    monkeypatch.setattr(wall_client, "ALIVE_TOUCH_SECONDS", 3600)         # this client never refreshes its mark: it behaves like a stopped process
    monkeypatch.setattr(wr, "ALIVE_MAX_AGE_SECONDS", 0.3)
    outcome = {}

    def wait_for_abort(cmd, timeout, kill, stdout_file, stdout_cap, should_abort=None):
        for _ in range(100):
            if should_abort():
                outcome["aborted"] = True
                return 126, "The requesting application went away; the sealed reader was stopped."
            time.sleep(0.05)
        outcome["aborted"] = False
        return 0, ""

    stop = start_runner(spool, tmp_path, wait_for_abort)
    try:
        wall_client.count_pages(pdf, 30)
    except ValueError:
        pass
    finally:
        stop.set()
    assert outcome["aborted"] is True


def test_a_runner_that_dies_while_a_file_waits_fails_the_wait_instead_of_holding_it_for_hours(spool, pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(wall_client, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(wall_client, "HEARTBEAT_MAX_AGE_SECONDS", 0.5)
    beat = spool / wall_client.HEARTBEAT_NAME
    beat.touch()

    def die_soon():
        time.sleep(0.3)
        old = time.time() - 3600
        os.utime(beat, (old, old))          # the runner's heartbeat goes stale: it has stopped

    threading.Thread(target=die_soon, daemon=True).start()
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="runner stopped while this file was waiting"):
        wall_client.count_pages(pdf, 30)
    assert time.monotonic() - started < 5 and list((spool / "incoming").iterdir()) == []


def test_the_intake_reports_that_as_a_service_problem(spool, pdf, monkeypatch):
    from services import intake_service

    monkeypatch.setattr(wall_client, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(wall_client, "HEARTBEAT_MAX_AGE_SECONDS", 0.5)
    beat = spool / wall_client.HEARTBEAT_NAME
    threading.Thread(target=lambda: (time.sleep(0.3), os.utime(beat, (time.time() - 3600,) * 2)), daemon=True).start()
    with pytest.raises(intake_service.IntakeError) as e:
        intake_service.page_count(pdf)
    assert e.value.code == "wall_down" and e.value.status == 503


# -- a stack that has only just started ----------------------------------------------------------------------

def test_a_runner_that_has_never_reported_gets_a_short_grace_period_and_is_then_found(tmp_path, monkeypatch):
    import threading

    from pipeline import wall_client as wc
    spool = tmp_path / "wall"
    spool.mkdir()
    threading.Timer(0.6, lambda: (spool / wc.HEARTBEAT_NAME).write_text("")).start()
    t0 = time.time()
    assert wc._wait_for_first_heartbeat(spool, 5.0) is True
    assert 0.4 < time.time() - t0 < 3


def test_a_runner_that_never_comes_is_given_up_on_after_the_grace_period(tmp_path):
    from pipeline import wall_client as wc
    spool = tmp_path / "wall"
    spool.mkdir()
    t0 = time.time()
    assert wc._wait_for_first_heartbeat(spool, 0.6) is False
    assert 0.5 < time.time() - t0 < 3


def test_an_old_heartbeat_left_by_the_previous_run_is_given_the_grace_period_to_be_refreshed(tmp_path):
    import os
    import threading

    from pipeline import wall_client as wc
    spool = tmp_path / "wall"
    spool.mkdir()
    beat = spool / wc.HEARTBEAT_NAME
    beat.write_text("")
    old = time.time() - 600
    os.utime(beat, (old, old))                                   # the file of a run that stopped ten minutes ago, still on the shared folder after a restart
    threading.Timer(0.6, lambda: beat.touch()).start()           # the restarted runner reports in
    assert wc._wait_for_first_heartbeat(spool, 5.0) is True


def test_a_heartbeat_that_stays_old_past_the_grace_period_means_the_runner_is_down(tmp_path):
    import os

    from pipeline import wall_client as wc
    spool = tmp_path / "wall"
    spool.mkdir()
    beat = spool / wc.HEARTBEAT_NAME
    beat.write_text("")
    old = time.time() - 600
    os.utime(beat, (old, old))
    t0 = time.time()
    assert wc._wait_for_first_heartbeat(spool, 0.6) is False
    assert 0.5 < time.time() - t0 < 3


def test_a_heartbeat_that_appears_while_checking_is_judged_by_its_own_age_not_as_a_quiet_runner(tmp_path, monkeypatch):
    from pipeline import wall_client as wc
    spool = tmp_path / "wall"
    spool.mkdir()
    (spool / wc.HEARTBEAT_NAME).write_text("")                 # fresh, as if it was written an instant after a first look found nothing
    monkeypatch.setattr(wc, "runner_alive", lambda *a, **k: False)   # the stale first look
    assert wc._wait_for_first_heartbeat(spool, 5.0) is True


def test_the_job_folder_keeps_handing_its_group_to_the_files_in_it(spool, pdf, tmp_path):
    """The runner is not the administrator: it reads a job only through the shared group, whoever submitted it."""
    (spool / "incoming").chmod(0o2770)
    seen = []

    real = wall_client.os.rename

    def rename(src, dst):
        seen.append(Path(src).stat().st_mode & 0o7777)
        real(src, dst)

    wall_client.os.rename = rename
    stop = start_runner(spool, tmp_path, ok_executor)
    try:
        wall_client.run(pdf, tmp_path / "document.json", None, 30)
    finally:
        stop.set()
        wall_client.os.rename = real
    assert seen[0] == 0o2770
