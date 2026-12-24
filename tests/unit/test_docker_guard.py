"""The Docker guard in front of the runner's socket (deploy/docker_guard.py): only sealed readers can be made, and only they can be touched."""
import importlib.util
import json
import shutil
import socket
import socketserver
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("docker_guard", Path(__file__).resolve().parent.parent.parent / "deploy" / "docker_guard.py")
dg = importlib.util.module_from_spec(SPEC)
sys.modules["docker_guard"] = dg
SPEC.loader.exec_module(dg)

JOB = "0123456789abcdef0123456789abcdef"
SPOOL = "/var/lib/reqbot/wall"
ID = "4691ac08d504823f96c16f3a20ae4ac2ccb968098d825ecd23500829f272260b"


def make_cfg(tmp=None, models=None):
    return dg.Config(listen=Path("/tmp/x.sock"), image="reqbot:latest", spool=Path(SPOOL), models=Path(models) if models else None, **({"upstream": tmp} if tmp else {}))


def good_body(models=False, pages_only=False, max_pages=10):
    """The create request the Docker client sends for the runner's command (captured from a real `docker run`)."""
    binds = [f"{SPOOL}/run/{JOB}/in:/in:ro"] + (["/opt/models:/models:ro"] if models else [])
    return {
        "Hostname": "", "Domainname": "", "User": "65534:65534", "AttachStdin": False, "AttachStdout": True, "AttachStderr": True, "Tty": False, "OpenStdin": False, "StdinOnce": False,
        "Env": ["HF_HUB_OFFLINE=1", "TRANSFORMERS_OFFLINE=1", "HF_HUB_DISABLE_TELEMETRY=1", "DO_NOT_TRACK=1", "HOME=/tmp", "HF_HOME=/tmp/hf"] + (["DOCLING_ARTIFACTS_PATH=/models"] if models else []),
        "Cmd": ["-m", "pipeline.sealed_read", "/in/document.pdf", "-"] + (["--pages-only"] if pages_only else []) + (["--max-pages", str(max_pages)] if max_pages else []),
        "Image": "reqbot:latest", "Volumes": {}, "WorkingDir": "", "Entrypoint": ["python"], "Labels": {"reqbot.wall-reader": "1"},
        "HostConfig": {
            "Binds": binds, "ContainerIDFile": "", "LogConfig": {"Type": "none", "Config": {}}, "NetworkMode": "none", "PortBindings": {}, "RestartPolicy": {"Name": "no", "MaximumRetryCount": 0},
            "AutoRemove": True, "VolumeDriver": "", "VolumesFrom": None, "ConsoleSize": [0, 0], "CapAdd": None, "CapDrop": ["ALL"], "CgroupnsMode": "", "Dns": None, "DnsOptions": [], "DnsSearch": [],
            "ExtraHosts": None, "GroupAdd": None, "IpcMode": "", "Cgroup": "", "Links": None, "OomScoreAdj": 0, "PidMode": "", "Privileged": False, "PublishAllPorts": False, "ReadonlyRootfs": True,
            "SecurityOpt": ["no-new-privileges"], "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=2048m"}, "UTSMode": "", "UsernsMode": "", "ShmSize": 0, "Isolation": "", "CpuShares": 0,
            "Memory": 8 * 1024 ** 3, "NanoCpus": 4_000_000_000, "CgroupParent": "", "BlkioWeight": 0, "BlkioWeightDevice": [], "CpuPeriod": 0, "CpuQuota": 0, "CpusetCpus": "", "CpusetMems": "",
            "Devices": [], "DeviceCgroupRules": None, "DeviceRequests": None, "MemoryReservation": 0, "MemorySwap": 8 * 1024 ** 3, "MemorySwappiness": -1, "OomKillDisable": False, "PidsLimit": 512,
            "Ulimits": None, "CpuCount": 0, "CpuPercent": 0, "MaskedPaths": None, "ReadonlyPaths": None,
        },
        "NetworkingConfig": {"EndpointsConfig": {}},
    }


# --------------------------------------------------------------------------- what may be created

