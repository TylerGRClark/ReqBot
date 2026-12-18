"""A job held for a decision about hidden text: how it shows, who may approve it, and that approval is the only thing that changes on the retry."""
import json
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core import access
from services import job_service as js
from services.job_service import JobStore

DIGEST = "ab" * 32


def _held_job(store, code=js.HELD_EXIT_CODE, digest=DIGEST):
    run_dir = store.dir.parent / f"run_{uuid.uuid4().hex[:6]}"
    run_dir.mkdir(parents=True)
    if digest:  # what `reqbot ingest` leaves behind when it holds a file
        (run_dir / "hidden_text_hold.json").write_text(json.dumps({"sha256": digest}))
    job = store.enqueue("ingest", [sys.executable, "-c", f"import sys; sys.exit({code})"], title="Ingest a.pdf", run_dir=str(run_dir))
    js.JobRunner(store).run_pending_once()
    return store.get(job["id"])


def test_a_job_that_exits_with_the_held_code_shows_as_held_for_review(tmp_path):
    store = JobStore(tmp_path / ".jobs")
    job = _held_job(store)
    assert job["state"] == "failed" and js.summarize(job)["held_for_review"] is True
    assert js.summarize(_held_job(store, 1))["held_for_review"] is False


def test_approving_a_held_job_requeues_it_with_the_approval_and_nothing_else_changed(tmp_path):
    store = JobStore(tmp_path / ".jobs")
    job = _held_job(store)
    new = store.approve_held(job["id"])
    assert new["argv"] == job["argv"] and new["run_dir"] == job["run_dir"] and new["retry_of"] == job["id"]
    assert new["env"].get("REQBOT_HIDDEN_TEXT_APPROVED") == DIGEST and job["env"].get("REQBOT_HIDDEN_TEXT_APPROVED") is None


def test_only_a_held_job_can_be_approved(tmp_path):
    store = JobStore(tmp_path / ".jobs")
    with pytest.raises(ValueError):
        store.approve_held(_held_job(store, 1)["id"])
    with pytest.raises(ValueError):
        store.approve_held("JOB-20260101-000000-abcdef")


@pytest.mark.parametrize("bad", ["", "1", "../../etc", "AB" * 32, "ab" * 31])
def test_a_missing_or_malformed_record_of_the_held_file_blocks_approval(tmp_path, bad):
    store = JobStore(tmp_path / ".jobs")
    with pytest.raises(ValueError, match="no record"):
        store.approve_held(_held_job(store, digest=bad)["id"])


def test_a_later_run_in_the_same_folder_cannot_change_what_approving_the_first_job_means(tmp_path):
    store = JobStore(tmp_path / ".jobs")
    first = _held_job(store)
    # a plain retry runs in the same folder, the file was replaced, and the new run holds it again with its own digest
    (tmp_path / Path(first["run_dir"]).name / "hidden_text_hold.json").write_text(json.dumps({"sha256": "cd" * 32}))
    assert store.approve_held(first["id"])["env"]["REQBOT_HIDDEN_TEXT_APPROVED"] == DIGEST


def test_a_plain_retry_never_carries_the_approval(tmp_path):
    store = JobStore(tmp_path / ".jobs")
    job = _held_job(store)
    assert "REQBOT_HIDDEN_TEXT_APPROVED" not in store.retry(job["id"])["env"]


def test_the_approval_route_is_admin_only_and_refuses_a_job_that_is_not_held(tmp_path, monkeypatch):
    from api.app import app
    store = JobStore(tmp_path / ".jobs")
    monkeypatch.setattr(js, "default_store", lambda *a, **k: store)
    monkeypatch.setattr(access, "ACCESS_PATH", tmp_path / "access.json")
    monkeypatch.delenv(access.ENV_ADMIN_TOKEN, raising=False)
    token, _ = access.create_admin_token()
    client = TestClient(app)
    held, other = _held_job(store), _held_job(store, 1)
    url = "/api/jobs/{}/approve-hidden-text"
    assert client.post(url.format(held["id"])).status_code == 401
    h = {"Authorization": f"Bearer {token}"}
    assert client.post(url.format(other["id"]), headers=h).status_code == 409
    r = client.post(url.format(held["id"]), headers=h)
    assert r.status_code == 202 and r.json()["state"] == "queued"


# -- the whole way from the reader to the exit code (the held error must not be turned into a plain failure on the way) --

def _pipeline_raising(error, tmp_path):
    from unittest.mock import patch

    from pipeline import run_pipeline
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    with patch("pipeline.run_pipeline._docling_available", return_value=True), patch("pipeline.section_parser.run", side_effect=error):
        return run_pipeline.run(str(pdf), str(tmp_path))


def test_the_held_error_keeps_its_type_through_the_pipeline(tmp_path):
    from pipeline.sealed_read import HiddenTextHeld
    with pytest.raises(HiddenTextHeld) as e:
        _pipeline_raising(HiddenTextHeld("Held for review: x", held=True), tmp_path)
    assert e.value.held is True


def test_an_ordinary_reader_failure_is_still_a_plain_runtime_error(tmp_path):
    from pipeline.sealed_read import HiddenTextHeld
    with pytest.raises(RuntimeError) as e:
        _pipeline_raising(RuntimeError("boom"), tmp_path)
    assert not isinstance(e.value, HiddenTextHeld) and "failed" in str(e.value)


@pytest.mark.parametrize("held, code", [(True, js.HELD_EXIT_CODE), (False, 1)])
def test_ingest_exits_with_the_held_code_only_when_an_admin_may_decide(tmp_path, held, code):
    from types import SimpleNamespace
    from unittest.mock import patch

    from cli.reqbot import cmd_ingest
    from pipeline.sealed_read import HiddenTextHeld
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    args = SimpleNamespace(pdf=str(pdf), output_dir=str(tmp_path / "out"), model="m", extraction_model=None, max_chunks=None, no_index=True, profile="cybersecurity",
                           ollama_url="http://o:1", qdrant_url="http://q:1")
    with patch("pipeline.run_pipeline.run", side_effect=HiddenTextHeld("msg", held=held, sha256=DIGEST)):
        assert cmd_ingest(args) == code
    record = tmp_path / "out" / "hidden_text_hold.json"
    assert record.is_file() == held   # only a held file leaves the record an approval is checked against
    if held:
        assert json.loads(record.read_text()) == {"sha256": DIGEST}
