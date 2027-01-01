"""The Compose database answers only over TLS: what ReqBot trusts when it calls it (core/qdrant_access.py) and what the start files say."""
import ssl
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "deploy"))
import make_secrets  # noqa: E402

from core import qdrant_access  # noqa: E402


@pytest.fixture
def certificate(tmp_path, monkeypatch):
    monkeypatch.setattr(make_secrets, "restrict", lambda *a: None)
    (tmp_path / "key").mkdir()
    (tmp_path / "ca").mkdir()
    make_secrets.make_certificate("qdrant,localhost,127.0.0.1", tmp_path / "key", tmp_path / "ca")
    for name in (qdrant_access.CA_ENV, qdrant_access.CA_FILE_ENV, qdrant_access.KEY_ENV, qdrant_access.KEY_FILE_ENV):
        monkeypatch.delenv(name, raising=False)
    return tmp_path / "ca" / "cert.pem"


def test_the_certificate_names_the_service_and_this_machine(certificate):
    text = subprocess.run(["openssl", "x509", "-noout", "-ext", "subjectAltName", "-in", str(certificate)], capture_output=True, text=True, check=True).stdout
    assert "DNS:qdrant" in text and "DNS:localhost" in text and "IP Address:127.0.0.1" in text


def test_the_bundled_certificate_is_used_only_for_the_bundled_database(certificate, monkeypatch):
    monkeypatch.setenv(qdrant_access.CA_FILE_ENV, str(certificate))
    assert qdrant_access.headers("https://qdrant:6333") == {"verify": str(certificate)}
    context = qdrant_access.auth("https://qdrant:6333")["verify"]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert qdrant_access.auth("https://db.example.com:6333") == {} and qdrant_access.headers("http://qdrant:6333") == {}


def test_an_operator_can_name_the_certificate_of_another_database(certificate, monkeypatch):
    monkeypatch.setenv(qdrant_access.CA_ENV, str(certificate))
    assert qdrant_access.headers("https://localhost:6333") == {"verify": str(certificate)}


def test_the_compose_file_calls_the_database_over_tls():
    text = (ROOT / "docker-compose.example.yml").read_text(encoding="utf-8")
    assert "http://qdrant:6333" not in text and text.count("REQBOT_QDRANT_CA_FILE: /run/reqbot-db-ca/cert.pem") == 2
    assert text.count("- db-tls:/run/reqbot-db-tls") == 2   # the maker and the database; no caller holds the private key
    assert "QDRANT__SERVICE__ENABLE_TLS=true" in (ROOT / "deploy" / "qdrant" / "start.sh").read_text(encoding="utf-8")
