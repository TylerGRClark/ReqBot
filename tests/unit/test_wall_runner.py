"""deploy/wall_runner.py: the standalone helper that runs untrusted PDFs in a sealed container. Docker is never called here: a fake executor stands in."""
import importlib.util
import json
import os
import sys
import time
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
    return d


def result(cfg, job_id=JOB):
    return json.loads((cfg.spool / "done" / job_id / wr.RESULT_NAME).read_text())


def ok_executor(cmd, timeout, kill):
    out = Path([cmd[i + 1] for i, a in enumerate(cmd) if a == "-v"][2].split(":")[0])     # the /out mount's host folder
    (out / "document.json").write_text("{}")
    (out / "hidden_text.json").write_text('{"pages_checked": 1, "findings": []}')
    (out / "extra_file.bin").write_bytes(b"not on the list")
    (out / "link.json").symlink_to("/etc/passwd")
    return 0, ""


# --------------------------------------------------------------------------- the container command

def test_the_container_command_is_a_fixed_sealed_template(cfg, tmp_path):
    cmd = wr.build_command(cfg, JOB, tmp_path / "in", tmp_path / "out", 7)
    joined = " ".join(cmd)
    for flag in ("--network none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges", "--user 65534:65534", "--memory-swap 8g", "--pids-limit 512"):
        assert flag in joined
    assert "docker.sock" not in joined and "--privileged" not in joined and "--volumes-from" not in joined and "--device" not in joined
    mounts = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-v"]
    assert len(mounts) == 3 and mounts[0].endswith(":/models:ro") and mounts[1].endswith(":/in:ro") and mounts[2].endswith(":/out:rw")
    assert cmd[-6:] == ["-m", "pipeline.sealed_read", "/in/document.pdf", "/out/document.json", "--max-pages", "7"]
    assert "HF_HUB_OFFLINE=1" in cmd and "DOCLING_ARTIFACTS_PATH=/models" in cmd


def test_nothing_from_a_request_can_reach_the_command_except_a_bounded_number(cfg, tmp_path):
    with pytest.raises(ValueError):
        wr.build_command(cfg, "../../etc; rm -rf /", tmp_path / "in", tmp_path / "out", None)
    cmd = wr.build_command(cfg, JOB, tmp_path / "in", tmp_path / "out", None)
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

def test_a_job_runs_and_only_the_two_named_outputs_come_back(cfg):
    submit(cfg)
    wr.run_job(cfg, JOB, ok_executor)
    assert result(cfg)["ok"] is True
    out = sorted(p.name for p in (cfg.spool / "done" / JOB / "out").iterdir())
    assert out == ["document.json", "hidden_text.json"]              # the extra file and the symlink were dropped
    assert not (cfg.spool / "work" / JOB).exists() and not (cfg.spool / "incoming" / JOB).exists()


def test_the_pdf_is_mounted_read_only_and_alone(cfg):
    seen = {}

    def spy(cmd, timeout, kill):
        in_dir = Path([cmd[i + 1] for i, a in enumerate(cmd) if a == "-v"][1].split(":")[0])
        seen["files"] = sorted(p.name for p in in_dir.iterdir())
        seen["mode"] = oct(os.stat(in_dir / wr.INPUT_NAME).st_mode & 0o777)
        return 1, "failed"

    submit(cfg)
    wr.run_job(cfg, JOB, spy)
    assert seen["files"] == ["document.pdf"] and seen["mode"] == "0o644"


def test_a_failed_container_is_reported_with_its_message_and_no_outputs(cfg):
    submit(cfg)
    wr.run_job(cfg, JOB, lambda cmd, timeout, kill: (1, "Traceback...\nRuntimeError: boom\x1b[31m"))
    r = result(cfg)
    assert r["ok"] is False and r["returncode"] == 1 and "boom" in r["stderr_tail"] and "\x1b" not in r["stderr_tail"]
    assert list((cfg.spool / "done" / JOB / "out").iterdir()) == []


def test_a_container_that_exits_zero_without_a_document_is_a_failure(cfg):
    submit(cfg)
    wr.run_job(cfg, JOB, lambda cmd, timeout, kill: (0, ""))
    assert result(cfg)["ok"] is False


def test_a_rejected_job_gets_a_result_so_the_app_does_not_wait_forever(cfg):
    d = submit(cfg)
    (d / "extra.txt").write_text("x")
    called = []
    wr.run_job(cfg, JOB, lambda *a: called.append(1) or (0, ""))
    assert result(cfg)["ok"] is False and called == []


def test_a_crash_inside_the_runner_still_publishes_a_result(cfg):
    submit(cfg)

    def boom(cmd, timeout, kill):
        raise RuntimeError("docker went away")

    wr.run_job(cfg, JOB, boom)
    r = result(cfg)
    assert r["ok"] is False and "RuntimeError" in r["stderr_tail"]


def test_the_timeout_is_capped_and_the_container_is_the_thing_that_gets_killed(cfg):
    submit(cfg, request={"version": 1, "max_pages": None, "timeout_seconds": 10 ** 6})
    seen = {}

    def spy(cmd, timeout, kill):
        seen["timeout"] = timeout
        return 124, "ran too long"

    wr.run_job(cfg, JOB, spy)
    assert seen["timeout"] == cfg.max_timeout + 30 and result(cfg)["returncode"] == 124


def test_the_default_executor_kills_the_container_on_timeout():
    killed = []
    rc, msg = wr.default_executor([sys.executable, "-c", "import time; time.sleep(30)"], 0.5, lambda: killed.append("container"))
    assert rc == 124 and killed == ["container"] and "stopped" in msg


def test_a_reader_that_floods_its_error_output_cannot_fill_the_runners_memory():
    flood = "import sys\nfor _ in range(20):\n    sys.stderr.write('x' * 1000000)\nsys.stderr.write('THE END')\n"
    rc, err = wr.default_executor([sys.executable, "-c", flood], 60, lambda: None)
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

    def spy(cmd, timeout, kill):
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

    def big(cmd, timeout, kill):
        out = Path([cmd[i + 1] for i, a in enumerate(cmd) if a == "-v"][2].split(":")[0])
        (out / "document.json").write_text("x" * 50)
        return 0, ""

    wr.run_job(cfg, JOB, big)
    r = result(cfg)
    assert r["ok"] is False and "limit" in r["stderr_tail"] and list((cfg.spool / "done" / JOB / "out").iterdir()) == []


def test_a_failed_copy_leaks_no_file_handles(tmp_path):
    src = tmp_path / "a.bin"
    src.write_bytes(b"x" * 10)
    dst = tmp_path / "b.bin"
    dst.write_bytes(b"already here")
    before = len(os.listdir("/proc/self/fd"))
    for _ in range(20):
        with pytest.raises(FileExistsError):
            wr.copy_regular(src, dst, 100)
        with pytest.raises(ValueError):
            wr.copy_regular(src, tmp_path / "c.bin", 5)
        (tmp_path / "c.bin").unlink(missing_ok=True)
    assert len(os.listdir("/proc/self/fd")) <= before
