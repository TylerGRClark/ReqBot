"""Callbacks of the public checklist interface (docs/plans/PUBLIC_CHECKLIST_PLAN.md, step 5): only to hosts an operator listed, never content, never a redirect."""
import http.server
import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from core import service_keys as sk
from services import job_service as js
from tests.unit.test_public_checklists_api import (  # noqa: F401  (the fixture below builds on the same pieces)
    Env,
    tiny_pdf,
)

# -- the address rules ------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def keys(tmp_path, monkeypatch):
    monkeypatch.setattr(sk, "KEYS_PATH", tmp_path / "service_keys.json")
    monkeypatch.delenv(sk.ENV_KEYS, raising=False)


def test_only_an_https_address_on_a_listed_host_is_accepted():
    sk.add("site", ["results.example.mil"])
    ok = sk.check_callback_url("site", "https://Results.Example.MIL/hooks/reqbot?x=1#frag")
    assert ok == "https://results.example.mil/hooks/reqbot?x=1"
    assert sk.check_callback_url("site", "https://results.example.mil:443/a") == "https://results.example.mil/a"
    for bad in ("http://results.example.mil/a",                     # not https
                "https://other.example.mil/a",                      # not listed
                "https://sub.results.example.mil/a",                # a sub-domain is not the listed host
                "https://results.example.mil.evil.com/a",
                "https://user:pw@results.example.mil/a",            # credentials in the address
                "https://results.example.mil:8443/a",               # another port
                "ftp://results.example.mil/a", "//results.example.mil/a", "results.example.mil/a", "https:///a",
                "https://results.example.mil/a b", "https://results.example.mil/é", "https://results.example.mil/" + "a" * 600, "", None):
        assert sk.check_callback_url("site", bad) is None, bad
    assert sk.check_callback_url("nobody", "https://results.example.mil/a") is None


def test_a_key_with_no_listed_hosts_can_call_nobody():
    sk.add("plain")
    assert sk.check_callback_url("plain", "https://anything.example.mil/a") is None


# -- the interface ----------------------------------------------------------------------------------------------