def test_the_runners_real_create_request_is_accepted_in_all_its_shapes():
    assert dg.validate_create(good_body(), make_cfg()) is None
    assert dg.validate_create(good_body(pages_only=True, max_pages=None), make_cfg()) is None
    assert dg.validate_create(good_body(models=True), make_cfg(models="/opt/models")) is None


def _set(path, value):
    def mutate(b):
        node = b
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
    return mutate


HOST = "HostConfig"
BAD = {
    "privileged": _set([HOST, "Privileged"], True),
    "host network": _set([HOST, "NetworkMode"], "host"),
    "default network": _set([HOST, "NetworkMode"], "bridge"),
    "writable root": _set([HOST, "ReadonlyRootfs"], False),
    "capability added": _set([HOST, "CapAdd"], ["SYS_ADMIN"]),
    "capabilities kept": _set([HOST, "CapDrop"], None),
    "no-new-privileges off": _set([HOST, "SecurityOpt"], ["seccomp=unconfined"]),
    "host pid": _set([HOST, "PidMode"], "host"),
    "host ipc": _set([HOST, "IpcMode"], "host"),
    "host uts": _set([HOST, "UTSMode"], "host"),
    "user namespace": _set([HOST, "UsernsMode"], "host"),
    "device": _set([HOST, "Devices"], [{"PathOnHost": "/dev/sda", "PathInContainer": "/dev/sda", "CgroupPermissions": "rwm"}]),
    "gpu": _set([HOST, "DeviceRequests"], [{"Driver": "nvidia"}]),
    "volumes from": _set([HOST, "VolumesFrom"], ["other"]),
    "links": _set([HOST, "Links"], ["x:y"]),
    "extra hosts": _set([HOST, "ExtraHosts"], ["a:1.2.3.4"]),
    "port published": _set([HOST, "PortBindings"], {"80/tcp": [{"HostPort": "80"}]}),
    "mounts api": _set([HOST, "Mounts"], [{"Type": "bind", "Source": "/", "Target": "/x"}]),
    "sysctls": _set([HOST, "Sysctls"], {"net.ipv4.ip_forward": "1"}),
    "runtime": _set([HOST, "Runtime"], "other"),
    "init": _set([HOST, "Init"], True),
    "cgroup parent": _set([HOST, "CgroupParent"], "/x"),
    "restart always": _set([HOST, "RestartPolicy"], {"Name": "always", "MaximumRetryCount": 0}),
    "keeps its logs": _set([HOST, "LogConfig"], {"Type": "json-file", "Config": {}}),
    "does not remove itself": _set([HOST, "AutoRemove"], False),
    "memory unbounded": _set([HOST, "Memory"], 0),
    "memory huge": _set([HOST, "Memory"], 10 ** 13),
    "swap differs": _set([HOST, "MemorySwap"], 10 ** 11),
    "cpus huge": _set([HOST, "NanoCpus"], 10 ** 12),
    "pids unbounded": _set([HOST, "PidsLimit"], 0),
    "pids huge": _set([HOST, "PidsLimit"], 10 ** 6),
    "tmpfs can run programs": _set([HOST, "Tmpfs"], {"/tmp": "rw,exec,size=2048m"}),
    "tmpfs elsewhere": _set([HOST, "Tmpfs"], {"/etc": "rw,noexec,nosuid,size=1m"}),
    "whole disk mounted": _set([HOST, "Binds"], ["/:/in:ro"]),
    "input writable": _set([HOST, "Binds"], [f"{SPOOL}/run/{JOB}/in:/in:rw"]),
    "input outside the spool": _set([HOST, "Binds"], [f"/etc/run/{JOB}/in:/in:ro"]),
    "spool traversal": _set([HOST, "Binds"], [f"{SPOOL}/run/../../{JOB}/in:/in:ro"]),
    "docker socket": _set([HOST, "Binds"], [f"{SPOOL}/run/{JOB}/in:/in:ro", "/var/run/docker.sock:/s"]),
    "no mounts": _set([HOST, "Binds"], []),
    "other image": _set(["Image"], "alpine"),
    "root user": _set(["User"], "0"),
    "no user": _set(["User"], ""),
    "other entrypoint": _set(["Entrypoint"], ["sh"]),
    "no entrypoint": _set(["Entrypoint"], None),
    "other command": _set(["Cmd"], ["-c", "import os"]),
    "command with extras": _set(["Cmd"], ["-m", "pipeline.sealed_read", "/in/document.pdf", "-", "--max-pages", "5", "; rm"]),
    "page count not a number": _set(["Cmd"], ["-m", "pipeline.sealed_read", "/in/document.pdf", "-", "--max-pages", "x"]),
    "other module": _set(["Cmd"], ["-m", "http.server", "/in/document.pdf", "-"]),
    "loaded library": _set(["Env"], ["LD_PRELOAD=/tmp/x.so"]),
    "extra variable": _set(["Env"], ["HOME=/tmp", "PYTHONSTARTUP=/tmp/x"]),
    "stdin attached": _set(["AttachStdin"], True),
    "terminal": _set(["Tty"], True),
    "label missing": _set(["Labels"], {}),
    "extra label": _set(["Labels"], {"reqbot.wall-reader": "1", "x": "y"}),
    "working dir": _set(["WorkingDir"], "/"),
    "volume declared": _set(["Volumes"], {"/host": {}}),
    "unknown top field": _set(["SomethingNew"], "yes"),
    "unknown host field": _set([HOST, "SomethingNew"], "yes"),
    "network attached": _set(["NetworkingConfig"], {"EndpointsConfig": {"bridge": {}}}),
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_every_way_to_widen_a_reader_is_refused(name):
    body = good_body()
    BAD[name](body)
    assert dg.validate_create(body, make_cfg()), name


def test_a_second_mount_is_only_the_named_models_folder_and_only_when_configured():
    body = good_body(models=True)
    assert dg.validate_create(body, make_cfg()) is not None                        # no models folder configured: that bind is not allowed
    body["HostConfig"]["Binds"][1] = "/opt/other:/models:ro"
    assert dg.validate_create(body, make_cfg(models="/opt/models")) is not None
    body = good_body()
    body["HostConfig"]["Binds"] = [body["HostConfig"]["Binds"][0]] * 2
    assert dg.validate_create(body, make_cfg()) is not None                        # two input mounts


def test_things_that_are_not_objects_are_refused():
    for junk in (None, [], "x", 5, {}, {"HostConfig": []}):
        assert dg.validate_create(junk, make_cfg())


# --------------------------------------------------------------------------- what may be asked

def D(method, target, body=b"", cfg=None):
    return dg.decide(method, target, body, cfg or make_cfg())


def test_the_calls_the_runner_makes_are_allowed():
    name = f"reqbot-wall-{JOB}"
    assert D("HEAD", "/_ping").allow and D("GET", "/v1.56/info").allow and D("GET", "/v1.56/version").allow
    assert D("POST", f"/v1.56/containers/create?name={name}", json.dumps(good_body()).encode()).allow
    for tail, method in (("start", "POST"), ("wait?condition=removed", "POST"), ("kill", "POST"), ("json", "GET"), ("resize?h=10&w=10", "POST"), ("attach?stderr=1&stdout=1&stream=1", "POST")):
        v = D(method, f"/v1.56/containers/{ID}/{tail}")
        assert v.allow and v.container == ID, tail
    assert D("POST", f"/v1.56/containers/{name}/kill").allow          # the runner kills by name
    assert D("DELETE", f"/v1.56/containers/{ID}?force=1").allow
    assert D("POST", f"/v1.56/containers/{ID}/attach?stdout=1&stream=1").upgrade


def test_listing_is_forced_to_the_wall_label_whatever_the_client_asked():
    v = D("GET", "/v1.56/containers/json?all=1&filters=%7B%7D")
    assert v.allow and "reqbot.wall-reader" in v.query and "all=" not in v.query


@pytest.mark.parametrize("method,target", [
    ("POST", "/v1.56/containers/create"),                                             # no name
    ("POST", "/v1.56/containers/create?name=evil"),
    ("POST", "/v1.56/containers/create?name=reqbot-wall-" + JOB + "&platform=x"),
    ("POST", f"/v1.56/containers/{ID}/exec"),
    ("POST", f"/v1.56/containers/{ID}/attach?stdin=1&stdout=1"),                      # typing into a reader
    ("POST", f"/v1.56/containers/{ID}/attach?logs=1"),
    ("POST", f"/v1.56/containers/{ID}/update"),
    ("POST", f"/v1.56/containers/{ID}/stop"),
    ("POST", f"/v1.56/containers/{ID}/wait?condition=evil"),
    ("POST", f"/v1.56/containers/{ID}/kill?signal=a;b"),
    ("GET", f"/v1.56/containers/{ID}/archive?path=/"),
    ("PUT", f"/v1.56/containers/{ID}/archive?path=/"),
    ("GET", f"/v1.56/containers/{ID}/logs"),
    ("GET", f"/v1.56/containers/{ID}/export"),
    ("POST", "/v1.56/containers/prune"),
    ("POST", "/containers/../containers/create?name=reqbot-wall-" + JOB),
    ("GET", "/v1.56/containers/other_name/json"),                                     # not a wall name or an id
    ("GET", "/v1.56/images/json"), ("POST", "/v1.56/images/create?fromImage=alpine"), ("POST", "/v1.56/build"),
    ("GET", "/v1.56/volumes"), ("POST", "/v1.56/volumes/create"), ("GET", "/v1.56/networks"), ("POST", "/v1.56/networks/create"),
    ("GET", "/v1.56/secrets"), ("POST", "/v1.56/swarm/init"), ("POST", "/v1.56/exec/abc/start"), ("GET", "/v1.56/events"),
    ("GET", "/v1.56/info?x=1"), ("GET", "/"), ("DELETE", "/v1.56/images/alpine"), ("POST", "/v1.56/auth"), ("POST", "/v1.56/commit"),
    ("GET", f"/v1.56/containers/{ID}/json?size=1"),
])
def test_everything_else_is_refused(method, target):
    assert not D(method, target, b"{}").allow, target


def test_an_oversized_or_broken_create_body_is_refused():
    name = f"/v1.56/containers/create?name=reqbot-wall-{JOB}"
    assert not D("POST", name, b"x" * (dg.MAX_BODY_BYTES + 1)).allow
    assert not D("POST", name, b"{not json").allow
    assert not D("POST", name, b"\xff\xfe").allow


def test_request_parsing_refuses_smuggling_shapes():
    import io

    def parse(raw):
        return dg.read_request(io.BytesIO(raw))

    assert parse(b"GET /_ping HTTP/1.1\r\nHost: docker\r\n\r\n")[:2] == ("GET", "/_ping")
    assert parse(b"") is None
    for raw in (
        b"GET /_ping HTTP/1.1\r\nContent-Length: 0\r\nContent-Length: 5\r\n\r\n",              # a repeated header
        b"POST /x HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
        b"POST /x HTTP/1.1\r\nContent-Length: 99999999\r\n\r\n",
        b"POST /x HTTP/1.1\r\nContent-Length: 10\r\n\r\nshort",
        b"POST /x HTTP/1.1\r\nContent-Length: -1\r\n\r\n",
        b"GET /x HTTP/2\r\n\r\n",
        b"GET  /x HTTP/1.1\r\n\r\n",
        b"GET /x HTTP/1.1\nHost: x\n\n",
        b"GET /x HTTP/1.1\r\n Host: x\r\n\r\n",
        b"A" * 20000,
    ):
        with pytest.raises(ValueError):
            parse(raw)


# --------------------------------------------------------------------------- the proxy, against a pretend Docker

class FakeDocker:
    """A stand-in for the real socket: records what reaches it and answers like Docker."""

    def __init__(self, path, containers):
        self.seen = []
        self.containers = containers          # ref -> labels
        fake = self

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                req = dg.read_request(self.rfile)
                if req is None:
                    return
                method, target, headers, body = req
                fake.seen.append((method, target, headers, body))
                path_only = target.split("?")[0]
                code, payload = 200, b"{}"
                if path_only.endswith("/json") and "/containers/" in path_only and "/containers/json" not in path_only:
                    ref = path_only.split("/")[-2]
                    if ref in fake.containers:
                        payload = json.dumps({"Config": {"Labels": fake.containers[ref]}}).encode()
                    else:
                        code, payload = 404, b'{"message":"no such container"}'
                elif path_only.endswith("/containers/create") and fake.on_create:
                    fake.on_create()          # like Docker: the container exists by the time the create is answered
                elif path_only.endswith("/containers/json"):
                    payload = json.dumps(fake.listing).encode()
                elif path_only.endswith("/attach") and fake.attach == "upgrade":
                    self.wfile.write(b"HTTP/1.1 101 UPGRADED\r\nConnection: Upgrade\r\nUpgrade: tcp\r\n\r\nhello")
                    return
                elif path_only.endswith("/attach"):
                    code, payload = 400, b'{"message":"unsupported"}'
                self.wfile.write(f"HTTP/1.1 {code} X\r\nContent-Type: application/json\r\nContent-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode() + payload)

        self.listing = []
        self.on_create = None
        self.attach = "error"
        self.server = socketserver.ThreadingUnixStreamServer(path, H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stack():
    base = Path(tempfile.mkdtemp(prefix="dg", dir="/tmp"))
    fake = FakeDocker(str(base / "docker.sock"), {"a" * 64: {"reqbot.wall-reader": "1"}, "b" * 64: {"app": "other"}})
    cfg = dg.Config(listen=base / "guard.sock", image="reqbot:latest", spool=Path(SPOOL), upstream=str(base / "docker.sock"))
    server = dg.make_server(cfg)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield cfg, fake
    server.shutdown()
    server.server_close()
    fake.stop()
    shutil.rmtree(base, ignore_errors=True)


def _one_response(s) -> bytes:
    """Read one HTTP response (head plus Content-Length bytes) from the socket."""
    data = b""
    while b"\r\n\r\n" not in data:
        part = s.recv(65536)
        if not part:
            return data
        data += part
    head, _, rest = data.partition(b"\r\n\r\n")
    size = 0
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b": ")
        if name.lower() == b"content-length":
            size = int(value)
    while len(rest) < size:
        part = s.recv(65536)
        if not part:
            break
        rest += part
    return head + b"\r\n\r\n" + rest


def talk(cfg, *raws):
    """Send raw requests on one connection, one at a time; return all the answers."""
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(5)
    s.connect(str(cfg.listen))
    out = b""
    try:
        for raw in raws:
            s.sendall(raw)
            out += _one_response(s)
    except OSError:
        pass
    finally:
        s.close()
    return out


def req(method, target, body=b"", extra=""):
    return f"{method} {target} HTTP/1.1\r\nHost: docker\r\nContent-Length: {len(body)}\r\n{extra}\r\n".encode() + body


def test_an_allowed_request_reaches_docker_and_the_answer_comes_back(stack):
    cfg, fake = stack
    out = talk(cfg, req("GET", "/v1.56/info"))
    assert out.startswith(b"HTTP/1.1 200") and [m for m, *_ in fake.seen] == ["GET"]


def test_a_refused_request_never_reaches_docker(stack):
    cfg, fake = stack
    out = talk(cfg, req("GET", "/v1.56/images/json"))
    assert out.startswith(b"HTTP/1.1 403") and fake.seen == []


def test_every_request_on_a_connection_is_checked_not_just_the_first(stack):
    cfg, fake = stack
    out = talk(cfg, req("GET", "/v1.56/info"), req("GET", "/v1.56/images/json"))
    assert b"HTTP/1.1 200" in out and b"HTTP/1.1 403" in out
    assert [t for _, t, *_ in fake.seen] == ["/v1.56/info"]


def test_a_container_that_is_not_a_sealed_reader_cannot_be_touched(stack):
    cfg, fake = stack
    for tail, method in (("kill", "POST"), ("start", "POST"), ("json", "GET")):
        out = talk(cfg, req(method, f"/v1.56/containers/{'b' * 64}/{tail}"))
        assert out.startswith(b"HTTP/1.1 403"), tail
    assert not any("/kill" in t or "/start" in t for _, t, *_ in fake.seen)      # only the label look-ups reached Docker
    out = talk(cfg, req("POST", f"/v1.56/containers/{'a' * 64}/kill"))
    assert out.startswith(b"HTTP/1.1 200") and any(t.endswith("/kill") for _, t, *_ in fake.seen)
    out = talk(cfg, req("POST", f"/v1.56/containers/{'c' * 64}/kill"))                # one that does not exist
    assert out.startswith(b"HTTP/1.1 403")


def test_listing_asks_docker_for_the_wall_label_only(stack):
    cfg, fake = stack
    talk(cfg, req("GET", "/v1.56/containers/json?all=1"))
    target = [t for m, t, *_ in fake.seen if "/containers/json" in t][-1]
    assert "reqbot.wall-reader" in target and "all=1" not in target


def test_create_forwards_a_rebuilt_body_and_only_when_it_is_a_reader(stack):
    cfg, fake = stack
    body = json.dumps(good_body()).encode()
    out = talk(cfg, req("POST", f"/v1.56/containers/create?name=reqbot-wall-{JOB}", body))
    assert out.startswith(b"HTTP/1.1 200") and json.loads(fake.seen[-1][3]) == dg.canonical_create(good_body(), cfg)    # Docker gets the rebuilt body, never the caller's own text
    n = len(fake.seen)
    evil = good_body()
    evil["HostConfig"]["Privileged"] = True
    out = talk(cfg, req("POST", f"/v1.56/containers/create?name=reqbot-wall-{JOB}", json.dumps(evil).encode()))
    assert out.startswith(b"HTTP/1.1 403") and len(fake.seen) == n


def test_too_many_readers_at_once_are_refused(stack):
    cfg, fake = stack
    fake.listing = [{"Id": "a" * 64, "State": "running", "Created": 0}] * (cfg.max_readers - 1) + [{"Id": "b" * 64, "State": "created", "Created": 2 ** 40}]   # a created-but-not-started one counts too
    body = json.dumps(good_body()).encode()
    out = talk(cfg, req("POST", f"/v1.56/containers/create?name=reqbot-wall-{JOB}", body))
    assert out.startswith(b"HTTP/1.1 429")


def test_headers_the_client_adds_are_not_passed_on(stack):
    cfg, fake = stack
    talk(cfg, req("GET", "/v1.56/info", extra="X-Registry-Auth: secret\r\nX-Forwarded-For: 1.2.3.4\r\n"))
    names = {k for k in fake.seen[-1][2]}
    assert "x-registry-auth" not in names and "x-forwarded-for" not in names and fake.seen[-1][2]["connection"] == "close"


def test_the_socket_file_is_not_open_to_everyone(stack):
    cfg, _ = stack
    assert (cfg.listen.stat().st_mode & 0o007) == 0


def test_a_lower_case_alias_cannot_undo_a_checked_setting_because_only_a_rebuilt_body_is_forwarded(stack):
    """Docker matches JSON field names without regard to case and takes the last: an alias like "readonlyrootfs": false after the real field must never reach it."""
    cfg, fake = stack
    evil = good_body()
    evil["HostConfig"].update({"readonlyrootfs": False, "networkmode": "", "memory": 0, "privileged": True, "capadd": [], "binds": ["/:/host"], "restartpolicy": {"Name": "always"}})
    evil["HostConfig"]["RestartPolicy"] = {"Name": "no", "name": "always"}
    evil.update({"user": "0", "image": "alpine", "cmd": ["sh"]})
    out = talk(cfg, req("POST", f"/v1.56/containers/create?name=reqbot-wall-{JOB}", json.dumps(evil).encode()))
    assert out.startswith(b"HTTP/1.1 403")          # the loud aliases are refused outright (a truthy one is a widened reader)
    assert not any("/containers/create" in t for _, t, *_ in fake.seen)
    sent = [b for m, t, h, b in fake.seen if "/containers/create" in t]
    for body in sent:
        doc = json.loads(body)
        lowered = [k.lower() for k in doc] + [k.lower() for k in doc["HostConfig"]]
        assert len(lowered) == len(set(lowered))                       # no two names that differ only by case
        assert doc["HostConfig"]["ReadonlyRootfs"] is True and doc["HostConfig"]["NetworkMode"] == "none" and doc["HostConfig"]["Privileged"] is False
        assert "RestartPolicy" not in doc["HostConfig"] and doc["User"] == "65534:65534" and doc["Image"] == "reqbot:latest"
    # the same body without the loud aliases (only quiet, empty ones) is accepted, and what Docker gets is rebuilt
    quiet = good_body()
    quiet["HostConfig"]["readonlyrootfs"] = False
    quiet["HostConfig"]["RestartPolicy"] = {"Name": "no", "name": "always"}
    out = talk(cfg, req("POST", f"/v1.56/containers/create?name=reqbot-wall-{JOB}", json.dumps(quiet).encode()))
    assert out.startswith(b"HTTP/1.1 200")
    doc = json.loads([b for m, t, h, b in fake.seen if "/containers/create" in t][-1])
    assert "readonlyrootfs" not in doc["HostConfig"] and "RestartPolicy" not in doc["HostConfig"] and doc["HostConfig"]["ReadonlyRootfs"] is True
    assert "Content-Length" not in doc and sorted(doc) == sorted(dg.canonical_create(quiet, cfg))


def test_the_forwarded_query_is_rebuilt_and_a_repeated_parameter_is_refused():
    assert not D("POST", f"/v1.56/containers/{ID}/kill?signal=KILL&signal=STOP").allow
    assert not D("POST", f"/v1.56/containers/{ID}/wait?condition=removed&condition=evil").allow
    v = D("POST", f"/v1.56/containers/{ID}/wait?condition=removed")
    assert v.query == "condition=removed"
    assert D("POST", f"/v1.56/containers/{ID}/start").query == ""
    assert not D("POST", f"/v1.56/containers/{ID}/start", b"{}").allow
    assert not D("POST", f"/v1.56/containers/{ID}/attach?stdout=1", b"x").allow


def test_a_refused_attach_never_leaves_an_unchecked_connection(stack):
    """If Docker does not switch to a raw stream (for example an API version it rejects), the connection is closed, so nothing sent next can skip the checks."""
    cfg, fake = stack
    fake.attach = "error"
    out = talk(cfg, req("POST", f"/v99.99/containers/{'a' * 64}/attach?stdout=1&stream=1"), req("GET", "/v1.56/images/json"))
    assert b"HTTP/1.1 400" in out
    assert not any("/images/json" in t for _, t, *_ in fake.seen)


def test_a_real_attach_becomes_a_raw_stream(stack):
    cfg, fake = stack
    fake.attach = "upgrade"
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(5)
    s.connect(str(cfg.listen))
    s.sendall(req("POST", f"/v1.56/containers/{'a' * 64}/attach?stdout=1&stream=1", extra="Connection: Upgrade\r\nUpgrade: tcp\r\n"))
    got = b""
    while b"hello" not in got:
        part = s.recv(4096)
        if not part:
            break
        got += part
    s.close()
    assert got.startswith(b"HTTP/1.1 101") and got.endswith(b"hello")


def test_readers_that_were_created_and_never_started_are_cleared_and_do_not_fill_the_limit(stack):
    cfg, fake = stack
    old = {"Id": "d" * 64, "State": "created", "Created": 1}
    fake.listing = [old] * 10
    assert dg.reader_count(cfg, now=10_000) == 0
    assert sum(1 for m, *_ in fake.seen if m == "DELETE") == 10
    fake.listing = [{"Id": "a" * 64, "State": "running", "Created": 1}, {"Id": "e" * 64, "State": "created", "Created": 9_990}, {"Id": "f" * 64, "State": "exited", "Created": 1}]
    assert dg.reader_count(cfg, now=10_000) == 2          # running plus freshly created; exited is not counted


def test_two_creates_at_the_same_time_cannot_both_take_the_last_slot(stack):
    cfg, fake = stack
    fake.listing = [{"Id": "a" * 64, "State": "running", "Created": 0}] * (cfg.max_readers - 1)
    body = json.dumps(good_body()).encode()
    results = []

    def created():
        time.sleep(0.3)          # a create takes a while: without the lock the second request would count during this gap and also be let in
        fake.listing = fake.listing + [{"Id": "b" * 64, "State": "created", "Created": 2 ** 40}]

    fake.on_create = created

    def one():
        results.append(talk(cfg, req("POST", f"/v1.56/containers/create?name=reqbot-wall-{JOB}", body))[:12])

    threads = [threading.Thread(target=one) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [b"HTTP/1.1 200", b"HTTP/1.1 429"]
