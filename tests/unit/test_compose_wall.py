"""The Docker Compose example brings up the container wall by default, and keeps its security shape (docs/DEPLOYMENT.md, "Reading PDFs from outside")."""
import ast
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent.parent
COMPOSE = yaml.safe_load((ROOT / "docker-compose.example.yml").read_text(encoding="utf-8"))
SERVICES = COMPOSE["services"]
SOCKET = "/var/run/docker.sock"


def _mounts(service: dict) -> list[str]:
    return [str(v) for v in service.get("volumes", [])]


def test_only_the_docker_guard_has_the_docker_socket_never_the_app_the_runner_or_anything_else():
    holders = [name for name, svc in SERVICES.items() if any(SOCKET in m for m in _mounts(svc))]
    assert holders == ["docker-guard"]
    guard, runner = SERVICES["docker-guard"], SERVICES["wall-runner"]
    assert guard["network_mode"] == "none" and guard["read_only"] is True and guard["cap_drop"] == ["ALL"] and not guard.get("cap_add")
    assert guard["command"][:2] == ["--listen", "/run/guard/docker.sock"]
    assert "--image" in guard["command"] and "--spool" in guard["command"]                      # the guard knows the one image and the one folder a reader may use
    assert runner["environment"]["DOCKER_HOST"] == "unix:///run/guard/docker.sock" and runner["network_mode"] == "none"   # the runner reaches Docker only through the guard
    assert "guard-socket:/run/guard" in _mounts(runner) and "guard-socket:/run/guard" in _mounts(guard)
    assert "docker-guard" in runner["depends_on"]
    app = SERVICES["reqbot"]
    assert not app.get("privileged") and app.get("pid") != "host" and app.get("network_mode") != "host"
    assert not any("docker" in str(c).lower() for c in app.get("cap_add", []))


def test_the_guard_reaches_podman_by_default_and_a_missing_socket_is_an_error():
    socket = next(v for v in SERVICES["docker-guard"]["volumes"] if isinstance(v, dict))
    assert socket == {"type": "bind", "source": "${REQBOT_ENGINE_SOCKET:-/run/podman/podman.sock}", "target": SOCKET, "bind": {"create_host_path": False}}


def test_only_the_guard_has_its_selinux_label_lifted():
    assert [n for n, s in SERVICES.items() if "label=disable" in s.get("security_opt", [])] == ["docker-guard"]
    assert not any(s.get("privileged") for s in SERVICES.values())