@pytest.fixture
def env(tmp_path, monkeypatch):
    from core import access, scratch
    processed = tmp_path / "processed"
    processed.mkdir()
    monkeypatch.setenv("REQBOT_PROCESSED_DIR", str(processed))
    for name in (scratch.ENV_DIR, scratch.ENV_RESULT_SECONDS, "REQBOT_CHECKLIST_MAX_WAITING", "REQBOT_CHECKLIST_MAX_PAGES", "REQBOT_PUBLIC_CHECKLISTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(access, "FAILED_ATTEMPT_DELAY_SECONDS", 0)
    e = Env(tmp_path, sk.add("with-hosts", ["results.example.mil"]), sk.add("no-hosts"))
    return e


def test_a_submission_may_name_a_callback_on_a_listed_host_and_its_own_reference(env):
    r = env.submit(headers={"X-Callback-Url": "https://results.example.mil/hook", "X-Callback-Ref": "order-77"})
    assert r.status_code == 202
    params = env.store.list_jobs()[0]["params"]
    assert params["callback_url"] == "https://results.example.mil/hook" and params["callback_ref"] == "order-77"


def test_a_bad_or_unlisted_callback_is_refused_before_anything_is_stored(env):
    r = env.submit(headers={"X-Callback-Url": "https://evil.example.com/hook"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "bad_callback"
    r = env.submit(headers={"X-Callback-Url": "http://results.example.mil/hook"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "bad_callback"
    r = env.c.post("/api/v1/checklists", content=tiny_pdf(), headers={**env.other, "X-Callback-Url": "https://results.example.mil/hook"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "callbacks_not_allowed"
    assert env.folders() == [] and env.store.list_jobs() == []


def test_a_submission_without_a_callback_is_unchanged(env):
    assert env.submit().status_code == 202
    assert env.store.list_jobs()[0]["params"]["callback_url"] == ""


# -- what is sent -----------------------------------------------------------------------------------------------

class FakePost:
    def __init__(self, ok=True):
        self.calls, self.ok = [], ok

    def __call__(self, url, body, *, timeout):
        self.calls.append((url, body, timeout))
        return self.ok


def _job(state="succeeded", url="https://results.example.mil/hook", key="with-hosts", ref="order-77", folder=None):
    return {"id": "JOB-20260101-000000-abcdef", "kind": "checklist", "state": state, "params": {"callback_url": url, "callback_ref": ref, "key": key, "job_dir": str(folder or "/nonexistent/x")}}


def test_the_callback_is_one_post_with_only_the_reference_and_the_state(tmp_path):
    sk.add("with-hosts", ["results.example.mil"])
    folder = tmp_path / "job-x"
    folder.mkdir()
    (folder / "result.xlsx").write_bytes(b"PK")
    post = FakePost()
    assert js.send_checklist_callback(_job(folder=folder), post=post) is True
    (url, body, timeout), = post.calls
    assert url == "https://results.example.mil/hook" and timeout == js.CALLBACK_TIMEOUT_SECONDS
    assert json.loads(body) == {"ref": "order-77", "state": "ready"}


def test_a_failed_job_calls_back_with_failed_and_nothing_else(tmp_path):
    sk.add("with-hosts", ["results.example.mil"])
    folder = tmp_path / "job-y"
    folder.mkdir()
    (folder / "reason.txt").write_text("Rejected: hidden text.")
    post = FakePost()
    js.send_checklist_callback(_job(state="failed", folder=folder), post=post)
    assert json.loads(post.calls[0][1]) == {"ref": "order-77", "state": "failed"}      # the reason is fetched with the status, not pushed


def test_nothing_is_sent_when_the_key_is_revoked_the_host_is_removed_or_there_is_no_address():
    opener = FakePost()
    assert js.send_checklist_callback(_job(), post=opener) is False                         # no such key
    sk.add("with-hosts", ["results.example.mil"])
    assert js.send_checklist_callback(_job(url=""), post=opener) is False
    assert js.send_checklist_callback(_job(url="https://elsewhere.example.com/x"), post=opener) is False
    assert js.send_checklist_callback({**_job(), "kind": "ingest"}, post=opener) is False
    sk.revoke("with-hosts")
    assert js.send_checklist_callback(_job(), post=opener) is False
    assert opener.calls == []


# -- the real network behaviour ---------------------------------------------------------------------------------

class Server:
    def __init__(self, handler_body):
        outer = self
        outer.hits = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                outer.hits.append(self.path)
                handler_body(self)

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, path="/hook"):
        return f"http://127.0.0.1:{self.port}{path}"

    def stop(self):
        self.httpd.shutdown()


def test_a_2xx_answer_is_success_and_a_5xx_is_not():
    ok, bad = Server(lambda h: (h.send_response(204), h.end_headers())), Server(lambda h: (h.send_response(500), h.end_headers()))
    try:
        assert js._post_callback(ok.url(), b"{}") is True
        assert js._post_callback(bad.url(), b"{}") is False
    finally:
        ok.stop()
        bad.stop()


def test_a_redirect_is_never_followed():
    target = Server(lambda h: (h.send_response(204), h.end_headers()))
    redirector = Server(lambda h: (h.send_response(302), h.send_header("Location", target.url("/internal")), h.end_headers()))
    try:
        assert js._post_callback(redirector.url(), b"{}") is False
        time.sleep(0.2)
        assert target.hits == []                                    # the address the redirect named was never called
    finally:
        redirector.stop()
        target.stop()


def test_a_server_that_never_answers_is_given_up_on_quickly():
    stuck = Server(lambda h: time.sleep(3))
    try:
        t0 = time.time()
        assert js._post_callback(stuck.url(), b"{}", timeout=0.5) is False
        assert time.time() - t0 < 2.5
    finally:
        stuck.stop()


def test_a_server_that_trickles_its_answer_is_cut_off_at_the_overall_deadline():
    def trickle(h):
        for _ in range(60):                       # one byte every 50 ms: every single read is "fast", but the answer never completes
            h.wfile.write(b"H")
            h.wfile.flush()
            time.sleep(0.05)

    slow = Server(trickle)
    try:
        t0 = time.time()
        assert js._post_callback(slow.url(), b"{}", timeout=0.6) is False
        assert time.time() - t0 < 1.5            # not the 3 seconds the trickle would last
    finally:
        slow.stop()


def test_an_unreachable_host_is_just_a_failure():
    assert js._post_callback("http://127.0.0.1:9/hook", b"{}", timeout=0.5) is False


# -- when it happens --------------------------------------------------------------------------------------------

@pytest.fixture
def world(tmp_path, monkeypatch):
    from core import scratch
    processed = tmp_path / "processed"
    processed.mkdir()
    cfg = SimpleNamespace(processed_dir_path=lambda: processed, ollama_url="http://o:1", extraction_model="m", qdrant_url="")
    store = js.JobStore(processed / ".jobs")
    sent = []
    monkeypatch.setattr(js, "send_checklist_callback", lambda job, **kw: sent.append((job["state"], job["id"])))

    def queue(url="https://results.example.mil/hook", who="s", body="open('result.xlsx','wb').write(b'PK')"):
        folder = scratch.make_job_dir(scratch.root(processed))
        (folder / "upload.pdf").write_bytes(b"%PDF-1.4")
        job = js.enqueue_checklist(folder, store=store, cfg=cfg, submitter=who, key_name="k", callback_url=url, callback_ref="r")
        path = store._path(job["id"])
        data = json.loads(path.read_text())
        data["argv"] = [sys.executable, "-c", f"import os; os.chdir({str(folder)!r}); {body}"]
        data["requires"] = {}
        path.write_text(json.dumps(data))
        return job

    def wait_for(n):
        deadline = time.time() + 3
        while time.time() < deadline and len(sent) < n:
            time.sleep(0.02)
        time.sleep(0.1)
        return list(sent)

    return SimpleNamespace(store=store, queue=queue, sent=sent, wait_for=wait_for)


def test_a_finished_job_calls_back_once_and_a_job_without_an_address_or_of_another_kind_does_not(world):
    world.queue(url="", who="a")
    js.JobRunner(world.store).run_pending_once()
    other = world.store.enqueue("ingest", [sys.executable, "-c", "pass"], title="x")
    js.JobRunner(world.store).run_pending_once()
    assert world.wait_for(0) == []
    job = world.queue(who="b")
    js.JobRunner(world.store).run_pending_once()
    assert world.wait_for(1) == [("succeeded", job["id"])] and world.store.get(other["id"])["state"] == "succeeded"


def test_a_failed_job_and_a_runner_that_hits_an_error_also_call_back(world):
    failing = world.queue(who="a", body="raise SystemExit(1)")
    js.JobRunner(world.store).run_pending_once()
    assert world.wait_for(1) == [("failed", failing["id"])]
    broken = world.queue(who="b")
    runner = js.JobRunner(world.store)
    runner._popen = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    runner.run_pending_once()
    assert ("failed", broken["id"]) in world.wait_for(2)


def test_cancelling_a_waiting_checklist_calls_back(world):
    job = world.queue()
    world.store.cancel(job["id"])
    assert world.wait_for(1) == [("cancelled", job["id"])]
    world.store.cancel(job["id"])                                     # cancelling again changes nothing and says nothing more
    assert world.wait_for(1) == [("cancelled", job["id"])]


def test_a_job_settled_after_a_runner_crash_calls_back(world, tmp_path):
    import socket
    import subprocess
    job = world.queue()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    with world.store._locked():
        j = world.store.get(job["id"])
        j.update(state="running", attempt=1, pid=child.pid, pgid=child.pid, pid_stamp=js.proc_start_stamp(child.pid),
                 lease={"runner": "old", "host": socket.gethostname(), "runner_pid": dead.pid, "runner_stamp": "gone", "expires_at": time.time() + 300})
        world.store._write(j)
    assert world.store.reconcile(None, grace=2) == [job["id"]]
    child.wait(timeout=10)
    assert world.wait_for(1) == [("interrupted", job["id"])]


def test_no_more_than_the_allowed_number_of_callbacks_are_in_flight(world, monkeypatch):
    import threading
    monkeypatch.setattr(js, "_callback_slots", threading.BoundedSemaphore(1))
    assert js._callback_slots.acquire(blocking=False)                # the only slot is taken
    job = world.queue()
    js.JobRunner(world.store).run_pending_once()
    assert world.wait_for(0) == [] and world.store.get(job["id"])["state"] == "succeeded"      # skipped, not queued up: the caller can still poll
    js._callback_slots.release()
