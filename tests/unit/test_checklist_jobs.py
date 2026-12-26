"""Public checklist jobs in the job service (docs/plans/PUBLIC_CHECKLIST_PLAN.md, step 2): limits, states, one-time download, expiry."""
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import scratch
from services import job_service as js
from services.job_service import JobAlreadyQueued, JobQueueFull, JobStore


@pytest.fixture
def env(tmp_path, monkeypatch):
    processed = tmp_path / "processed"
    processed.mkdir()
    monkeypatch.delenv(scratch.ENV_DIR, raising=False)
    monkeypatch.delenv(scratch.ENV_RESULT_SECONDS, raising=False)
    monkeypatch.delenv("REQBOT_CHECKLIST_MAX_WAITING", raising=False)
    cfg = SimpleNamespace(processed_dir_path=lambda: processed, ollama_url="http://o:1", extraction_model="m", qdrant_url="")
    store = JobStore(processed / ".jobs")
    return SimpleNamespace(cfg=cfg, store=store, processed=processed, root=scratch.root(processed))


def _upload(env):
    d = scratch.make_job_dir(env.root)
    (d / "upload.pdf").write_bytes(b"%PDF-1.4 test")
    return d


def _queue(env, submitter="alice@example.mil"):
    return js.enqueue_checklist(_upload(env), store=env.store, cfg=env.cfg, submitter=submitter)


def _run_as(env, job, body):
    """Run the queued job with a tiny stand-in for `checklist-run` that executes `body` in the job folder."""
    folder = job["params"]["job_dir"]
    path = env.store._path(job["id"])
    data = json.loads(path.read_text())
    data["argv"] = [sys.executable, "-c", f"import os; os.chdir({folder!r}); {body}"]
    data["requires"] = {}
    path.write_text(json.dumps(data))
    js.JobRunner(env.store).run_pending_once()
    return env.store.get(job["id"])


def test_a_queued_checklist_has_a_fixed_command_no_file_name_and_only_a_digest_of_the_submitter(env):
    job = _queue(env)
    assert job["kind"] == "checklist" and job["title"] == "Checklist from an uploaded PDF"
    assert job["argv"][2] == "checklist-run" and job["argv"][3].endswith("upload.pdf")
    blob = json.dumps(job)
    assert "alice" not in blob and len(job["params"]["submitter"]) == 16


def test_only_a_job_folder_the_service_made_can_be_queued(env, tmp_path):
    for bad in (tmp_path, env.root, env.root / "job-nothere"):
        with pytest.raises(ValueError):
            js.enqueue_checklist(bad, store=env.store, cfg=env.cfg)
    other = tmp_path / "elsewhere" / "job-abc"
    other.mkdir(parents=True)
    (other / "upload.pdf").write_bytes(b"%PDF")
    with pytest.raises(ValueError):
        js.enqueue_checklist(other, store=env.store, cfg=env.cfg)       # right name, wrong place
    empty = scratch.make_job_dir(env.root)
    with pytest.raises(ValueError):
        js.enqueue_checklist(empty, store=env.store, cfg=env.cfg)        # no upload in it


def test_one_active_checklist_per_submitter_and_a_cap_on_how_many_wait(env, monkeypatch):
    _queue(env, "a")
    with pytest.raises(JobAlreadyQueued):
        _queue(env, "a")
    for who in ("b", "c", "d", "e"):
        _queue(env, who)                                                 # five waiting now
    with pytest.raises(JobQueueFull):
        _queue(env, "f")
    monkeypatch.setenv("REQBOT_CHECKLIST_MAX_WAITING", "6")
    _queue(env, "f")                                                     # the limit is a setting


def test_a_job_that_makes_a_workbook_is_ready_and_the_download_works_exactly_once(env):
    job = _queue(env)
    done = _run_as(env, job, "open('result.xlsx','wb').write(b'PK-workbook'); os.remove('upload.pdf')")
    assert done["state"] == "succeeded" and js.checklist_status(done)["state"] == "ready"
    assert js.take_checklist_result(job["id"], store=env.store, cfg=env.cfg) == b"PK-workbook"
    assert js.take_checklist_result(job["id"], store=env.store, cfg=env.cfg) is None       # second request: nothing
    assert env.store.get(job["id"]) is None and not Path(job["params"]["job_dir"]).exists()
    assert not env.store.log_path(job["id"]).exists()                    # the record and the log are gone too


