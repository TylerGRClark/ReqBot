"""pipeline/sealed_read.py: the JSON hand-off between reading a PDF and everything after it (docs/plans/HOSTILE_PDF_INTAKE_PLAN.md, step 2).

The Docling-dependent checks are skipped where docling-core is not installed; the contract checks (environment, limits, size cap, failures) run everywhere."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pipeline import sealed_read, section_parser


def _done(returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout="", stderr=stderr)


@pytest.mark.parametrize("value,expected", [("1", True), ("true", True), ("YES", True), ("on", True), ("0", False), ("", False), ("no", False)])
def test_the_switch_reads_plain_truthy_values(monkeypatch, value, expected):
    monkeypatch.setenv(sealed_read.ENV_SWITCH, value)
    assert sealed_read.enabled() is expected


def test_the_switch_is_off_by_default(monkeypatch):
    monkeypatch.delenv(sealed_read.ENV_SWITCH, raising=False)
    assert sealed_read.enabled() is False


def test_the_child_never_gets_the_apps_secrets_and_is_kept_offline(monkeypatch):
    for name in ("QDRANT_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "REQBOT_ADMIN_CODE", "OLLAMA_HOST", "REQBOT_MCP_CODE"):
        monkeypatch.setenv(name, "secret-value")
    env = sealed_read.child_env()
    assert "secret-value" not in env.values()
    assert set(env) <= set(sealed_read.CHILD_ENV_KEEP) | set(sealed_read.CHILD_ENV_FORCE)
    assert env["HF_HUB_OFFLINE"] == "1" and env["TRANSFORMERS_OFFLINE"] == "1"


def test_a_child_that_fails_is_a_plain_runtime_error_without_pdf_content(tmp_path, monkeypatch):
    monkeypatch.setattr(sealed_read, "_spawn", lambda *a, **k: _done(3, "Traceback\nValueError: boom"))
    with pytest.raises(RuntimeError, match="sealed reader exited with code 3"):
        sealed_read.read_document(tmp_path / "a.pdf")


def test_a_child_that_runs_too_long_is_stopped_and_reported(tmp_path, monkeypatch):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired("reader", 1)

    monkeypatch.setattr(sealed_read, "_spawn", slow)
    with pytest.raises(RuntimeError, match="ran longer than"):
        sealed_read.read_document(tmp_path / "a.pdf")


def test_a_child_that_writes_nothing_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(sealed_read, "_spawn", lambda *a, **k: _done(0))
    with pytest.raises(RuntimeError, match="produced no document"):
        sealed_read.read_document(tmp_path / "a.pdf")


def test_a_document_over_the_size_cap_is_refused_before_it_is_parsed(tmp_path, monkeypatch):
    monkeypatch.setenv(sealed_read.ENV_MAX_JSON_MB, "1")

    def big(pdf, out_json, max_pages, timeout):
        out_json.write_bytes(b"x" * (2 * 1024 * 1024))
        return _done(0)

    monkeypatch.setattr(sealed_read, "_spawn", big)
    with pytest.raises(RuntimeError, match="over the 1 MB limit"):
        sealed_read.read_document(tmp_path / "a.pdf")


def test_a_document_that_is_not_valid_is_refused(tmp_path, monkeypatch):
    pytest.importorskip("docling_core")

    def junk(pdf, out_json, max_pages, timeout):
        out_json.write_text('{"not": "a docling document"}')
        return _done(0)

    monkeypatch.setattr(sealed_read, "_spawn", junk)
    with pytest.raises(RuntimeError, match="did not validate"):
        sealed_read.read_document(tmp_path / "a.pdf")


def test_a_valid_document_round_trips_unchanged(tmp_path, monkeypatch):
    docling_doc = pytest.importorskip("docling_core.types.doc")
    original = docling_doc.DoclingDocument(name="t")
    original.add_text(label=docling_doc.DocItemLabel.PARAGRAPH, text="The operator shall log every access.")

    def write(pdf, out_json, max_pages, timeout):
        original.save_as_json(out_json)
        return _done(0)

    monkeypatch.setattr(sealed_read, "_spawn", write)
    doc, seconds = sealed_read.read_document(tmp_path / "a.pdf")
    assert doc.export_to_dict() == original.export_to_dict()
    assert seconds >= 0


def test_the_section_parser_uses_the_sealed_reader_only_when_the_switch_is_on(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(sealed_read, "read_document", lambda pdf, mp=None: calls.append("sealed") or ("S", 0.0))
    monkeypatch.setattr(section_parser, "_run_docling_in_process", lambda pdf, mp: calls.append("inprocess") or ("I", 0.0))
    monkeypatch.delenv(sealed_read.ENV_SWITCH, raising=False)
    assert section_parser._run_docling(tmp_path / "a.pdf", None)[0] == "I"
    monkeypatch.setenv(sealed_read.ENV_SWITCH, "1")
    assert section_parser._run_docling(tmp_path / "a.pdf", 5)[0] == "S"
    assert calls == ["inprocess", "sealed"]


def test_the_reader_is_not_moved_out_of_the_jobs_process_group(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        return _done(0)

    monkeypatch.setattr(sealed_read.subprocess, "run", fake_run)
    sealed_read._spawn(tmp_path / "a.pdf", tmp_path / "o.json", None, 5)
    assert not seen.get("start_new_session")      # cancelling the job signals its group; the reader must be in it
    assert seen["cwd"] != str(tmp_path) and "QDRANT_API_KEY" not in seen["env"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="parent-death signal is Linux only")
def test_the_reader_dies_when_its_parent_is_killed(tmp_path):
    reader = tmp_path / "reader.py"
    reader.write_text(sealed_read._limits_prelude() + "print('ready', flush=True)\nimport time\ntime.sleep(60)\n")
    launcher = tmp_path / "launcher.py"
    launcher.write_text(
        "import subprocess, sys, time\n"
        f"p = subprocess.Popen([sys.executable, {str(reader)!r}])\n"
        "print(p.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    parent = subprocess.Popen([sys.executable, str(launcher)], stdout=subprocess.PIPE, text=True)
    try:
        child_pid = int(parent.stdout.readline())
        assert parent.stdout.readline().strip() == "ready"   # the reader has applied its limits, including the parent-death signal
        os.kill(child_pid, 0)                                # alive
        parent.kill()
        parent.wait()
        for _ in range(50):
            try:
                os.kill(child_pid, 0)
                with open(f"/proc/{child_pid}/stat") as f:
                    if f.read().rsplit(")", 1)[1].split()[0] == "Z":   # dead, waiting to be reaped (nothing reaps it in some containers)
                        return
            except (ProcessLookupError, FileNotFoundError):
                return
            time.sleep(0.1)
        os.kill(child_pid, signal.SIGKILL)
        pytest.fail("the reader outlived its parent")
    finally:
        parent.kill()


def _write_report(path, payload):
    path.write_text(json.dumps(payload))
    return path


def test_a_well_formed_hidden_text_report_is_loaded_without_any_document_text(tmp_path):
    pytest.importorskip("pypdfium2")
    f = _write_report(tmp_path / "h.json", {"pages_checked": 3, "findings": [{"page": 2, "reason": "invisible_render_mode", "characters": 14}]})
    rep = sealed_read.load_hidden_text_report(f)
    assert rep.pages_checked == 3 and rep.findings[0].page == 2 and rep.findings[0].sample == ""
    assert "page 2" in rep.summary()


@pytest.mark.parametrize("payload", [
    {"error": "PdfiumError"},
    {"pages_checked": "3", "findings": []},
    {"pages_checked": 3, "findings": "none"},
    {"pages_checked": 3, "findings": [{"page": 0, "reason": "invisible_render_mode", "characters": 1}]},
    {"pages_checked": 3, "findings": [{"page": 1, "reason": "made_up", "characters": 1}]},
    {"pages_checked": 3, "findings": [{"page": 1, "reason": "invisible_render_mode", "characters": -5}]},
    {"pages_checked": 3, "findings": [{"page": 1, "reason": "invisible_render_mode"}]},
    ["not", "a", "dict"],
])
def test_a_malformed_or_failed_hidden_text_report_is_ignored(tmp_path, payload):
    pytest.importorskip("pypdfium2")
    assert sealed_read.load_hidden_text_report(_write_report(tmp_path / "h.json", payload)) is None


def test_a_missing_or_oversized_hidden_text_report_is_ignored(tmp_path):
    pytest.importorskip("pypdfium2")
    assert sealed_read.load_hidden_text_report(tmp_path / "nope.json") is None
    big = tmp_path / "big.json"
    big.write_bytes(b" " * (sealed_read.MAX_HIDDEN_TEXT_JSON_BYTES + 1))
    assert sealed_read.load_hidden_text_report(big) is None


def _read_with_hidden_text(tmp_path, monkeypatch):
    docling_doc = pytest.importorskip("docling_core.types.doc")
    pytest.importorskip("pypdfium2")
    original = docling_doc.DoclingDocument(name="t")
    original.add_text(label=docling_doc.DocItemLabel.PARAGRAPH, text="The operator shall log every access.")

    def write(pdf, out_json, max_pages, timeout):
        original.save_as_json(out_json)
        _write_report(out_json.with_name(sealed_read.HIDDEN_TEXT_FILE), {"pages_checked": 1, "findings": [{"page": 1, "reason": "same_color_as_page", "characters": 40}]})
        return _done(0)

    monkeypatch.setattr(sealed_read, "_spawn", write)
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 the file the admin was shown")
    return original


def _digest(tmp_path):
    import hashlib
    return hashlib.sha256((tmp_path / "a.pdf").read_bytes()).hexdigest()


def test_report_policy_logs_hidden_text_and_still_returns_the_document(tmp_path, monkeypatch, caplog):
    original = _read_with_hidden_text(tmp_path, monkeypatch)
    monkeypatch.setenv(sealed_read.ENV_HIDDEN_POLICY, "report")
    with caplog.at_level("WARNING"):
        doc, _ = sealed_read.read_document(tmp_path / "a.pdf")
    assert doc.export_to_dict() == original.export_to_dict()
    assert "Hidden text found in a.pdf" in caplog.text and "white on white" in caplog.text and "40 characters" in caplog.text


def test_default_policy_holds_a_file_with_hidden_text_until_an_admin_approves(tmp_path, monkeypatch):
    original = _read_with_hidden_text(tmp_path, monkeypatch)
    monkeypatch.delenv(sealed_read.ENV_HIDDEN_POLICY, raising=False)
    monkeypatch.delenv(sealed_read.ENV_HIDDEN_APPROVED, raising=False)
    with pytest.raises(sealed_read.HiddenTextHeld) as e:
        sealed_read.read_document(tmp_path / "a.pdf")
    assert e.value.held is True and "Held for review" in str(e.value) and "40 characters" in str(e.value) and "operator shall" not in str(e.value)
    assert e.value.sha256 == _digest(tmp_path)
    monkeypatch.setenv(sealed_read.ENV_HIDDEN_APPROVED, e.value.sha256)
    doc, _ = sealed_read.read_document(tmp_path / "a.pdf")
    assert doc.export_to_dict() == original.export_to_dict()


@pytest.mark.parametrize("approval", ["1", "true", "0" * 64, ""])
def test_an_approval_that_does_not_name_this_exact_file_does_not_release_it(tmp_path, monkeypatch, approval):
    _read_with_hidden_text(tmp_path, monkeypatch)
    monkeypatch.delenv(sealed_read.ENV_HIDDEN_POLICY, raising=False)
    monkeypatch.setenv(sealed_read.ENV_HIDDEN_APPROVED, approval)
    with pytest.raises(sealed_read.HiddenTextHeld):
        sealed_read.read_document(tmp_path / "a.pdf")


def test_the_reader_is_given_a_private_copy_so_a_swap_after_hashing_changes_nothing(tmp_path, monkeypatch):
    original = _read_with_hidden_text(tmp_path, monkeypatch)
    before = (tmp_path / "a.pdf").read_bytes()
    seen = {}
    inner = sealed_read._spawn

    def swap_then_read(pdf, out_json, max_pages, timeout):
        (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 swapped in after the digest was taken")   # the original path changes under the reader
        seen["path"], seen["bytes"] = Path(pdf), Path(pdf).read_bytes()
        return inner(pdf, out_json, max_pages, timeout)

    monkeypatch.setattr(sealed_read, "_spawn", swap_then_read)
    monkeypatch.delenv(sealed_read.ENV_HIDDEN_POLICY, raising=False)
    import hashlib
    with pytest.raises(sealed_read.HiddenTextHeld) as e:
        sealed_read.read_document(tmp_path / "a.pdf")
    assert seen["path"] != tmp_path / "a.pdf" and seen["bytes"] == before            # the reader got the copy, with the bytes that were hashed
    assert e.value.sha256 == hashlib.sha256(before).hexdigest()
    assert original is not None


def test_a_file_replaced_after_it_was_approved_is_held_again(tmp_path, monkeypatch):
    _read_with_hidden_text(tmp_path, monkeypatch)
    monkeypatch.delenv(sealed_read.ENV_HIDDEN_POLICY, raising=False)
    monkeypatch.setenv(sealed_read.ENV_HIDDEN_APPROVED, _digest(tmp_path))
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 a different file with its own hidden text")
    with pytest.raises(sealed_read.HiddenTextHeld) as e:
        sealed_read.read_document(tmp_path / "a.pdf")
    assert e.value.held is True


def test_drop_policy_rejects_even_when_approval_is_set(tmp_path, monkeypatch):
    _read_with_hidden_text(tmp_path, monkeypatch)
    monkeypatch.setenv(sealed_read.ENV_HIDDEN_POLICY, "drop")
    monkeypatch.setenv(sealed_read.ENV_HIDDEN_APPROVED, _digest(tmp_path))
    with pytest.raises(sealed_read.HiddenTextHeld) as e:
        sealed_read.read_document(tmp_path / "a.pdf")
    assert e.value.held is False and "Rejected" in str(e.value)


def test_a_file_without_hidden_text_is_unaffected_by_the_policy(tmp_path, monkeypatch):
    docling_doc = pytest.importorskip("docling_core.types.doc")
    original = docling_doc.DoclingDocument(name="t")
    original.add_text(label=docling_doc.DocItemLabel.PARAGRAPH, text="Plain.")

    def write(pdf, out_json, max_pages, timeout):
        original.save_as_json(out_json)
        return _done(0)

    monkeypatch.setattr(sealed_read, "_spawn", write)
    monkeypatch.setenv(sealed_read.ENV_HIDDEN_POLICY, "drop")
    assert sealed_read.read_document(tmp_path / "a.pdf")[0].export_to_dict() == original.export_to_dict()


def test_the_held_exit_code_is_the_same_in_the_pipeline_and_the_job_service():
    from services import job_service
    assert sealed_read.HELD_EXIT_CODE == job_service.HELD_EXIT_CODE


@pytest.mark.parametrize("stderr", [
    "RuntimeError: ... Cannot find an appropriate cached snapshot folder ... outgoing traffic has been disabled. To enable ...",
    "RuntimeError: The value of self.artifacts_path=PosixPath('/x') is not valid.",
])
def test_missing_models_in_the_sealed_reader_give_the_admin_the_exact_fix(tmp_path, monkeypatch, stderr):
    monkeypatch.setattr(sealed_read, "_spawn", lambda *a, **k: _done(1, stderr))
    with pytest.raises(RuntimeError) as e:
        sealed_read.read_document(tmp_path / "a.pdf")
    assert "docling-tools models download -o" in str(e.value) and "DOCLING_ARTIFACTS_PATH" in str(e.value)


def test_more_findings_than_the_cap_still_warn_and_say_there_were_more(tmp_path):
    pytest.importorskip("pypdfium2")
    many = [{"page": 1 + i % 50, "reason": "invisible_render_mode", "characters": 1} for i in range(sealed_read.MAX_HIDDEN_TEXT_FINDINGS + 10)]
    rep = sealed_read.load_hidden_text_report(_write_report(tmp_path / "h.json", {"pages_checked": 50, "findings": many}))
    assert rep is not None and rep.truncated and len(rep.findings) == sealed_read.MAX_HIDDEN_TEXT_FINDINGS
    assert "and more not listed" in rep.summary()


def test_a_flood_of_hidden_text_objects_collapses_to_one_finding_per_page_and_reason():
    ht = pytest.importorskip("pipeline.hidden_text")
    rep = ht.HiddenTextReport(pages_checked=2, findings=[ht.Finding(1, "invisible_render_mode", 3, "x")] * 60000 + [ht.Finding(2, "too_small_to_read", 5, "y")])
    out = rep.aggregated()
    assert [(f.page, f.reason, f.characters) for f in out.findings] == [(1, "invisible_render_mode", 180000), (2, "too_small_to_read", 5)]
    assert rep.findings[0].characters == 3          # the original report is not modified


class _FakeDoc:
    def save_as_json(self, path):
        path.write_text("{}")


def test_the_child_succeeds_even_when_the_audit_report_cannot_be_written(tmp_path, monkeypatch, capsys):
    from pathlib import Path

    from pipeline import section_parser

    monkeypatch.setattr(section_parser, "_run_docling_in_process", lambda pdf, max_pages: (_FakeDoc(), 0.1))
    real_write = Path.write_text

    def flaky(self, *a, **k):
        if self.name == sealed_read.HIDDEN_TEXT_FILE:
            raise OSError("No space left on device")
        return real_write(self, *a, **k)

    monkeypatch.setattr(Path, "write_text", flaky)
    out = tmp_path / "document.json"
    assert sealed_read._child_main([str(tmp_path / "a.pdf"), str(out)]) == 0
    assert out.exists()
    assert "hidden-text report not written" in capsys.readouterr().err


def test_the_streaming_mode_writes_a_frame_the_runner_can_split(tmp_path, monkeypatch):
    import importlib.util

    from pipeline import section_parser

    spec = importlib.util.spec_from_file_location("wall_runner", os.path.join(os.path.dirname(__file__), "..", "..", "deploy", "wall_runner.py"))
    wr = importlib.util.module_from_spec(spec)
    sys.modules["wall_runner"] = wr
    spec.loader.exec_module(wr)
    assert sealed_read.FRAME_MAGIC == wr.FRAME_MAGIC

    monkeypatch.setattr(section_parser, "_run_docling_in_process", lambda pdf, max_pages: (_FakeDoc(), 0.1))
    stream_file = tmp_path / "stream.bin"
    saved = os.dup(1)
    fd = os.open(stream_file, os.O_WRONLY | os.O_CREAT)
    os.dup2(fd, 1)                                        # point the process's real standard output at a file, as the container's pipe would be
    try:
        rc = sealed_read._child_main([str(tmp_path / "a.pdf"), "-"])
    finally:
        os.dup2(saved, 1)
        os.close(fd)
        os.close(saved)
    assert rc == 0
    dest = tmp_path / "out"
    dest.mkdir()
    names = wr.extract_frame(stream_file, dest, 1000)
    assert names[0] == "document.json" and (dest / "document.json").read_text() == "{}"
