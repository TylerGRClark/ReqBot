"""The public checklist interface (api/routes/public_checklists.py): keys, limits, tickets, one-time download, nothing left behind (docs/plans/PUBLIC_CHECKLIST_PLAN.md, step 4)."""
import json
import re
import sys

import pytest
from fastapi.testclient import TestClient

from core import access, scratch
from core import service_keys as sk
from services import job_service as js


def tiny_pdf(pages: int = 1) -> bytes:
    kids = " ".join(f"{3 + i} 0 R" for i in range(pages))
    objs = ["1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n", f"2 0 obj\n<< /Type /Pages /Kids [{kids}] /Count {pages} >>\nendobj\n"]
    objs += [f"{3 + i} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>\nendobj\n" for i in range(pages)]
    body, offsets = "%PDF-1.4\n", []
    for o in objs:
        offsets.append(len(body.encode()))
        body += o
    xref = len(body.encode())
    body += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{off:010d} 00000 n \n" for off in offsets)
    body += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    return body.encode()


class Env:
    def __init__(self, tmp_path, key, other_key):
        self.processed = tmp_path / "processed"
        self.root = scratch.root(self.processed)
        self.h = {"Authorization": f"Bearer {key}"}
        self.other = {"Authorization": f"Bearer {other_key}"}
        from api.app import app
        self.c = TestClient(app)
        self.store = js.default_store(self.processed)

    def submit(self, data=None, headers=None, **extra):
        return self.c.post("/api/v1/checklists", content=tiny_pdf() if data is None else data, headers={**self.h, **(headers or {})}, **extra)

    def folders(self):
        return sorted(p.name for p in self.root.iterdir()) if self.root.is_dir() else []

    def finish(self, body):
        """Run the waiting job with a stand-in for `checklist-run` that executes `body` in its folder (the real command is tested elsewhere)."""
        job = next(j for j in self.store.list_jobs() if j["state"] == "queued")
        path = self.store._path(job["id"])
        data = json.loads(path.read_text())
        data["argv"] = [sys.executable, "-c", f"import os; os.chdir({job['params']['job_dir']!r}); {body}"]
        data["requires"] = {}
        path.write_text(json.dumps(data))
        js.JobRunner(self.store).run_pending_once()
        return job


