#!/usr/bin/env python3
"""A narrow gate in front of the Docker socket, for the container wall's runner (docs/DEPLOYMENT.md, "The container wall").

Docker's socket is root on the host: whoever can talk to it can start a container that mounts the whole disk. The runner needs it for one thing, starting the sealed reader containers,
so the runner never gets the real socket. It talks to this guard instead, over a socket of its own, and the guard forwards only what the runner legitimately sends:

    * start ONE kind of container: the exact sealed-reader shape (no network, read-only, no capabilities, unprivileged user, our image, one read-only input folder under the spool,
      fixed environment and command, size limits). Anything else in the create request is refused, field by field: a field the guard does not know must be empty.
    * start, attach (output only), wait for, resize, inspect, kill and remove those containers, and nothing else: before any of that, the guard asks Docker whether the container
      carries the wall's label, so a container that is not a sealed reader cannot be touched through it.
    * list only labelled containers, read basic host facts (version, CPU count), and answer the client's version ping.

Everything else (images, volumes, networks, exec, swarm, other containers, building, pulling) is refused with 403. Every request on a connection is checked, not only the first.
Plain standard library, one file, no network of its own: it listens on a socket file and talks to another. Run it as the only holder of the real socket:

    python3 deploy/docker_guard.py --listen /run/guard/docker.sock --image reqbot:latest --spool /var/lib/reqbot/wall
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import socket
import socketserver
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, quote, urlencode, urlsplit

WALL_LABEL_KEY, WALL_LABEL_VALUE = "reqbot.wall-reader", "1"
NAME_PATTERN = re.compile(r"reqbot-wall-[0-9a-f]{32}")
ID_PATTERN = re.compile(r"[0-9a-f]{12,64}")
REF_PATTERN = re.compile(r"reqbot-wall-[0-9a-f]{32}|[0-9a-f]{12,64}")
API_PREFIX = re.compile(r"^/v[0-9]{1,2}\.[0-9]{1,2}(?=/)")
MAX_HEAD_BYTES = 16 * 1024
MAX_BODY_BYTES = 64 * 1024
UPSTREAM_TIMEOUT = 30.0

EXPECTED_ENV = {
    "HOME=/tmp", "HF_HOME=/tmp/hf", "HF_HUB_OFFLINE=1", "TRANSFORMERS_OFFLINE=1", "HF_HUB_DISABLE_TELEMETRY=1", "DO_NOT_TRACK=1", "DOCLING_ARTIFACTS_PATH=/models",
}
TMPFS_OPTIONS = re.compile(r"rw,noexec,nosuid,size=[0-9]{1,6}m")
HEADERS_FORWARDED = ("content-type", "content-length", "user-agent")


@dataclass
class Config:
    listen: Path
    image: str
    spool: Path
    upstream: str = "/var/run/docker.sock"
    models: Optional[Path] = None
    max_memory: int = 16 * 1024 ** 3
    max_cpus: float = 16.0
    max_pids: int = 1024
    max_readers: int = 4          # reader containers alive at once; the runner reads one PDF at a time plus a quick page-count lane, so this is generous


def label_filter_query() -> str:
    """The query that lists only the wall's containers."""
    return "filters=" + quote(json.dumps({"label": {f"{WALL_LABEL_KEY}={WALL_LABEL_VALUE}": True}}, separators=(",", ":")), safe="")


def _empty(value) -> bool:
    return value is None or value == "" or value == 0 or value is False or value == [] or value == {} or value == [0, 0]


# --------------------------------------------------------------------------- what may be created

