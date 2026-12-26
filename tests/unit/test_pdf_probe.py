"""The child process that opens an untrusted PDF for the web/API process (services/intake_service.run_probe) runs with none of the app's environment,
an empty working folder, no ability to write files and tight limits. Plan: docs/plans/HOSTILE_PDF_INTAKE_PLAN.md, step 2."""
import os
import subprocess
from pathlib import Path

import pytest

from services import intake_service as svc


def test_the_probe_environment_is_a_short_allow_list(monkeypatch):
    for name in ("QDRANT_API_KEY", "ANTHROPIC_API_KEY", "REQBOT_ADMIN_CODE", "HOME", "OLLAMA_HOST"):
        monkeypatch.setenv(name, "secret-value")
    env = svc.probe_env()
    assert set(env) <= set(svc._PROBE_ENV_KEEP)
    assert "secret-value" not in env.values()


def test_a_probe_child_sees_no_app_secrets_and_an_empty_working_folder(monkeypatch):
    monkeypatch.setenv("QDRANT_API_KEY", "secret-value")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-value")
    r = svc.run_probe("import os, sys\nprint(sorted(os.environ))\nprint(os.listdir('.'))\nprint(os.getcwd())\n")
    assert r.returncode == 0, r.stderr
    assert "QDRANT_API_KEY" not in r.stdout and "ANTHROPIC_API_KEY" not in r.stdout
    lines = r.stdout.strip().splitlines()
    assert lines[1] == "[]"                                    # the working folder starts empty
    assert os.path.realpath(lines[2]) != os.path.realpath(os.getcwd())  # and is not the app's folder


def test_a_probe_child_cannot_write_data_to_a_file():
    r = svc.run_probe("try:\n    with open('x.txt', 'w') as f:\n        f.write('a')\n        f.flush()\n    print('written')\nexcept OSError:\n    print('refused')\n")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "refused"


def test_a_probe_child_is_held_to_its_memory_limit():
    r = svc.run_probe("try:\n    bytearray(3 * 1024 ** 3)\n    print('allocated')\nexcept MemoryError:\n    print('refused')\n")
    assert r.stdout.strip() == "refused"


def test_a_probe_that_runs_too_long_is_stopped():
    with pytest.raises(subprocess.TimeoutExpired):
        svc.run_probe("import time\ntime.sleep(30)\n", timeout=1)


def test_page_count_goes_through_the_probe_and_reports_a_timeout_as_a_refusal(tmp_path, monkeypatch):
    f = tmp_path / "a.pdf"
    f.write_bytes(b"%PDF-1.4\n")

    def slow(code, *args, timeout=0):
        raise subprocess.TimeoutExpired("probe", 1)

    monkeypatch.setattr(svc, "run_probe", slow)
    with pytest.raises(svc.IntakeError) as e:
        svc.page_count(f)
    assert e.value.code == "unreadable"


def test_page_count_passes_an_absolute_path_so_a_relative_inbox_still_works(tmp_path, monkeypatch):
    f = tmp_path / "inbox" / "a.pdf"
    f.parent.mkdir()
    f.write_bytes(b"%PDF-1.4\n")
    seen = []

    def fake(code, *args, timeout=0):
        seen.append(args[0])
        return subprocess.CompletedProcess([], 0, stdout="3\n", stderr="")

    monkeypatch.setattr(svc, "run_probe", fake)
    monkeypatch.chdir(tmp_path)
    assert svc.page_count(Path("inbox/a.pdf")) == 3
    assert os.path.isabs(seen[0]) and seen[0].endswith("inbox/a.pdf")