@pytest.fixture
def env(tmp_path, monkeypatch):
    processed = tmp_path / "processed"
    processed.mkdir()
    monkeypatch.setenv("REQBOT_PROCESSED_DIR", str(processed))
    for name in (scratch.ENV_DIR, scratch.ENV_RESULT_SECONDS, "REQBOT_CHECKLIST_MAX_WAITING", "REQBOT_CHECKLIST_MAX_PAGES", "REQBOT_PUBLIC_CHECKLISTS", "REQBOT_MAX_UPLOAD_MB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sk, "KEYS_PATH", tmp_path / "service_keys.json")
    monkeypatch.delenv(sk.ENV_KEYS, raising=False)
    monkeypatch.setattr(access, "FAILED_ATTEMPT_DELAY_SECONDS", 0)
    return Env(tmp_path, sk.add("gateway"), sk.add("other-site"))


def test_without_a_valid_key_nothing_works(tmp_path, monkeypatch, env):
    for headers, status, code in (({}, 401, "key_required"), ({"Authorization": "Bearer rbsvc_wrong"}, 401, "bad_key")):
        r = env.c.post("/api/v1/checklists", content=tiny_pdf(), headers=headers)
        assert r.status_code == status and r.json()["detail"]["code"] == code
        assert env.c.get("/api/v1/checklists/x", headers=headers).status_code == 401
        assert env.c.get("/api/v1/checklists/x/result", headers=headers).status_code == 401
    assert env.folders() == []
    monkeypatch.setattr(sk, "KEYS_PATH", tmp_path / "no-keys-here.json")
    r = env.c.post("/api/v1/checklists", content=tiny_pdf(), headers=env.h)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "no_keys"


def test_a_pdf_gets_a_ticket_and_is_kept_only_as_an_unnamed_upload_in_a_private_folder(env):
    r = env.submit(headers={"X-Submitter": "alice@example.mil"})
    assert r.status_code == 202 and r.headers["cache-control"] == "no-store"
    body = r.json()
    ticket = body["ticket"]
    assert len(ticket) >= 30 and body["status_url"] == f"/api/v1/checklists/{ticket}"
    assert [p.name for p in (env.root / env.folders()[0]).iterdir()] == ["upload.pdf"]
    job = env.store.list_jobs()[0]
    assert job["kind"] == "checklist" and job["id"] != ticket and ticket not in json.dumps(job) and "alice" not in json.dumps(job)
    assert env.c.get(body["status_url"], headers=env.h).json() == {"state": "queued", "position": 1, "estimate_seconds": js.checklist_estimate_seconds(1)}


@pytest.mark.parametrize("data, status, code", [(b"not a pdf at all", 415, "not_pdf"), (b"%PDF-1.4 but broken inside", 422, "unreadable")])
def test_a_bad_file_is_refused_with_a_code_and_leaves_nothing(env, data, status, code):
    r = env.submit(data)
    assert r.status_code == status and r.json()["detail"]["code"] == code
    assert env.folders() == [] and env.store.list_jobs() == []


@pytest.mark.parametrize("code, status, detail", [
    ("wall_down", 503, "The container wall is switched on but its runner is not running (spool /var/lib/reqbot/wall)"),
    ("unreadable", 422, "pdfium said: could not open /tmp/reqbot-secret/upload.pdf at 10.1.2.3"),
    ("something_new", 500, "internal detail 10.9.9.9"),
])
def test_a_refusal_never_passes_server_details_to_the_caller(env, monkeypatch, code, status, detail):
    from services import intake_service

    def broken(path):
        raise intake_service.IntakeError(code, detail, status)

    monkeypatch.setattr(intake_service, "page_count", broken)
    r = env.submit()
    assert r.status_code == status and r.json()["detail"]["code"] == code
    assert "/var/lib" not in r.text and "10." not in r.text and "pdfium" not in r.text and "/tmp" not in r.text
    assert env.folders() == [] and env.store.list_jobs() == []


def test_the_page_cap_and_the_size_cap_are_enforced(env, monkeypatch):
    monkeypatch.setenv("REQBOT_CHECKLIST_MAX_PAGES", "2")
    r = env.submit(tiny_pdf(3))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "too_many_pages" and env.folders() == []
    assert env.submit(tiny_pdf(2)).status_code == 202
    monkeypatch.setenv("REQBOT_MAX_UPLOAD_MB", "1")
    big = b"%PDF-1.4\n" + b"x" * (1024 * 1024 + 10)
    r = env.submit(big)
    assert r.status_code == 413 and r.json()["detail"]["code"] == "too_large"
    assert len(env.folders()) == 1                                    # only the first, accepted one


def test_one_waiting_checklist_per_submitter_and_a_cap_on_the_queue(env, monkeypatch):
    assert env.submit(headers={"X-Submitter": "a"}).status_code == 202
    r = env.submit(headers={"X-Submitter": "a"})
    assert r.status_code == 429 and r.json()["detail"]["code"] == "already_active" and len(env.folders()) == 1
    monkeypatch.setenv("REQBOT_CHECKLIST_MAX_WAITING", "2")
    assert env.submit(headers={"X-Submitter": "b"}).status_code == 202
    r = env.submit(headers={"X-Submitter": "c"})
    assert r.status_code == 429 and r.json()["detail"]["code"] == "queue_full" and len(env.folders()) == 2     # the refused upload was deleted


def test_the_one_waiting_rule_is_per_key_so_two_sites_with_the_same_user_id_do_not_block_each_other(env):
    assert env.submit(headers={"X-Submitter": "123"}).status_code == 202
    other = env.c.post("/api/v1/checklists", content=tiny_pdf(), headers={**env.other, "X-Submitter": "123"})
    assert other.status_code == 202                                   # same id, different site: a different person
    again = env.c.post("/api/v1/checklists", content=tiny_pdf(), headers={**env.other, "X-Submitter": "123"})
    assert again.status_code == 429 and again.json()["detail"]["code"] == "already_active"


def test_a_ticket_works_only_with_its_own_key_and_a_job_id_is_not_a_ticket(env):
    ticket = env.submit().json()["ticket"]
    job_id = env.store.list_jobs()[0]["id"]
    for path in (f"/api/v1/checklists/{ticket}", f"/api/v1/checklists/{ticket}/result"):
        assert env.c.get(path, headers=env.other).status_code == 404                  # another key
    for bad in (job_id, "nonsense", ticket[:-1], ticket + "x"):
        assert env.c.get(f"/api/v1/checklists/{bad}", headers=env.h).status_code == 404
        assert env.c.get(f"/api/v1/checklists/{bad}/result", headers=env.h).status_code == 404
    assert env.c.get(f"/api/v1/checklists/{ticket}", headers=env.h).status_code == 200


def test_the_status_of_a_running_checklist_says_what_step_it_is_on_and_how_long_is_left(env):
    ticket = env.submit(tiny_pdf(2)).json()["ticket"]
    job = env.store.list_jobs()[0]
    assert job["params"]["pages"] == 2
    with env.store._locked():
        j = env.store.get(job["id"])
        j.update(state="running", attempt=1, progress={"step": "finding", "done": 6, "total": 12})
        env.store._write(j)
    r = env.c.get(f"/api/v1/checklists/{ticket}", headers=env.h).json()
    assert r["state"] == "running" and r["step"] == "Finding the requirements" and r["percent"] == 50
    assert r["estimate_seconds_left"] == int(js.checklist_estimate_seconds(2) * 50 / 100)
    assert set(r) == {"state", "step", "percent", "estimate_seconds_left"}          # nothing else leaks


def test_a_finished_checklist_downloads_once_and_leaves_no_trace(env):
    ticket = env.submit().json()["ticket"]
    env.finish("open('result.xlsx','wb').write(b'PK-the-workbook'); os.remove('upload.pdf')")
    status = env.c.get(f"/api/v1/checklists/{ticket}", headers=env.h).json()
    assert status["state"] == "ready" and "expires_at" in status
    r = env.c.get(f"/api/v1/checklists/{ticket}/result", headers=env.h)
    assert r.status_code == 200 and r.content == b"PK-the-workbook" and r.headers["cache-control"] == "no-store"
    assert r.headers["content-type"].startswith("application/vnd.openxmlformats") and "checklist.xlsx" in r.headers["content-disposition"]
    assert env.c.get(f"/api/v1/checklists/{ticket}/result", headers=env.h).status_code == 404       # once
    assert env.c.get(f"/api/v1/checklists/{ticket}", headers=env.h).status_code == 404
    assert env.folders() == [] and env.store.list_jobs() == []                                         # nothing left


def test_a_refusal_shows_its_plain_reason_and_never_internal_text(env):
    ticket = env.submit().json()["ticket"]
    env.finish("import sys; open('reason.txt','w').write('Rejected: this PDF contains text a reader cannot see.'); print('http://10.1.2.3:11434', file=sys.stderr); raise SystemExit(1)")
    r = env.c.get(f"/api/v1/checklists/{ticket}", headers=env.h)
    assert r.json() == {"state": "failed", "reason": "Rejected: this PDF contains text a reader cannot see."} and "10.1.2.3" not in r.text
    assert env.c.get(f"/api/v1/checklists/{ticket}/result", headers=env.h).status_code == 404


def test_the_service_can_be_switched_off(env, monkeypatch):
    ticket = env.submit().json()["ticket"]
    monkeypatch.setenv("REQBOT_PUBLIC_CHECKLISTS", "off")
    assert env.submit().status_code == 503
    assert env.c.get(f"/api/v1/checklists/{ticket}", headers=env.h).status_code == 503
    assert env.c.get(f"/api/v1/checklists/{ticket}/result", headers=env.h).status_code == 503
    assert len(env.folders()) == 1


def test_every_route_under_the_keyed_prefix_asks_for_a_key(env):
    """/api/v1/ is let through under any host name (api/host_check.py) because each call needs a key. A new route there must keep that true."""
    routes = [(method, path) for path, ops in env.c.app.openapi()["paths"].items() if path.startswith("/api/v1/") for method in ops]
    assert len(routes) >= 3
    for method, path in routes:
        r = env.c.request(method.upper(), re.sub(r"\{[^}]+\}", "x", path))
        assert r.status_code in (401, 403), f"{method} {path} answered {r.status_code} without a key"