def validate_create(body: object, cfg: Config) -> Optional[str]:
    """None if the create request is exactly a sealed reader; otherwise the reason it is refused (never echoes request content)."""
    if not isinstance(body, dict):
        return "not an object"
    host = body.get("HostConfig")
    if not isinstance(host, dict):
        return "no HostConfig"

    def need(cond: bool, what: str) -> Optional[str]:
        return None if cond else what

    top_expected = {
        "User": "65534:65534", "Image": cfg.image, "Entrypoint": ["python"], "Labels": {WALL_LABEL_KEY: WALL_LABEL_VALUE},
        "AttachStdin": False, "OpenStdin": False, "StdinOnce": False, "Tty": False, "AttachStdout": True, "AttachStderr": True,
    }
    for key, want in top_expected.items():
        if body.get(key) != want:
            return f"field {key}"
    for key in ("Hostname", "Domainname", "WorkingDir"):
        if body.get(key) not in ("", None):
            return f"field {key}"
    env = body.get("Env")
    if not isinstance(env, list) or any(not isinstance(e, str) or e not in EXPECTED_ENV for e in env):
        return "environment"
    vols = body.get("Volumes")
    if vols not in (None, {}) and not (isinstance(vols, dict) and set(vols) <= {"/in", "/models"}):
        return "field Volumes"
    if body.get("NetworkingConfig") not in (None, {}, {"EndpointsConfig": {}}):
        return "field NetworkingConfig"
    cmd = body.get("Cmd")
    if not isinstance(cmd, list) or any(not isinstance(c, str) for c in cmd) or cmd[:4] != ["-m", "pipeline.sealed_read", "/in/document.pdf", "-"]:
        return "command"
    rest = cmd[4:]
    if rest and rest[0] == "--pages-only":
        rest = rest[1:]
    if rest and not (len(rest) == 2 and rest[0] == "--max-pages" and re.fullmatch(r"[0-9]{1,5}", rest[1])):
        return "command"
    known = set(top_expected) | {"Hostname", "Domainname", "WorkingDir", "Env", "Volumes", "NetworkingConfig", "Cmd"}
    for key, value in body.items():
        if key not in known and key != "HostConfig" and not _empty(value):
            return f"field {key}"

    # --- the host side: everything that grants power
    binds = host.get("Binds")
    in_bind = re.compile(re.escape(str(cfg.spool)) + r"/run/[0-9a-f]{32}/in:/in:ro")
    models_bind = f"{cfg.models}:/models:ro" if cfg.models else None
    if not isinstance(binds, list) or not binds or not all(isinstance(b, str) for b in binds):
        return "mounts"
    if sum(1 for b in binds if in_bind.fullmatch(b)) != 1 or any(not in_bind.fullmatch(b) and b != models_bind for b in binds) or len(set(binds)) != len(binds):
        return "mounts"
    exact = {
        "NetworkMode": "none", "ReadonlyRootfs": True, "AutoRemove": True, "CapDrop": ["ALL"], "Privileged": False,
        "LogConfig": {"Type": "none", "Config": {}},
    }
    for key, want in exact.items():
        if host.get(key) != want:
            return f"field {key}"
    if host.get("SecurityOpt") not in (["no-new-privileges"], ["no-new-privileges:true"]):
        return "field SecurityOpt"
    tmpfs = host.get("Tmpfs")
    if not isinstance(tmpfs, dict) or set(tmpfs) != {"/tmp"} or not isinstance(tmpfs["/tmp"], str) or not TMPFS_OPTIONS.fullmatch(tmpfs["/tmp"]):  # NOSONAR - the sealed reader's own private memory folder, not a shared one on the host
        return "field Tmpfs"
    mem, swap = host.get("Memory"), host.get("MemorySwap")
    if not isinstance(mem, int) or isinstance(mem, bool) or not 0 < mem <= cfg.max_memory or swap != mem:
        return "field Memory"
    cpus = host.get("NanoCpus")
    if not isinstance(cpus, int) or isinstance(cpus, bool) or not 0 < cpus <= int(cfg.max_cpus * 1e9):
        return "field NanoCpus"
    pids = host.get("PidsLimit")
    if not isinstance(pids, int) or isinstance(pids, bool) or not 0 < pids <= cfg.max_pids:
        return "field PidsLimit"
    restart = host.get("RestartPolicy")
    if restart not in (None, {}) and not (isinstance(restart, dict) and restart.get("Name") in ("", "no") and not restart.get("MaximumRetryCount")):
        return "field RestartPolicy"
    if host.get("MemorySwappiness") not in (None, -1):
        return "field MemorySwappiness"
    handled = set(exact) | {"Binds", "SecurityOpt", "Tmpfs", "Memory", "MemorySwap", "NanoCpus", "PidsLimit", "RestartPolicy", "MemorySwappiness"}
    for key, value in host.items():
        if key not in handled and not _empty(value):   # a power the guard does not know about must be empty: host namespaces, devices, extra capabilities, links...
            return f"field {key}"
    return None