def test_a_refused_pdf_shows_its_plain_reason_and_nothing_else(env):
    job = _queue(env)
    done = _run_as(env, job, "open('reason.txt','w').write('Rejected: this PDF contains text a reader cannot see.\\n'); raise SystemExit(1)")
    status = js.checklist_status(done)
    assert status == {"state": "failed", "reason": "Rejected: this PDF contains text a reader cannot see."}
    assert js.take_checklist_result(job["id"], store=env.store, cfg=env.cfg) is None


def test_a_failure_without_a_reason_never_exposes_the_job_error_or_log(env):
    job = _queue(env)
    done = _run_as(env, job, "import sys; print('The model machine (Ollama) did not answer at http://10.1.2.3:11434', file=sys.stderr); raise SystemExit(3)")
    assert "10.1.2.3" in done["error"]                                   # the record has it (admins can see it) ...
    status = js.checklist_status(done)
    assert status["state"] == "failed" and "10.1.2.3" not in json.dumps(status) and "try again" in status["reason"]


def test_the_status_of_waiting_cancelled_and_interrupted_jobs(env):
    job = _queue(env)
    assert js.checklist_status(job) == {"state": "queued"}               # without the store it cannot know who is ahead
    folder = Path(job["params"]["job_dir"])
    env.store.cancel(job["id"])
    assert not folder.exists()                                           # cancelling deletes the upload at once
    assert js.checklist_status(env.store.get(job["id"]))["reason"] == "This job was cancelled."
    assert "restarted" in js.checklist_status({"state": "interrupted", "params": {"job_dir": str(folder)}})["reason"]


def test_a_workbook_nobody_collects_is_reported_expired_after_the_result_time(env):
    job = _queue(env)
    done = _run_as(env, job, "open('result.xlsx','wb').write(b'PK'); os.remove('upload.pdf')")
    assert js.checklist_status(done)["state"] == "ready"
    later = time.time() + scratch.result_seconds() + 10
    assert js.checklist_status(done, now=later) == {"state": "expired", "reason": "This checklist is no longer available."}


def test_a_workbook_nobody_collects_is_swept_with_its_record(env):
    job = _queue(env)
    _run_as(env, job, "open('result.xlsx','wb').write(b'PK'); os.remove('upload.pdf')")
    folder = Path(job["params"]["job_dir"])
    fresh = _queue(env, "someone-else")
    _run_as(env, fresh, "open('result.xlsx','wb').write(b'PK'); os.remove('upload.pdf')")
    old = time.time() - 7200
    for p in (folder / "result.xlsx", folder):
        os.utime(p, (old, old))
    assert js.sweep_checklists(env.store, env.cfg) == 1
    assert not folder.exists() and env.store.get(job["id"]) is None
    assert Path(fresh["params"]["job_dir"]).exists() and env.store.get(fresh["id"]) is not None     # a fresh result is kept


def test_the_sweep_leaves_waiting_and_running_jobs_alone_however_old(env):
    job = _queue(env)
    folder = Path(job["params"]["job_dir"])
    old = time.time() - 7200
    for p in (folder / "upload.pdf", folder):
        os.utime(p, (old, old))
    assert js.sweep_checklists(env.store, env.cfg) == 0
    assert folder.exists() and env.store.get(job["id"]) is not None


def test_a_job_whose_folder_is_already_gone_loses_its_record_in_the_sweep(env):
    job = _queue(env)
    done = _run_as(env, job, "raise SystemExit(1)")
    scratch.wipe(done["params"]["job_dir"])
    js.sweep_checklists(env.store, env.cfg)
    assert env.store.get(job["id"]) is None


def test_asking_for_the_result_of_a_job_that_is_not_a_checklist_gets_nothing(env):
    other = env.store.enqueue("ingest", [sys.executable, "-c", "pass"], title="x")
    assert js.take_checklist_result(other["id"], store=env.store, cfg=env.cfg) is None
    assert js.take_checklist_result("not-a-job-id", store=env.store, cfg=env.cfg) is None


def test_a_public_checklist_cannot_be_retried(env):
    job = _queue(env)
    done = _run_as(env, job, "raise SystemExit(1)")
    with pytest.raises(ValueError, match="submit the file again"):
        env.store.retry(done["id"])
    queued = _queue(env, "other")
    env.store.cancel(queued["id"])
    with pytest.raises(ValueError, match="submit the file again"):
        env.store.retry(queued["id"])


