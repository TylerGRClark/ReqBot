"""A web page must not reach the API by pointing its own domain name at this server."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api import host_check
from api.app import app


@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1", "192.168.1.20:8000", "[::1]:8000", "reqbot", "bh:8000", "server.local", "host.docker.internal:8000"])
def test_addresses_and_private_names_are_accepted(host):
    assert host_check.allowed(host, "/api/docs")


@pytest.mark.parametrize("host", ["attacker.example", "attacker.example:8000", "localhost.attacker.example", "127.0.0.1.nip.io", ""])
def test_a_public_name_is_refused(host, monkeypatch):
    monkeypatch.delenv(host_check.ENV_ALLOWED_HOSTS, raising=False)
    assert not host_check.allowed(host, "/api/config")


def test_a_listed_name_is_accepted(monkeypatch):
    monkeypatch.setenv(host_check.ENV_ALLOWED_HOSTS, "reqbot.corp.example, Other.example.")
    assert host_check.allowed("reqbot.corp.example:443", "/api/docs")
    assert host_check.allowed("other.example", "/api/docs")


def test_the_server_refuses_before_any_route_runs():
    client = TestClient(app, client=("127.0.0.1", 5000))
    refused = client.post("/api/config", headers={"host": "attacker.example"}, json={"ollama_url": "http://attacker.example:11434"})
    assert refused.status_code == 400 and host_check.ENV_ALLOWED_HOSTS in refused.text
    assert client.get("/api/access").status_code == 200


def test_the_keyed_checklist_interface_is_not_limited_by_name():
    assert host_check.allowed("checklists.customer.example", "/api/v1/checklists")