def canonical_create(doc: dict, cfg: Config) -> dict:
    """The body that is actually sent to Docker, rebuilt from the values just validated and nothing else. Docker's decoder matches field names without regard to case and takes the last of a
    repeated name, so forwarding the caller's own text could let a lower-case duplicate such as "readonlyrootfs" undo a setting that was checked; a body built here has no such room."""
    host = doc["HostConfig"]
    return {
        "User": "65534:65534", "Image": cfg.image, "Entrypoint": ["python"], "Labels": {WALL_LABEL_KEY: WALL_LABEL_VALUE},
        "AttachStdin": False, "AttachStdout": True, "AttachStderr": True, "Tty": False, "OpenStdin": False, "StdinOnce": False,
        "Env": list(doc["Env"]), "Cmd": list(doc["Cmd"]),
        "HostConfig": {
            "Binds": list(host["Binds"]), "LogConfig": {"Type": "none", "Config": {}}, "NetworkMode": "none", "AutoRemove": True, "CapDrop": ["ALL"], "Privileged": False,
            "ReadonlyRootfs": True, "SecurityOpt": ["no-new-privileges"], "Tmpfs": {"/tmp": host["Tmpfs"]["/tmp"]},  # NOSONAR - the sealed reader's own private memory folder, not a shared one on the host
            "Memory": host["Memory"], "MemorySwap": host["Memory"], "NanoCpus": host["NanoCpus"], "PidsLimit": host["PidsLimit"],
        },
    }


# --------------------------------------------------------------------------- what may be asked

@dataclass
class Verdict:
    allow: bool
    reason: str = ""
    query: Optional[str] = None      # replaces the request's query string when set
    container: Optional[str] = None  # a container the request names: it must carry the wall's label (checked by the caller against Docker)
    create_body: Optional[dict] = None
    upgrade: bool = False


def _query(raw: str) -> dict[str, list[str]]:
    return parse_qs(raw, keep_blank_values=True, max_num_fields=20)


def decide(method: str, target: str, body: bytes, cfg: Config) -> Verdict:
    """The routing rules. Pure: no I/O."""
    parts = urlsplit(target)
    path = API_PREFIX.sub("", parts.path, count=1)
    q = _query(parts.query)

    def deny(why: str) -> Verdict:
        return Verdict(False, why)

    def only(*names: str) -> bool:
        return set(q) <= set(names) and all(len(v) == 1 for v in q.values())   # a parameter given twice is read differently by different parsers: refuse it

    if path == "/_ping" and method in ("GET", "HEAD"):
        return Verdict(True, query="") if not q else deny("query")
    if path in ("/version", "/info") and method == "GET":
        return Verdict(True, query="") if not q else deny("query")
    if path == "/containers/json" and method == "GET":
        # Whatever the client asked for, only labelled containers are listed.
        return Verdict(True, query=label_filter_query())
    if path == "/containers/create" and method == "POST":
        names = q.get("name", [])
        if not only("name") or len(names) != 1 or not NAME_PATTERN.fullmatch(names[0]):
            return deny("name")
        if len(body) > MAX_BODY_BYTES:
            return deny("body size")
        try:
            doc = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return deny("body")
        why = validate_create(doc, cfg)
        return deny(f"create refused: {why}") if why else Verdict(True, create_body=canonical_create(doc, cfg), query=urlencode({"name": names[0]}))
    m = re.fullmatch(r"/containers/([^/]+)/(start|attach|wait|kill|resize|json)", path)
    if m and REF_PATTERN.fullmatch(m.group(1)):
        ref, action = m.groups()
        allowed_method = "GET" if action == "json" else "POST"
        if method != allowed_method:
            return deny("method")
        if action == "attach":
            if not only("stream", "stdout", "stderr") or any(v not in (["1"], ["0"], ["true"], ["false"]) for v in q.values()) or q.get("stdin"):
                return deny("attach options")   # output only: there is never a way to type into a reader
        elif action == "wait":
            if not only("condition") or q.get("condition", ["not-running"])[0] not in ("not-running", "next-exit", "removed"):
                return deny("wait options")
        elif action == "kill":
            if not only("signal") or not re.fullmatch(r"[A-Za-z0-9]{1,10}", q.get("signal", ["KILL"])[0]):
                return deny("kill options")
        elif action == "resize":
            if not only("h", "w") or any(not re.fullmatch(r"[0-9]{1,5}", v[0]) for v in q.values()):
                return deny("resize options")
        elif q:
            return deny("query")
        if body:
            return deny("body")
        return Verdict(True, container=ref, upgrade=(action == "attach"), query=urlencode({k: v[0] for k, v in q.items()}))
    m = re.fullmatch(r"/containers/([^/]+)", path)
    if m and method == "DELETE" and REF_PATTERN.fullmatch(m.group(1)):
        if not only("force", "v") or any(v not in (["1"], ["0"], ["true"], ["false"]) for v in q.values()):
            return deny("delete options")
        if body:
            return deny("body")
        return Verdict(True, container=m.group(1), query=urlencode({k: v[0] for k, v in q.items()}))
    return deny("not allowed")


# --------------------------------------------------------------------------- talking to Docker

