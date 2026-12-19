"""deploy/wall_runner.py: the standalone helper that runs untrusted PDFs in a sealed container. Docker is never called here: a fake executor stands in."""
import importlib.util
import json
import os
import sys
import threading
import time
import types
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("wall_runner", Path(__file__).resolve().parents[2] / "deploy" / "wall_runner.py")
wr = importlib.util.module_from_spec(_spec)
sys.modules["wall_runner"] = wr          # dataclasses looks the module up by name
_spec.loader.exec_module(wr)

JOB = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def cfg(tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    c = wr.Config(spool=tmp_path / "spool", models=models)
    for sub in ("incoming", "work", "done"):
        (c.spool / sub).mkdir(parents=True)
    return c


def submit(cfg, job_id=JOB, pdf=b"%PDF-1.4 fake", request=None):
    d = cfg.spool / "incoming" / job_id
    d.mkdir()
    (d / wr.INPUT_NAME).write_bytes(pdf)
    (d / wr.REQUEST_NAME).write_text(json.dumps(request if request is not None else {"version": 1, "max_pages": 3, "timeout_seconds": 60}))
    (cfg.spool / wr.ALIVE_DIR).mkdir(exist_ok=True)
    (cfg.spool / wr.ALIVE_DIR / job_id).touch()                    # the submitting app keeps this fresh while it waits
    return d


def result(cfg, job_id=JOB):
    return json.loads((cfg.spool / "done" / job_id / wr.RESULT_NAME).read_text())


def frame(files):
    """The reader's output stream for the given {name: bytes}."""
    header = json.dumps({"files": [{"name": n, "size": len(b)} for n, b in files.items()]}).encode() + b"\n"
    return wr.FRAME_MAGIC + header + b"".join(files.values())


def ok_executor(cmd, timeout, kill, stdout_file, stdout_cap, should_abort=None):
    stdout_file.write_bytes(frame({"document.json": b"{}", "hidden_text.json": b'{"pages_checked": 1, "findings": []}'}))
    return 0, ""


# --------------------------------------------------------------------------- the container command

def test_the_container_command_is_a_fixed_sealed_template(cfg, tmp_path):
    cmd = wr.build_command(cfg, JOB, tmp_path / "in", 7)
    joined = " ".join(cmd)
    for flag in ("--network none", "--log-driver none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges", "--user 65534:65534", "--memory-swap 8g", "--pids-limit 512"):
        assert flag in joined
    assert "docker.sock" not in joined and "--privileged" not in joined and "--volumes-from" not in joined and "--device" not in joined
    mounts = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-v"]
    assert len(mounts) == 2 and mounts[0].endswith(":/models:ro") and mounts[1].endswith(":/in:ro")      # no writable host folder at all
    assert cmd[-6:] == ["-m", "pipeline.sealed_read", "/in/document.pdf", "-", "--max-pages", "7"]
    assert "HF_HUB_OFFLINE=1" in cmd and "DOCLING_ARTIFACTS_PATH=/models" in cmd


def test_without_a_models_folder_the_container_uses_the_models_inside_the_image_and_mounts_only_the_input(tmp_path):
    cmd = wr.build_command(wr.Config(spool=tmp_path / "spool"), JOB, tmp_path / "in", None)
    mounts = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-v"]
    assert len(mounts) == 1 and mounts[0].endswith(":/in:ro")
    assert not any(str(a).startswith("DOCLING_ARTIFACTS_PATH") for a in cmd)     # the image's own setting applies


def test_nothing_from_a_request_can_reach_the_command_except_a_bounded_number(cfg, tmp_path):
    with pytest.raises(ValueError):
        wr.build_command(cfg, "../../etc; rm -rf /", tmp_path / "in", None)
    cmd = wr.build_command(cfg, JOB, tmp_path / "in", None)
    assert "--max-pages" not in cmd


# --------------------------------------------------------------------------- checking jobs

def test_a_good_job_is_accepted(cfg):
    assert wr.reject_reason(cfg, submit(cfg)) is None


@pytest.mark.parametrize("request_body", [
    {"version": 2, "max_pages": 3, "timeout_seconds": 60},
    {"version": 1, "max_pages": "3", "timeout_seconds": 60},
    {"version": 1, "max_pages": True, "timeout_seconds": 60},
    {"version": 1, "max_pages": 0, "timeout_seconds": 60},
    {"version": 1, "max_pages": 3, "timeout_seconds": -5},
    ["not", "a", "dict"],
])
def test_a_bad_request_is_rejected(cfg, request_body):
    assert wr.reject_reason(cfg, submit(cfg, request=request_body)) == "request.json is missing or invalid."


def test_extra_files_a_symlinked_pdf_and_an_oversized_pdf_are_rejected(cfg):
    d = submit(cfg)
    (d / "extra.txt").write_text("x")
    assert "exactly" in wr.reject_reason(cfg, d)
    (d / "extra.txt").unlink()
    (d / wr.INPUT_NAME).unlink()
    (d / wr.INPUT_NAME).symlink_to("/etc/passwd")
    assert "plain file" in wr.reject_reason(cfg, d)
    (d / wr.INPUT_NAME).unlink()
    (d / wr.INPUT_NAME).write_bytes(b"x" * (cfg.max_pdf_bytes + 1))
    assert "limit" in wr.reject_reason(cfg, d)


def test_a_request_file_that_is_huge_is_rejected(cfg):
    d = submit(cfg)
    (d / wr.REQUEST_NAME).write_text(" " * (wr.MAX_REQUEST_BYTES + 1))
    assert wr.read_request(d) is None


def test_only_well_named_real_folders_are_picked_up(cfg, tmp_path):
    submit(cfg)
    (cfg.spool / "incoming" / "not-a-job-id").mkdir()
    (cfg.spool / "incoming" / ("f" * 32)).symlink_to(tmp_path)
    assert wr.pending_jobs(cfg) == [JOB]


# --------------------------------------------------------------------------- running jobs

def test_a_job_runs_and_the_two_named_outputs_come_back(cfg):
    submit(cfg)
    wr.run_job(cfg, JOB, ok_executor)
    assert result(cfg)["ok"] is True
    out = sorted(p.name for p in (cfg.spool / "done" / JOB / "out").iterdir())
    assert out == ["document.json", "hidden_text.json"]
    assert not (cfg.spool / "work" / JOB).exists() and not (cfg.spool / "incoming" / JOB).exists()


def test_the_pdf_is_mounted_read_only_and_alone(cfg):
    seen = {}

    def spy(cmd, timeout, kill, stdout_file=None, stdout_cap=0, should_abort=None):
        in_dir = Path([cmd[i + 1] for i, a in enumerate(cmd) if a == "-v"][1].split(":")[0])
        seen["files"] = sorted(p.name for p in in_dir.iterdir())
        seen["mode"] = oct(os.stat(in_dir / wr.INPUT_NAME).st_mode & 0o777)
        return 1, "failed"

    submit(cfg)
    wr.run_job(cfg, JOB, spy)
    assert seen["files"] == ["document.pdf"] and seen["mode"] == "0o644"


def test_a_failed_container_is_reported_with_its_message_and_no_outputs(cfg):
    submit(cfg)
    wr.run_job(cfg, JOB, lambda *a: (1, "Traceback...\nRuntimeError: boom\x1b[31m"))
    r = result(cfg)
    assert r["ok"] is False and r["returncode"] == 1 and "boom" in r["stderr_tail"] and "\x1b" not in r["stderr_tail"]
    assert list((cfg.spool / "done" / JOB / "out").iterdir()) == []


def test_a_container_that_exits_zero_without_a_document_is_a_failure(cfg):
    submit(cfg)
    wr.run_job(cfg, JOB, lambda *a: (0, ""))
    assert result(cfg)["ok"] is False


def test_a_rejected_job_gets_a_result_so_the_app_does_not_wait_forever(cfg):
    d = submit(cfg)
    (d / "extra.txt").write_text("x")
    called = []
    wr.run_job(cfg, JOB, lambda *a: called.append(1) or (0, ""))
    assert result(cfg)["ok"] is False and called == []


def test_a_crash_inside_the_runner_still_publishes_a_result(cfg):
    submit(cfg)

    def boom(cmd, timeout, kill, stdout_file=None, stdout_cap=0, should_abort=None):
        raise RuntimeError("docker went away")

    wr.run_job(cfg, JOB, boom)
    r = result(cfg)
    assert r["ok"] is False and "RuntimeError" in r["stderr_tail"]


def test_the_timeout_is_capped_and_the_container_is_the_thing_that_gets_killed(cfg):
    submit(cfg, request={"version": 1, "max_pages": None, "timeout_seconds": 10 ** 6})
    seen = {}

    def spy(cmd, timeout, kill, stdout_file=None, stdout_cap=0, should_abort=None):
        seen["timeout"] = timeout
        return 124, "ran too long"

    wr.run_job(cfg, JOB, spy)
    assert seen["timeout"] == cfg.max_timeout + 30 and result(cfg)["returncode"] == 124


def test_the_default_executor_kills_the_container_on_timeout():
    killed = []
    rc, msg = wr.default_executor([sys.executable, "-c", "import time; time.sleep(30)"], 0.5, lambda: killed.append("container"), Path(os.devnull), 1000)
    assert rc == 124 and killed == ["container"] and "stopped" in msg


def test_a_reader_that_floods_its_error_output_cannot_fill_the_runners_memory():
    flood = "import sys\nfor _ in range(20):\n    sys.stderr.write('x' * 1000000)\nsys.stderr.write('THE END')\n"
    rc, err = wr.default_executor([sys.executable, "-c", flood], 60, lambda: None, Path(os.devnull), 1000)
    assert rc == 0 and len(err) <= wr.STDERR_KEEP_BYTES and err.endswith("THE END")      # 20 MB written, a few KB kept, the last words survive


def test_a_second_runner_cannot_take_a_job_that_is_already_claimed(cfg):
    submit(cfg)
    wr.run_job(cfg, JOB, ok_executor)
    calls = []
    wr.run_job(cfg, JOB, lambda *a: calls.append(1) or (0, ""))
    assert calls == []


def test_serve_once_runs_everything_waiting(cfg):
    submit(cfg, "a" * 32)
    submit(cfg, "b" * 32)
    wr.serve(cfg, once=True, executor=ok_executor)
    assert result(cfg, "a" * 32)["ok"] and result(cfg, "b" * 32)["ok"]


def test_old_folders_are_cleaned_up_and_recent_ones_are_kept(cfg):
    old, new = submit(cfg, "c" * 32), submit(cfg, "d" * 32)
    long_ago = time.time() - cfg.retention_seconds - 100
    os.utime(old, (long_ago, long_ago))
    assert wr.collect_garbage(cfg) == 1
    assert not old.exists() and new.exists()


# --------------------------------------------------------------------------- a compromised submitter

def test_a_pdf_swapped_for_a_symlink_after_the_check_is_never_followed(cfg, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("private")
    victim.chmod(0o600)
    submit(cfg)
    real_copy = wr.copy_regular

    def swap_then_copy(src, dst, cap):
        src.unlink()
        src.symlink_to(victim)                          # what a compromised app holding an open handle could do between the check and the copy
        return real_copy(src, dst, cap)

    called = []
    original = wr.copy_regular
    wr.copy_regular = swap_then_copy
    try:
        wr.run_job(cfg, JOB, lambda *a: called.append(1) or (0, ""))
    finally:
        wr.copy_regular = original
    assert result(cfg)["ok"] is False and "refused" in result(cfg)["stderr_tail"] and called == []
    assert oct(victim.stat().st_mode & 0o777) == "0o600" and victim.read_text() == "private"


def test_a_named_pipe_in_place_of_the_pdf_is_refused_not_waited_on(cfg):
    d = submit(cfg)
    (d / wr.INPUT_NAME).unlink()
    os.mkfifo(d / wr.INPUT_NAME)
    wr.run_job(cfg, JOB, lambda *a: (0, ""))
    assert result(cfg)["ok"] is False


def test_the_container_only_ever_sees_a_runner_made_copy_and_it_is_cleaned_up(cfg):
    seen = {}

    def spy(cmd, timeout, kill, stdout_file=None, stdout_cap=0, should_abort=None):
        mounts = [cmd[i + 1].split(":")[0] for i, a in enumerate(cmd) if a == "-v"]
        seen["in"], seen["spool_run"] = mounts[1], str(cfg.spool / "run")
        seen["work_exists"] = (cfg.spool / "work" / JOB).exists()
        return 1, "x"

    submit(cfg)
    wr.run_job(cfg, JOB, spy)
    assert seen["in"].startswith(seen["spool_run"]) and seen["work_exists"] is False     # the submitter's folder was already gone
    assert not (cfg.spool / "run" / JOB).exists()


def test_a_copy_cannot_exceed_its_cap_even_if_the_file_grows(tmp_path):
    src = tmp_path / "a.bin"
    src.write_bytes(b"x" * 100)
    with pytest.raises(ValueError):
        wr.copy_regular(src, tmp_path / "b.bin", 50)
    assert wr.copy_regular(src, tmp_path / "c.bin", 100) == 100


def test_an_oversized_document_is_a_failure_not_a_success_with_nothing(cfg):
    cfg.max_output_bytes = 10
    submit(cfg)
    wr.run_job(cfg, JOB, lambda cmd, timeout, kill, f, cap, abort=None: (f.write_bytes(frame({"document.json": b"x" * 50})), (0, ""))[1])
    r = result(cfg)
    assert r["ok"] is False and "refused" in r["stderr_tail"] and list((cfg.spool / "done" / JOB / "out").iterdir()) == []


@pytest.mark.parametrize("stream", [
    b"",
    b"not the magic line\n{}\n",
    wr.FRAME_MAGIC + b"not json\n",
    wr.FRAME_MAGIC + b'{"files": []}\n',
    wr.FRAME_MAGIC + b'{"files": [{"name": "../../etc/passwd", "size": 1}]}\nx',
    wr.FRAME_MAGIC + b'{"files": [{"name": "extra.bin", "size": 1}]}\nx',
    wr.FRAME_MAGIC + b'{"files": [{"name": "document.json", "size": 1}, {"name": "document.json", "size": 1}]}\nxx',
    wr.FRAME_MAGIC + b'{"files": [{"name": "document.json", "size": -1}]}\n',
    wr.FRAME_MAGIC + b'{"files": [{"name": "document.json", "size": true}]}\nx',
    wr.FRAME_MAGIC + b'{"files": [{"name": "document.json", "size": 5}]}\nabc',                  # shorter than it says
    wr.FRAME_MAGIC + b'{"files": [{"name": "document.json", "size": 2}]}\nabcdef',               # longer than it says
    wr.FRAME_MAGIC + b'{"files": [{"name": "hidden_text.json", "size": 2}]}\n{}',                # no document
    wr.FRAME_MAGIC + b"x" * (wr.MAX_FRAME_HEADER + 10),                                        # header with no end
])
def test_a_malformed_output_stream_is_refused_and_nothing_is_published(cfg, stream):
    submit(cfg)
    wr.run_job(cfg, JOB, lambda cmd, timeout, kill, f, cap, abort=None: (f.write_bytes(stream), (0, ""))[1])
    r = result(cfg)
    assert r["ok"] is False and list((cfg.spool / "done" / JOB / "out").iterdir()) == []


def test_a_good_stream_with_only_the_document_is_accepted(cfg):
    submit(cfg)
    wr.run_job(cfg, JOB, lambda cmd, timeout, kill, f, cap, abort=None: (f.write_bytes(frame({"document.json": b"{}"})), (0, ""))[1])
    assert result(cfg)["ok"] is True and [p.name for p in (cfg.spool / "done" / JOB / "out").iterdir()] == ["document.json"]


def test_a_reader_that_floods_standard_output_is_stopped_at_the_cap_and_cannot_fill_the_disk(tmp_path):
    flood = "import sys\nfor _ in range(200):\n    sys.stdout.buffer.write(b'x' * 1000000)\n    sys.stdout.buffer.flush()\n"
    killed = []
    out = tmp_path / "stream.bin"
    rc, msg = wr.default_executor([sys.executable, "-c", flood], 60, lambda: killed.append(1), out, 2_000_000)
    assert rc == 125 and "more output than the limit" in msg and killed == [1]
    assert out.stat().st_size <= 2_000_000               # 200 MB were offered; at most the cap reached the disk


def test_a_kill_that_raises_still_reaps_the_client_process():
    def broken_kill():
        raise OSError("docker is gone")

    rc, msg = wr.default_executor([sys.executable, "-c", "import time; time.sleep(30)"], 0.5, broken_kill, Path(os.devnull), 1000)
    assert rc == 124


def test_a_result_is_built_in_a_private_folder_and_the_shared_folder_is_only_touched_by_one_rename(cfg, monkeypatch):
    submit(cfg)
    touched = []
    real_rename, real_write = os.rename, Path.write_text

    def spy_rename(src, dst):
        if str(dst).startswith(str(cfg.spool / "done")):
            touched.append(("rename", str(src)))
        return real_rename(src, dst)

    def spy_write(self, *a, **k):
        if str(self).startswith(str(cfg.spool / "done")):
            touched.append(("write", str(self)))
        return real_write(self, *a, **k)

    monkeypatch.setattr(os, "rename", spy_rename)
    monkeypatch.setattr(Path, "write_text", spy_write)
    wr.run_job(cfg, JOB, ok_executor)
    assert [t[0] for t in touched] == ["rename"]                   # nothing was written inside done/ by path; the finished folder arrived whole
    assert oct((cfg.spool / "run").stat().st_mode & 0o777) == "0o700"
    assert result(cfg)["ok"] is True


def test_a_link_planted_where_the_result_goes_is_never_followed(cfg, tmp_path):
    victim = tmp_path / "runner_private.txt"
    victim.write_text("keep me")
    victim.chmod(0o600)
    submit(cfg)
    (cfg.spool / "done" / f".{JOB}.tmp").mkdir()                    # the old staging place, now unused
    (cfg.spool / "done" / f".{JOB}.tmp" / wr.RESULT_NAME).symlink_to(victim)
    wr.run_job(cfg, JOB, ok_executor)
    assert victim.read_text() == "keep me" and oct(victim.stat().st_mode & 0o777) == "0o600"
    assert result(cfg)["ok"] is True


# --------------------------------------------------------------------------- pages mode, cancellation, modes

def test_pages_mode_builds_a_pages_only_command_and_publishes_pages_json(cfg):
    submit(cfg, request={"version": 1, "mode": "pages", "max_pages": None, "timeout_seconds": 60})
    seen = {}

    def pages_executor(cmd, timeout, kill, f, cap, abort=None):
        seen["cmd"] = cmd
        f.write_bytes(frame({"pages.json": b'{"pages": 12}'}))
        return 0, ""

    wr.run_job(cfg, JOB, pages_executor)
    assert "--pages-only" in seen["cmd"] and "--max-pages" not in seen["cmd"]
    assert result(cfg)["ok"] is True and (cfg.spool / "done" / JOB / "out" / "pages.json").read_text() == '{"pages": 12}'


def test_a_pages_job_that_returns_no_pages_file_fails(cfg):
    submit(cfg, request={"version": 1, "mode": "pages", "max_pages": None, "timeout_seconds": 60})
    wr.run_job(cfg, JOB, lambda cmd, timeout, kill, f, cap, abort=None: (f.write_bytes(frame({"document.json": b"{}"})), (0, ""))[1])
    assert result(cfg)["ok"] is False


def test_an_unknown_mode_is_rejected(cfg):
    assert wr.reject_reason(cfg, submit(cfg, request={"version": 1, "mode": "rm -rf", "max_pages": None, "timeout_seconds": 60})) is not None
    with pytest.raises(ValueError):
        wr.build_command(cfg, JOB, Path("/x"), None, "rm -rf")


def test_a_job_whose_submitter_never_marked_itself_alive_is_not_run(cfg):
    submit(cfg)
    (cfg.spool / wr.ALIVE_DIR / JOB).unlink()
    called = []
    wr.run_job(cfg, JOB, lambda *a: called.append(1) or (0, ""))
    assert called == [] and result(cfg)["returncode"] == 126


def test_a_stale_liveness_mark_means_the_submitter_is_gone(cfg):
    submit(cfg)
    assert wr.submitter_alive(cfg, JOB)
    old = time.time() - wr.ALIVE_MAX_AGE_SECONDS - 5
    os.utime(cfg.spool / wr.ALIVE_DIR / JOB, (old, old))
    assert not wr.submitter_alive(cfg, JOB)
    assert not wr.submitter_alive(cfg, "e" * 32)


def test_the_container_is_killed_when_the_submitter_goes_away_mid_read():
    killed = []
    t0 = time.monotonic()
    rc, msg = wr.default_executor([sys.executable, "-c", "import time; time.sleep(60)"], 600, lambda: killed.append(1), Path(os.devnull), 1000, lambda: True)
    assert rc == 126 and killed == [1] and "went away" in msg and time.monotonic() - t0 < 10


def test_the_runner_sets_its_own_folder_modes_whatever_the_shell_umask(tmp_path):
    old = os.umask(0o077)
    try:
        c = wr.Config(spool=tmp_path / "spool", models=tmp_path)
        wr.serve(c, once=True)
    finally:
        os.umask(old)
    mode = lambda sub: oct((c.spool / sub).stat().st_mode & 0o7777)   # noqa: E731
    assert mode("incoming") == "0o2775" and mode("done") == "0o2775" and mode(wr.ALIVE_DIR) == "0o2775" and mode("work") == "0o700"


def test_a_page_count_is_not_stuck_behind_a_long_conversion(cfg):
    """serve() has two lanes: while a conversion is running, a pages job is still handled."""
    release = threading.Event()
    pages_done = threading.Event()

    def executor(cmd, timeout, kill, f, cap, abort=None):
        if "--pages-only" in cmd:
            f.write_bytes(frame({"pages.json": b'{"pages": 3}'}))
            pages_done.set()
            return 0, ""
        release.wait(20)                                         # the long conversion
        f.write_bytes(frame({"document.json": b"{}"}))
        return 0, ""

    submit(cfg, "a" * 32)                                        # a read
    t = threading.Thread(target=wr.serve, args=(cfg, 0.05, False, executor), daemon=True)
    t.start()
    try:
        deadline = time.time() + 10
        while not any((cfg.spool / "run").glob("a" * 32)) and time.time() < deadline:
            time.sleep(0.05)                                     # the read is now running
        submit(cfg, "b" * 32, request={"version": 1, "mode": "pages", "max_pages": None, "timeout_seconds": 60})
        assert pages_done.wait(10), "the page count waited behind the conversion"
        assert not (cfg.spool / "done" / ("a" * 32)).exists()    # the conversion is still going
    finally:
        release.set()


def test_the_lanes_pick_up_only_their_own_jobs(cfg):
    submit(cfg, "a" * 32)
    submit(cfg, "b" * 32, request={"version": 1, "mode": "pages", "max_pages": None, "timeout_seconds": 60})
    assert wr.pending_jobs(cfg, "read") == ["a" * 32] and wr.pending_jobs(cfg, "pages") == ["b" * 32]
    assert sorted(wr.pending_jobs(cfg)) == ["a" * 32, "b" * 32]


def test_leftover_wall_containers_from_a_dead_runner_are_stopped_at_startup(cfg):
    calls = []

    def fake(cmd, **kw):
        calls.append(cmd)
        return type("R", (), {"stdout": "abc123def456\nnot-an-id; rm -rf /\n0123456789ab\n"})()

    assert wr.kill_orphans(cfg, fake) == 2
    assert calls[0][:4] == ["docker", "ps", "-q", "--filter"] and f"label={wr.WALL_LABEL}" in calls[0]
    assert [c[-1] for c in calls[1:]] == ["abc123def456", "0123456789ab"]       # only well-formed container ids reach the kill command


def test_a_missing_docker_does_not_stop_the_runner_from_starting(cfg):
    def broken(cmd, **kw):
        raise FileNotFoundError("docker")

    assert wr.kill_orphans(cfg, broken) == 0


def test_the_heartbeat_starts_before_the_cleanup_of_a_previous_runs_containers(tmp_path, monkeypatch):
    seen = {}

    def cleanup(cfg):
        deadline = time.time() + 3
        while time.time() < deadline and not (cfg.spool / wr.HEARTBEAT_NAME).exists():
            time.sleep(0.05)
        seen["beating"] = (cfg.spool / wr.HEARTBEAT_NAME).exists()
        raise SystemExit                         # enough: the point is what was already true when the cleanup began

    monkeypatch.setattr(wr, "kill_orphans", cleanup)
    cfg = wr.Config(spool=tmp_path / "spool")
    with pytest.raises(SystemExit):
        wr.serve(cfg, interval=0.05)
    assert seen["beating"] is True


def test_a_heartbeat_that_cannot_be_written_is_reported_once_not_hidden(tmp_path, capsys):
    cfg = wr.Config(spool=tmp_path / "no-such-folder" / "spool")           # touching a file in a folder that does not exist fails
    stop = threading.Event()
    t = threading.Thread(target=wr._beat, args=(cfg, stop), daemon=True)
    monkeypatch_interval = wr.HEARTBEAT_SECONDS
    try:
        wr.HEARTBEAT_SECONDS = 0.05
        t.start()
        time.sleep(0.4)
    finally:
        stop.set()
        t.join(timeout=2)
        wr.HEARTBEAT_SECONDS = monkeypatch_interval
    err = capsys.readouterr().err
    assert err.count("could not write the heartbeat") == 1               # said once, however many times it fails


def _docker_says(n):
    return lambda *a, **k: types.SimpleNamespace(stdout=f"{n}\n", returncode=0)


@pytest.mark.parametrize("host, requested, expected", [
    (16, "auto", "4"), (4, "auto", "4"), (2, "auto", "2"), (1, "auto", "1"),     # a small host gets what it has: Docker refuses more
    (16, "8", "8"), (2, "8", "2"), (16, "1.5", "1.5"), (2, "0", "2"), (2, "-3", "2"), (16, "junk", "4"), (2, "junk", "2"),
])
def test_the_reader_cpu_limit_never_exceeds_what_the_host_has(host, requested, expected):
    assert wr.resolve_cpus(requested, runner=_docker_says(host)) == expected


def test_when_docker_cannot_say_how_many_cpus_the_host_has_the_local_count_is_used(monkeypatch):
    def broken(*a, **k):
        raise OSError("no docker")

    monkeypatch.setattr(wr.os, "cpu_count", lambda: 2)
    assert wr.resolve_cpus("auto", runner=broken) == "2"
    monkeypatch.setattr(wr.os, "cpu_count", lambda: None)
    assert wr.resolve_cpus("auto", runner=broken) == "1"
    assert wr.resolve_cpus("auto", runner=lambda *a, **k: types.SimpleNamespace(stdout="garbage", returncode=0)) == "1"


def test_orphans_are_found_by_label_never_by_name_so_the_runner_cannot_kill_itself(tmp_path):
    seen = []

    def runner(cmd, **kw):
        seen.append(cmd)
        return types.SimpleNamespace(stdout="0123456789ab\n", returncode=0)

    assert wr.kill_orphans(wr.Config(spool=tmp_path), runner=runner) == 1
    listing = seen[0]
    assert f"label={wr.WALL_LABEL}" in listing and not any(str(a).startswith("name=") for a in listing)
    assert seen[1][:2] == ["docker", "kill"] and seen[1][2] == "0123456789ab"       # only what the label query returned


def test_every_reader_container_is_labelled_and_under_compose_the_runner_s_own_name_is_not_a_reader():
    cmd = wr.build_command(wr.Config(spool=Path("/s")), JOB, Path("/s/run/x"), None)
    assert cmd[cmd.index("--label") + 1] == wr.WALL_LABEL
    own_name = "reqbot-wall-runner-1"                      # what Compose calls the runner in a project named "reqbot"
    assert own_name.startswith("reqbot-wall-")             # which is why a name match was the bug
    assert wr.container_name(JOB).startswith("reqbot-wall-") and wr.WALL_LABEL not in own_name


def test_published_results_are_handed_to_the_apps_group(cfg, monkeypatch):
    """The app image runs as an unprivileged user; the runner gives it the shared folders and the finished result by group (best effort, never fatal)."""
    cfg.gid = os.getgid()
    calls = []
    real = os.chown
    monkeypatch.setattr(wr.os, "chown", lambda p, u, g, **kw: (calls.append((Path(p), g)), real(p, u, g, **kw))[1])
    wr.serve(cfg, once=True)
    shared = {p.name for p, g in calls if g == cfg.gid}
    assert {"incoming", "done", wr.ALIVE_DIR} <= shared and "work" not in shared    # work/ stays the runner's own
    calls.clear()
    submit(cfg)
    wr.run_job(cfg, JOB, ok_executor)
    names = {p.name for p, g in calls if g == cfg.gid}
    assert {"result.json", "document.json", "hidden_text.json"} <= names


def test_giving_a_file_to_the_group_never_crashes_when_the_runner_is_not_allowed(cfg, tmp_path, monkeypatch):
    cfg.gid = 54321

    def deny(*a, **k):
        raise PermissionError

    monkeypatch.setattr(wr.os, "chown", deny)
    f = tmp_path / "x"
    f.write_text("x")
    wr._share(cfg, f)       # no exception


def test_the_runner_waits_for_the_guards_socket_file_and_gives_up_after_the_deadline(tmp_path, monkeypatch):
    sock = tmp_path / "docker.sock"
    monkeypatch.setenv("DOCKER_HOST", f"unix://{sock}")
    threading.Timer(0.3, sock.touch).start()
    t0 = time.time()
    wr.wait_for_docker(timeout=5)
    assert sock.exists() and time.time() - t0 < 4
    monkeypatch.setenv("DOCKER_HOST", f"unix://{tmp_path / 'never.sock'}")
    t0 = time.time()
    wr.wait_for_docker(timeout=0.5)
    assert 0.4 < time.time() - t0 < 3
    monkeypatch.delenv("DOCKER_HOST")
    wr.wait_for_docker(timeout=5)       # no guard configured: no waiting
