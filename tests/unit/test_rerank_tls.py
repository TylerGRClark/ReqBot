"""The link to the re-ranker is encrypted and its certificate is checked."""
import shutil
import ssl
import sys
import threading
import urllib.error
from pathlib import Path

import pytest

from core import reranker

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "deploy"))
sys.path.insert(0, str(ROOT / "rerank_server"))
import make_secrets  # noqa: E402
import server as rerank_server  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="OpenSSL is not installed")


@pytest.fixture
def certificate(tmp_path, monkeypatch):
    monkeypatch.setattr(make_secrets, "restrict", lambda *a: None)   # giving files to another group needs root
    keys, shared = tmp_path / "tls", tmp_path / "ca"
    keys.mkdir()
    shared.mkdir()
    assert make_secrets.make_certificate("localhost", keys, shared) is True
    return keys, shared


def test_the_certificate_is_kept_on_the_next_start_and_the_key_is_not_shared(certificate):
    keys, shared = certificate
    assert make_secrets.make_certificate("localhost", keys, shared) is False
    assert [p.name for p in shared.iterdir()] == ["cert.pem"]


def test_a_missing_shared_copy_is_made_again(certificate):
    keys, shared = certificate
    (shared / "cert.pem").unlink()
    assert make_secrets.make_certificate("localhost", keys, shared) is True


def test_scores_travel_over_tls_and_an_untrusted_certificate_is_refused(certificate, monkeypatch):
    keys, shared = certificate
    monkeypatch.setattr(rerank_server, "score", lambda query, texts: [float(len(t)) for t in texts])
    server = rerank_server.make_server(("127.0.0.1", 0), str(keys / "cert.pem"), str(keys / "key.pem"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"https://localhost:{server.server_address[1]}"
    try:
        monkeypatch.setenv("REQBOT_RERANK_CA", str(shared / "cert.pem"))
        assert reranker._remote_scores("q", [{"source_quote": "abc"}], url)[0] > 0
        monkeypatch.delenv("REQBOT_RERANK_CA")
        with pytest.raises((urllib.error.URLError, ssl.SSLError)):
            reranker._remote_scores("q", [{"source_quote": "abc"}], url)
    finally:
        server.shutdown()
        server.server_close()


def test_the_bundled_certificate_is_used_only_for_the_bundled_service(certificate, monkeypatch):
    monkeypatch.delenv("REQBOT_RERANK_CA", raising=False)
    monkeypatch.setenv("REQBOT_RERANK_CA_FILE", str(certificate[1] / "cert.pem"))
    own = ssl.PEM_cert_to_DER_cert((certificate[1] / "cert.pem").read_text(encoding="ascii"))
    assert own in reranker._tls_context("https://reranker:8732").get_ca_certs(binary_form=True)
    assert own not in reranker._tls_context("https://elsewhere.example:8732").get_ca_certs(binary_form=True)
    assert reranker._tls_context("http://reranker:8732") is None


def test_half_a_certificate_setting_does_not_serve_in_the_clear():
    with pytest.raises(SystemExit):
        rerank_server.make_server(("127.0.0.1", 0), "cert.pem", "")