class _Upstream(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float = UPSTREAM_TIMEOUT) -> None:
        super().__init__("docker", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


def _ask(cfg: Config, method: str, path: str) -> tuple[int, bytes]:
    conn = _Upstream(cfg.upstream)
    try:
        conn.request(method, path, headers={"Connection": "close"})
        r = conn.getresponse()
        return r.status, r.read(MAX_BODY_BYTES * 16)
    finally:
        conn.close()


def is_wall_container(cfg: Config, ref: str) -> bool:
    """Whether Docker says this container carries the wall's label (a container made by anything else is never touched through the guard)."""
    try:
        status, data = _ask(cfg, "GET", f"/containers/{ref}/json")
        if status != 200:
            return False
        labels = (json.loads(data).get("Config") or {}).get("Labels") or {}
        return labels.get(WALL_LABEL_KEY) == WALL_LABEL_VALUE
    except (OSError, ValueError, http.client.HTTPException):
        return False


STALE_CREATED_SECONDS = 120
_slots = threading.Lock()      # held from the count to the end of the create, so two creates cannot both see a free slot


def reader_count(cfg: Config, now: Optional[float] = None) -> int:
    """How many wall containers exist and could be using the machine: running, and created but not started yet (a compromised runner could otherwise create a pile and start them all
    at once). A container created and never started for a couple of minutes is a leftover of a runner that died between the two steps; it is removed so it cannot fill the limit."""
    import time
    try:
        status, data = _ask(cfg, "GET", "/containers/json?all=1&" + label_filter_query())
        if status != 200:
            return 10 ** 6
        count = 0
        for c in json.loads(data):
            state = c.get("State")
            if state == "created" and (now or time.time()) - int(c.get("Created", 0)) > STALE_CREATED_SECONDS:
                cid = str(c.get("Id", ""))
                if ID_PATTERN.fullmatch(cid):
                    _ask(cfg, "DELETE", f"/containers/{cid}?force=1")
                continue
            if state in ("created", "running", "paused", "restarting"):
                count += 1
        return count
    except (OSError, ValueError, TypeError, http.client.HTTPException):
        return 10 ** 6


# --------------------------------------------------------------------------- the proxy

def _refuse(sock: socket.socket, status: int, why: str) -> None:
    payload = json.dumps({"message": f"refused by the wall's docker guard: {why}"}).encode()
    reason = {403: "Forbidden", 400: "Bad Request", 429: "Too Many Requests", 502: "Bad Gateway"}.get(status, "Error")
    try:
        sock.sendall(f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode() + payload)
    except OSError:
        pass


def read_request(rfile) -> Optional[tuple[str, str, dict[str, str], bytes]]:
    """(method, target, lower-cased headers, body) for the next request on a connection, or None at a clean end. Raises ValueError on anything malformed."""
    line = rfile.readline(MAX_HEAD_BYTES + 1)
    if not line:
        return None
    if len(line) > MAX_HEAD_BYTES or not line.endswith(b"\r\n"):
        raise ValueError("request line")
    try:
        method, target, version = line.decode("ascii").rstrip("\r\n").split(" ")
    except (ValueError, UnicodeDecodeError):
        raise ValueError("request line") from None
    if not version.startswith("HTTP/1."):
        raise ValueError("version")
    headers: dict[str, str] = {}
    total = len(line)
    while True:
        h = rfile.readline(MAX_HEAD_BYTES + 1)
        total += len(h)
        if total > MAX_HEAD_BYTES or not h.endswith(b"\r\n"):
            raise ValueError("headers")
        if h == b"\r\n":
            break
        name, sep, value = h.decode("latin-1").rstrip("\r\n").partition(":")
        if not sep or not name or name != name.strip() or name.lower() in headers:   # a repeated header is how requests get smuggled past a gate
            raise ValueError("header")
        headers[name.lower()] = value.strip()
    if "transfer-encoding" in headers:
        raise ValueError("chunked bodies are not accepted")
    length = headers.get("content-length", "0")
    if not length.isdigit() or int(length) > MAX_BODY_BYTES:
        raise ValueError("body length")
    body = rfile.read(int(length)) if int(length) else b""
    if len(body) != int(length):
        raise ValueError("short body")
    return method, target, headers, body


def _pump(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    try:
        dst.shutdown(socket.SHUT_WR)
    except OSError:
        pass


class Handler(socketserver.StreamRequestHandler):
    cfg: Config

    def handle(self) -> None:
        cfg = self.cfg
        while True:
            try:
                req = read_request(self.rfile)
            except ValueError as e:
                _refuse(self.request, 400, str(e))
                return
            except OSError:
                return
            if req is None:
                return
            method, target, headers, body = req
            verdict = decide(method, target, body, cfg)
            if verdict.allow and verdict.container and not is_wall_container(cfg, verdict.container):
                verdict = Verdict(False, "not a sealed reader")
            if not verdict.allow:
                print(f"docker guard: refused {method} {urlsplit(target).path[:80]} ({verdict.reason})", file=sys.stderr, flush=True)
                _refuse(self.request, 403, verdict.reason)
                return
            if verdict.create_body is not None:
                with _slots:        # count and create as one step
                    if reader_count(cfg) >= cfg.max_readers:
                        _refuse(self.request, 429, "too many readers at once")
                        return
                    keep = self._forward(method, target, headers, body, verdict)
            else:
                keep = self._forward(method, target, headers, body, verdict)
            if not keep:
                return

    def _forward(self, method: str, target: str, headers: dict[str, str], body: bytes, verdict: Verdict) -> bool:
        """Send one checked request to Docker and relay the answer. True if the connection can carry another request. What is sent is rebuilt from the checked request: the
        path as matched, the query as parsed, the create body as validated (never the caller's own bytes), and a short list of headers."""
        path = urlsplit(target).path
        out_target = path + ("?" + verdict.query if verdict.query else "")
        headers = dict(headers)
        if verdict.create_body is not None:
            body = json.dumps(verdict.create_body, separators=(",", ":")).encode()
            headers["content-length"] = str(len(body))
            headers["content-type"] = "application/json"
        lines = [f"{method} {out_target} HTTP/1.1", "Host: docker"]
        lines += [f"{k.title()}: {headers[k]}" for k in HEADERS_FORWARDED if k in headers]
        if verdict.upgrade:
            lines += ["Connection: Upgrade", "Upgrade: tcp"]
        else:
            lines += ["Connection: close"]
        try:
            up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            up.settimeout(UPSTREAM_TIMEOUT)
            up.connect(self.cfg.upstream)
        except OSError:
            _refuse(self.request, 502, "docker is not reachable")
            return False
        try:
            up.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
            if verdict.upgrade:
                return self._tunnel(up)
            up.settimeout(None)
            while True:       # the answer, until Docker closes (it was told to)
                data = up.recv(65536)
                if not data:
                    return True
                self.request.sendall(data)
        except OSError:
            return False
        finally:
            up.close()

    def _tunnel(self, up: socket.socket) -> bool:
        """An attach: only if Docker really switched to a raw stream (101) does the connection become one. Any other answer is passed on and the connection is closed, so a refused
        attach can never leave the caller holding an ordinary connection that skips the checks."""
        head = b""
        while b"\r\n\r\n" not in head and len(head) < MAX_HEAD_BYTES:
            part = up.recv(4096)
            if not part:
                break
            head += part
        self.request.sendall(head)
        if not head.startswith((b"HTTP/1.1 101", b"HTTP/1.0 101")):
            return False
        up.settimeout(None)
        t = threading.Thread(target=_pump, args=(self.request, up), daemon=True)
        t.start()
        _pump(up, self.request)
        t.join(timeout=5)
        return False


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 16


def make_server(cfg: Config) -> Server:
    handler = type("BoundHandler", (Handler,), {"cfg": cfg})
    cfg.listen.parent.mkdir(parents=True, exist_ok=True)
    if cfg.listen.exists() or cfg.listen.is_symlink():
        cfg.listen.unlink()
    old = os.umask(0o117)       # the socket file is created 0660: the runner's user and group only
    try:
        return Server(str(cfg.listen), handler)
    finally:
        os.umask(old)


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="A narrow gate in front of the Docker socket, for the sealed-reader runner.")
    p.add_argument("--listen", type=Path, required=True, help="the socket file the runner connects to")
    p.add_argument("--upstream", default="/var/run/docker.sock")
    p.add_argument("--image", required=True, help="the one image sealed readers may be started from")
    p.add_argument("--spool", type=Path, required=True)
    p.add_argument("--models", type=Path, default=None)
    p.add_argument("--max-memory-gb", type=float, default=16.0)
    p.add_argument("--max-cpus", type=float, default=16.0)
    p.add_argument("--max-readers", type=int, default=4)
    a = p.parse_args(argv)
    cfg = Config(listen=a.listen, image=a.image, spool=a.spool.resolve(), upstream=a.upstream, models=a.models.resolve() if a.models else None,
                 max_memory=int(a.max_memory_gb * 1024 ** 3), max_cpus=a.max_cpus, max_readers=a.max_readers)
    server = make_server(cfg)
    print(f"docker guard listening on {cfg.listen} (image {cfg.image}, spool {cfg.spool})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
