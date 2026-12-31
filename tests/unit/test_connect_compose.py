"""The optional "connect an AI tool" bundle in the Compose example keeps its security shape (docs/CONNECTING_AI_TOOLS.md)."""
import os
import re
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent.parent
COMPOSE = yaml.safe_load((ROOT / "docker-compose.example.yml").read_text(encoding="utf-8"))
SERVICES = COMPOSE["services"]
BUNDLE = ("mcp", "connect-verify", "connect-front")


def test_the_bundle_is_off_unless_asked_for():
    for name in BUNDLE:
        assert SERVICES[name]["profiles"] == ["connect"], name


def test_only_the_front_door_is_published_and_only_to_this_machine():
    assert "ports" not in SERVICES["mcp"] and "ports" not in SERVICES["connect-verify"]
    ports = [str(p) for p in SERVICES["connect-front"]["ports"]]
    assert len(ports) == 1 and ports[0].startswith("127.0.0.1:")


def test_nothing_in_the_bundle_gets_the_docker_socket_extra_capabilities_or_the_host_network():
    for name in BUNDLE:
        svc = SERVICES[name]
        assert not any("docker.sock" in str(v) for v in svc.get("volumes", [])), name
        assert not svc.get("privileged") and svc.get("network_mode") != "host" and not svc.get("cap_add"), name


def test_the_front_door_and_the_checker_are_locked_down():
    for name in ("connect-verify", "connect-front"):
        svc = SERVICES[name]
        assert svc["read_only"] is True and svc["cap_drop"] == ["ALL"], name
        assert "no-new-privileges:true" in svc["security_opt"], name
    recipe = (ROOT / SERVICES["connect-front"]["build"]["dockerfile"]).read_text()
    assert re.search(r"^FROM registry\.access\.redhat\.com/ubi9/ubi-minimal@sha256:[0-9a-f]{64}$", recipe, re.M) and re.search(r"^USER 101:101$", recipe, re.M)   # pinned, and not root
    assert "gpgcheck=1" in recipe and "nginx-module-njs-" in recipe   # signed packages only; the module the tool allow-list runs on


def test_the_connector_takes_one_shared_code_from_the_environment_and_nothing_else_writes_codes():
    codes = SERVICES["mcp"]["environment"]["REQBOT_MCP_CODES"]
    assert codes.startswith("connect-front=") and "REQBOT_CONNECT_INNER_CODE" in codes
    assert "REQBOT_CONNECT_INNER_CODE" in SERVICES["connect-front"]["environment"]


def test_the_default_tool_list_is_read_only_and_leaves_out_the_checklist_builder():
    tools = SERVICES["connect-front"]["environment"]["REQBOT_CONNECT_TOOLS"]
    assert "search_requirements" in tools and "generate_checklist" not in tools


def test_the_front_door_files_the_compose_file_names_exist():
    for rel in ("deploy/connect/nginx.conf", "deploy/connect/gate.js", "deploy/connect/connect.conf.template", "deploy/connect/Dockerfile.verify", "deploy/connect/Dockerfile.front", "deploy/connect/verify.py"):
        assert (ROOT / rel).is_file(), rel


def test_the_connector_reads_the_main_apps_saved_settings_read_only():
    assert "reqbot-config:/root/.config/reqbot:ro" in [str(v) for v in SERVICES["mcp"]["volumes"]]
    assert "reqbot-config" in COMPOSE["volumes"]


def test_the_sign_in_signpost_is_off_unless_the_public_address_is_given():
    env = SERVICES["connect-front"]["environment"]
    assert env["REQBOT_CONNECT_PUBLIC_URL"] == "${CONNECT_PUBLIC_URL:-}" and env["REQBOT_CONNECT_ISSUER"] == "${CONNECT_ISSUER:-}"
    assert env["REQBOT_CONNECT_SCOPES"] == "${CONNECT_SCOPES:-}"
    text = (ROOT / "deploy" / "connect" / "connect.conf.template").read_text(encoding="utf-8")
    assert 'if ($signin_hint = "") { return 404; }' in text and "error_page 401 = @sign_in;" in text


def test_behind_a_gateway_the_caller_is_told_apart_only_when_the_deployer_names_the_header():
    env = SERVICES["connect-front"]["environment"]
    assert env["REQBOT_CONNECT_CLIENT_IP_HEADER"] == "${CONNECT_CLIENT_IP_HEADER:-}" and env["REQBOT_CONNECT_LOG"] == "${CONNECT_LOG:-/dev/stdout}"
    start = (ROOT / "deploy" / "connect" / "front-start.sh").read_text(encoding="utf-8")
    assert "REQBOT_CONNECT_CALLER_VAR=remote_addr" in start and "*[!A-Za-z0-9-]*" in start
    text = (ROOT / "deploy" / "connect" / "connect.conf.template").read_text(encoding="utf-8")
    assert "limit_req_zone $caller " in text and "user=$auth_user src=$caller" in text


def test_the_front_door_keeps_a_whole_permitted_request_in_memory():
    text = (ROOT / "deploy" / "connect" / "connect.conf.template").read_text(encoding="utf-8")
    assert "client_max_body_size 64k;" in text and "client_body_buffer_size 64k;" in text


def test_the_front_door_looks_the_connector_and_checker_up_again():
    text = (ROOT / "deploy" / "connect" / "connect.conf.template").read_text(encoding="utf-8")
    assert "resolver ${REQBOT_CONNECT_RESOLVER} " in text
    assert "server connect-verify:8781 resolve;" in text and "server mcp:8765 resolve;" in text
    assert "proxy_pass http://mcp:" not in text and "proxy_pass http://connect-verify:" not in text
    assert "export REQBOT_CONNECT_RESOLVER" in (ROOT / "deploy" / "connect" / "front-start.sh").read_text(encoding="utf-8")


def test_the_connector_can_only_read():
    mcp, database = SERVICES["mcp"], SERVICES["qdrant"]
    assert "./documents/processed:/root/documents/processed:ro,z" in mcp["volumes"]
    assert "db-read-key:/run/reqbot-db-read:ro" in mcp["volumes"] and not any(str(v).startswith("db-key:") for v in mcp["volumes"])
    assert mcp["environment"]["REQBOT_QDRANT_API_KEY_FILE"] == "/run/reqbot-db-read/key"
    assert "db-read-key:/run/reqbot-db-read:ro" in database["volumes"] and "/run/reqbot-db-read/key" in SERVICES["keys-init"]["command"]
    assert "QDRANT__SERVICE__READ_ONLY_API_KEY" in (ROOT / "deploy" / "qdrant" / "start.sh").read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["REQBOT_CONNECT_PUBLIC_URL", "REQBOT_CONNECT_ISSUER", "REQBOT_CONNECT_SCOPES"])
@pytest.mark.parametrize("value", ["https://a'b", 'https://a"b', "https://a\\b", "https://$host"])
def test_the_front_door_refuses_a_setting_that_could_break_its_own_configuration(name, value):
    start = ROOT / "deploy" / "connect" / "front-start.sh"
    run = subprocess.run(["sh", str(start)], env={"PATH": os.environ["PATH"], name: value}, capture_output=True, text=True, timeout=30)
    assert run.returncode == 1 and name.removeprefix("REQBOT_") in run.stderr