def test_each_secret_is_mounted_only_where_it_is_needed_and_is_made_before_anything_uses_it():
    def holders(volume):
        return {n for n, s in SERVICES.items() if any(isinstance(m, str) and m.startswith(volume + ":") for m in s.get("volumes", []))}
    assert holders("db-key") == {"keys-init", "qdrant", "reqbot"}
    assert holders("db-read-key") == {"keys-init", "qdrant", "mcp"}
    assert holders("connect-code") == {"keys-init", "mcp", "connect-front"}
    for name in ("qdrant", "reqbot", "mcp"):
        assert SERVICES[name]["depends_on"]["keys-init"] == {"condition": "service_completed_successfully"}, name
    maker = SERVICES["keys-init"]
    assert maker["network_mode"] == "none" and maker["read_only"] is True and maker["cap_drop"] == ["ALL"]
    assert "deploy/make_secrets.py" in (ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_everything_that_serves_comes_back_after_a_restart_of_the_host():
    for name, svc in SERVICES.items():
        assert svc.get("restart") == (None if name == "keys-init" else "unless-stopped"), name


def test_temporary_folders_use_only_options_podman_accepts():
    for name, svc in SERVICES.items():
        assert not any("uid=" in str(t) or "gid=" in str(t) for t in svc.get("tmpfs", [])), name


def test_every_folder_shared_from_the_host_is_usable_under_selinux():
    for name, svc in SERVICES.items():
        for mount in (v for v in svc.get("volumes", []) if isinstance(v, str) and v.startswith((".", "/", "${"))):
            assert mount.rsplit(":", 1)[1].endswith("z"), (name, mount)


def test_the_app_and_the_runner_share_one_folder_at_the_same_path_and_the_app_points_at_it():
    spool = "${REQBOT_WALL_SPOOL:-/var/lib/reqbot/wall}"
    assert f"{spool}:{spool}:z" in _mounts(SERVICES["reqbot"])       # the same path on the host and in the container: the runner names it to the host's Docker
    assert f"{spool}:{spool}:z" in _mounts(SERVICES["wall-runner"])
    assert SERVICES["reqbot"]["environment"]["REQBOT_SEALED_WALL_DIR"] == spool
    assert SERVICES["wall-runner"]["command"][:2] == ["--spool", spool]


def test_the_sealed_reader_is_on_in_the_example_so_turning_the_wall_off_never_means_reading_in_the_app():
    assert SERVICES["reqbot"]["environment"]["REQBOT_SEALED_READ"] == "1"


def test_the_runner_starts_its_sealed_containers_from_the_same_image_the_app_runs():
    command = SERVICES["wall-runner"]["command"]
    image = "${REQBOT_IMAGE:-reqbot:latest}"
    assert command[command.index("--image") + 1] == SERVICES["reqbot"]["image"] == image      # one setting moves both (an air-gapped host sets REQBOT_IMAGE=reqbot:offline)
    assert "reqbot" in SERVICES["wall-runner"]["depends_on"]          # the image exists before the runner needs it


def test_the_runner_image_is_built_here_so_an_offline_bundle_can_carry_it():
    runner = SERVICES["wall-runner"]
    assert runner["image"] == "reqbot-wall-runner:latest" and runner["build"]["dockerfile"] == "deploy/Dockerfile.wall-runner"


def test_the_runner_container_is_locked_down_as_far_as_it_can_be():
    runner = SERVICES["wall-runner"]
    assert runner["read_only"] is True and runner["cap_drop"] == ["ALL"] and "no-new-privileges:true" in runner["security_opt"]
    assert runner["restart"] == "unless-stopped"
    assert not runner.get("ports") and not runner.get("privileged")


def test_the_runner_image_holds_only_the_runner_and_the_docker_client():
    text = (ROOT / "deploy" / "Dockerfile.wall-runner").read_text(encoding="utf-8")
    copies = [line for line in text.splitlines() if line.startswith("COPY ")]
    assert any("deploy/wall_runner.py" in c for c in copies) and not any("pipeline" in c or "core" in c or "services" in c for c in copies)
    assert "pip install" not in text                                   # nothing from the internet beyond the pinned base images
    assert 'ENTRYPOINT ["python", "/app/wall_runner.py"]' in text


def test_the_runner_script_uses_only_the_standard_library():
    tree = ast.parse((ROOT / "deploy" / "wall_runner.py").read_text(encoding="utf-8"))
    imported = {n.names[0].name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)}
    imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module and n.level == 0}
    assert imported and imported <= set(sys.stdlib_module_names) | {"__future__"}, imported - set(sys.stdlib_module_names)


def test_the_app_image_drops_to_an_unprivileged_user_and_the_runner_hands_it_the_shared_folders():
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    entry = (ROOT / "deploy" / "docker-entrypoint.sh").read_text(encoding="utf-8")
    assert "ENTRYPOINT" in docker and "reqbot-entrypoint" in docker and "useradd --uid 10001" in docker
    assert "setpriv --reuid=reqbot" in entry and "--no-new-privs" in entry and "--bounding-set=-all" in entry   # no root, and nothing to climb back with
    assert ["--app-gid", "10001"] == SERVICES["wall-runner"]["command"][-2:]


def test_the_guard_allows_exactly_the_image_and_folder_the_runner_uses():
    guard, runner = SERVICES["docker-guard"]["command"], SERVICES["wall-runner"]["command"]
    assert guard[guard.index("--image") + 1] == runner[runner.index("--image") + 1]
    assert guard[guard.index("--spool") + 1] == runner[runner.index("--spool") + 1]
    assert "docker_guard.py" in (ROOT / "deploy" / "Dockerfile.wall-runner").read_text(encoding="utf-8")


def test_the_settings_folder_is_kept_in_a_named_volume_and_handed_to_the_app_user():
    assert "reqbot-config:/root/.config/reqbot" in _mounts(SERVICES["reqbot"]) and "reqbot-config" in COMPOSE["volumes"]
    entry = (ROOT / "deploy" / "docker-entrypoint.sh").read_text(encoding="utf-8")
    assert "/root/.config/reqbot" in entry and "chown -R reqbot:reqbot" in entry       # a fresh named volume is owned by root


def test_only_the_gatekeeper_runs_as_the_administrator():
    runner, guard = SERVICES["wall-runner"], SERVICES["docker-guard"]
    assert runner["user"] == "10002:10001" and runner["cap_drop"] == ["ALL"] and "cap_add" not in runner
    assert guard["user"] == "0:10002" and "10002" in runner["group_add"]          # its socket's group holds the runner and not the app
    assert "guard-socket" not in str(SERVICES["reqbot"]["volumes"])
    for name in ("deploy/Dockerfile.wall-runner", "deploy/qdrant/Dockerfile"):
        users = [line.split()[1] for line in (ROOT / name).read_text(encoding="utf-8").splitlines() if line.startswith("USER ")]
        assert users[-1].split(":")[0] not in ("0", "root"), name
