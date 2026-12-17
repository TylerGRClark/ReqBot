"""pipeline/sealed_read.py: the JSON hand-off between reading a PDF and everything after it (docs/HOSTILE_PDF_INTAKE_PLAN.md, step 2).

The Docling-dependent checks are skipped where docling-core is not installed; the contract checks (environment, limits, size cap, failures) run everywhere."""
import subprocess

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