def test_old_results_are_swept_on_their_own_timer_while_a_long_job_is_running(env, monkeypatch):
    import threading
    monkeypatch.setattr(js, "SWEEP_SECONDS", 0.2)
    gone = _queue(env, "old-one")
    _run_as(env, gone, "open('result.xlsx','wb').write(b'PK'); os.remove('upload.pdf')")
    folder = Path(gone["params"]["job_dir"])
    old = time.time() - 7200
    for p in (folder / "result.xlsx", folder):
        os.utime(p, (old, old))
    long_job = env.store.enqueue("ingest", [sys.executable, "-c", "import time; time.sleep(4)"], title="long")
    stop = threading.Event()
    runner = js.JobRunner(env.store, cfg=env.cfg)
    t = threading.Thread(target=runner.run_forever, args=(stop,), kwargs={"poll": 0.1}, daemon=True)
    t.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and (folder.exists() or env.store.get(long_job["id"])["state"] != "running"):   # the sweep can come before the long job has started
            time.sleep(0.05)
        assert not folder.exists()                                                # swept, although the long job was still running
        assert env.store.get(long_job["id"])["state"] == "running"
    finally:
        stop.set()
        runner.shutdown()
        t.join(timeout=10)


def _queue_pages(env, who, pages):
    return js.enqueue_checklist(_upload(env), store=env.store, cfg=env.cfg, submitter=who, pages=pages)


def test_a_waiting_checklist_is_told_its_place_and_a_rough_wait(env):
    a, b, c = _queue_pages(env, "a", 10), _queue_pages(env, "b", 20), _queue_pages(env, "c", 5)
    est = js.checklist_estimate_seconds
    assert js.checklist_status(a, store=env.store) == {"state": "queued", "position": 1, "estimate_seconds": est(10)}
    assert js.checklist_status(b, store=env.store) == {"state": "queued", "position": 2, "estimate_seconds": est(10) + est(20)}
    assert js.checklist_status(c, store=env.store) == {"state": "queued", "position": 3, "estimate_seconds": est(10) + est(20) + est(5)}


def test_a_running_job_ahead_counts_and_another_kind_of_job_ahead_removes_the_estimate_but_not_the_place(env):
    ingest = env.store.enqueue("ingest", [sys.executable, "-c", "pass"], title="an admin's ingest")
    job = _queue_pages(env, "a", 10)
    out = js.checklist_status(job, store=env.store)
    assert out == {"state": "queued", "position": 2}                      # no time can be promised behind an ingest of unknown length
    with env.store._locked():
        j = env.store.get(ingest["id"])
        j.update(state="succeeded")
        env.store._write(j)
    assert js.checklist_status(job, store=env.store)["position"] == 1


def test_the_estimate_is_a_fixed_start_up_plus_a_time_per_page_and_both_are_settings(monkeypatch):
    monkeypatch.delenv("REQBOT_CHECKLIST_SECONDS_FIXED", raising=False)
    monkeypatch.delenv("REQBOT_CHECKLIST_SECONDS_PER_PAGE", raising=False)
    assert js.checklist_estimate_seconds(3) == 24 and js.checklist_estimate_seconds(22) == 91     # close to the measured 24 s and 89 s
    assert js.checklist_estimate_seconds(0) == 14 and js.checklist_estimate_seconds(None) == 14
    monkeypatch.setenv("REQBOT_CHECKLIST_SECONDS_FIXED", "30")
    monkeypatch.setenv("REQBOT_CHECKLIST_SECONDS_PER_PAGE", "10")
    assert js.checklist_estimate_seconds(5) == 80
    monkeypatch.setenv("REQBOT_CHECKLIST_SECONDS_PER_PAGE", "junk")
    assert js.checklist_estimate_seconds(5) == 48                                  # a junk value falls back to the default 3.5 s per page


@pytest.mark.parametrize("progress, step, percent", [
    (None, "Starting", 3), ({"step": "reading"}, "Reading the document", 5), ({"step": "chunking"}, "Splitting it into sections", 15),
    ({"step": "finding"}, "Finding the requirements", 20), ({"step": "finding", "done": 0, "total": 10}, "Finding the requirements", 20),
    ({"step": "finding", "done": 5, "total": 10}, "Finding the requirements", 50), ({"step": "finding", "done": 99, "total": 10}, "Finding the requirements", 80),
    ({"step": "checking"}, "Checking the results", 85), ({"step": "totals"}, "Finishing up", 92), ({"step": "building"}, "Building the checklist", 96),
    ({"step": "something-new"}, "Starting", 3),
])
def test_a_running_checklist_reports_plain_words_and_a_percent(env, progress, step, percent):
    job = {**_queue_pages(env, "a", 10), "state": "running", "progress": progress}
    out = js.checklist_status(job)
    assert out["step"] == step and out["percent"] == percent and out["estimate_seconds_left"] == int(js.checklist_estimate_seconds(10) * (100 - percent) / 100)
