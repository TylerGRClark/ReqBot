"""Callbacks of the public checklist interface (docs/PUBLIC_CHECKLIST_PLAN.md, step 5): only to hosts an operator listed, never content, never a redirect."""
import http.server
import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from core import service_keys as sk
from services import job_service as js
from tests.unit.test_public_checklists_api import Env, tiny_pdf  # noqa: F401  (the fixture below builds on the same pieces)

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

class FakeOpener:
    def __init__(self, status=204):
        self.requests, self.status = [], status

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        status = self.status

        class Response:
            def __init__(self):
                self.status = status

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return Response()


def _job(state="succeeded", url="https://results.example.mil/hook", key="with-hosts", ref="order-77", folder=None):
    return {"id": "JOB-20260101-000000-abcdef", "kind": "checklist", "state": state, "params": {"callback_url": url, "callback_ref": ref, "key": key, "job_dir": str(folder or "/nonexistent/x")}}


def test_the_callback_is_one_post_with_only_the_reference_and_the_state(tmp_path):
    sk.add("with-hosts", ["results.example.mil"])
    folder = tmp_path / "job-x"
    folder.mkdir()
    (folder / "result.xlsx").write_bytes(b"PK")
    opener = FakeOpener()
    assert js.send_checklist_callback(_job(folder=folder), opener=opener) is True
    (request, timeout), = opener.requests
    assert request.full_url == "https://results.example.mil/hook" and request.get_method() == "POST" and timeout == js.CALLBACK_TIMEOUT_SECONDS
    assert json.loads(request.data) == {"ref": "order-77", "state": "ready"}
    assert request.get_header("Content-type") == "application/json"


def test_a_failed_job_calls_back_with_failed_and_nothing_else(tmp_path):
    sk.add("with-hosts", ["results.example.mil"])
    folder = tmp_path / "job-y"
    folder.mkdir()
    (folder / "reason.txt").write_text("Rejected: hidden text.")
    opener = FakeOpener()
    js.send_checklist_callback(_job(state="failed", folder=folder), opener=opener)
    assert json.loads(opener.requests[0][0].data) == {"ref": "order-77", "state": "failed"}      # the reason is fetched with the status, not pushed


def test_nothing_is_sent_when_the_key_is_revoked_the_host_is_removed_or_there_is_no_address():
    opener = FakeOpener()
    assert js.send_checklist_callback(_job(), opener=opener) is False                       # no such key
    sk.add("with-hosts", ["results.example.mil"])
    assert js.send_checklist_callback(_job(url=""), opener=opener) is False
    assert js.send_checklist_callback(_job(url="https://elsewhere.example.com/x"), opener=opener) is False
    assert js.send_checklist_callback({**_job(), "kind": "ingest"}, opener=opener) is False
    sk.revoke("with-hosts")
    assert js.send_checklist_callback(_job(), opener=opener) is False
    assert opener.requests == []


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


def test_an_unreachable_host_is_just_a_failure():
    assert js._post_callback("http://127.0.0.1:9/hook", b"{}", timeout=0.5) is False


# -- when it happens --------------------------------------------------------------------------------------------

def test_the_runner_calls_back_once_when_a_checklist_job_ends_and_not_for_other_jobs(tmp_path, monkeypatch):
    from core import scratch
    processed = tmp_path / "processed"
    processed.mkdir()
    cfg = SimpleNamespace(processed_dir_path=lambda: processed, ollama_url="http://o:1", extraction_model="m", qdrant_url="")
    store = js.JobStore(processed / ".jobs")
    sent = []
    done = threading.Event()
    monkeypatch.setattr(js, "send_checklist_callback", lambda job, **kw: (sent.append(job), done.set()))

    def queue(url):
        folder = scratch.make_job_dir(scratch.root(processed))
        (folder / "upload.pdf").write_bytes(b"%PDF-1.4")
        job = js.enqueue_checklist(folder, store=store, cfg=cfg, submitter=f"s{url}", key_name="k", callback_url=url, callback_ref="r")
        path = store._path(job["id"])
        data = json.loads(path.read_text())
        data["argv"] = [sys.executable, "-c", f"import os; os.chdir({str(folder)!r}); open('result.xlsx','wb').write(b'PK')"]
        data["requires"] = {}
        path.write_text(json.dumps(data))
        return job

    queue("")
    js.JobRunner(store).run_pending_once()
    assert sent == []                                              # no address, no callback
    queue("https://results.example.mil/hook")
    js.JobRunner(store).run_pending_once()
    assert done.wait(3) and len(sent) == 1 and sent[0]["state"] == "succeeded"
    other = store.enqueue("ingest", [sys.executable, "-c", "pass"], title="x")
    js.JobRunner(store).run_pending_once()
    time.sleep(0.3)
    assert len(sent) == 1 and store.get(other["id"])["state"] == "succeeded"
