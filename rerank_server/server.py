"""Reranker service: loads a cross-encoder on demand and scores (query, text) pairs over HTTP.

POST /rerank {"query": str, "texts": [str]} -> {"scores": [float], "seconds": float}
GET  /health -> {"status": "ok", "loaded": bool, "device": "cuda" | "cpu"}

A request loads the model if it isn't already loaded, uses it, and resets an idle
clock. After RERANK_IDLE_SECONDS of no /rerank calls, the model is dropped from GPU
memory -- the same behavior Ollama already has by default (measured 2026-10-29:
Ollama evicts an idle model after 5 minutes). The next request reloads it (measured
warm-cache load: ~5 seconds -- the 2-minute figure seen once was a one-time model
download, not a normal reload). Set RERANK_IDLE_SECONDS=0 to disable eviction
entirely (Tyler's "admin-only always-on" case) -- not exposed as a CLI flag on
purpose, since an ordinary deployment should not need it.

Deliberately no separate warm-up/pre-load signal: Tyler's call, 2026-10-29 -- a
proactive "wake it up early" ping only ever helps the very first request after this
process starts, since every later idle-unload cycle during normal operation isn't
covered by a one-time startup signal anyway. That's not enough benefit for the
background thread, extra endpoint, and caller-side wiring it would take.
"""
import json
import os
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = os.environ.get("RERANK_MODEL", "BAAI/bge-reranker-v2-m3")
HOST = os.environ.get("RERANK_HOST", "0.0.0.0")
PORT = int(os.environ.get("RERANK_PORT", "8732"))
IDLE_SECONDS = float(os.environ.get("RERANK_IDLE_SECONDS", "900"))  # 0 = never unload
MAX_LENGTH = 256
BATCH = 16
# With both set, the service answers only over TLS. The Compose example sets them to the certificate made for each install.
TLS_CERT = os.environ.get("RERANK_TLS_CERT", "").strip()
TLS_KEY = os.environ.get("RERANK_TLS_KEY", "").strip()

_lock = threading.RLock()  # re-entrant: score() holds it across load + busy-mark
_tokenizer = None
_model = None
_device = None
_last_used = 0.0
_busy = 0  # count of requests currently using the model -- never unload while > 0


def _ensure_loaded():
    """Load the model if it isn't already, and record this as recent use. Thread-safe --
    concurrent requests arriving while unloaded must not each start their own load."""
    global _tokenizer, _model, _device, _last_used
    with _lock:
        if _model is not None:
            _last_used = time.monotonic()
            return
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer
        _device = "cuda" if torch.cuda.is_available() else "cpu"
        print(f"loading {MODEL} on {_device} ...", flush=True)
        t0 = time.time()
        _tokenizer = AutoTokenizer.from_pretrained(MODEL)
        model = AutoModelForSequenceClassification.from_pretrained(MODEL).eval()
        try:
            model = model.to(_device)
        except Exception as exc:
            # The GPU is already full (other programs share it): run on the CPU instead of failing.
            if _device == "cpu" or not _gpu_trouble(exc):
                raise
            print("GPU too full to load the reranker -- loading it on the CPU instead", flush=True)
            model = model.to("cpu")
            _device = "cpu"
            torch.cuda.empty_cache()
        _model = model
        _last_used = time.monotonic()  # after the load, so a slow load can't look "already idle"
        print(f"ready ({time.time() - t0:.1f}s)", flush=True)


def _unload_if_idle():
    """Background loop: drop the model from GPU memory after IDLE_SECONDS of no use.
    Disabled entirely when IDLE_SECONDS <= 0. Never unloads while a request is actively
    using the model (_busy > 0) -- a slow or large single request must not have its
    model pulled out from under it mid-flight."""
    global _tokenizer, _model
    if IDLE_SECONDS <= 0:
        return
    while True:
        time.sleep(min(30, IDLE_SECONDS))
        with _lock:
            if _model is not None and _busy == 0 and time.monotonic() - _last_used >= IDLE_SECONDS:
                import torch
                print("idle timeout -- unloading model", flush=True)
                _tokenizer = None
                _model = None
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()


def _gpu_trouble(exc: Exception) -> bool:
    """True for the failures a full or contended GPU produces (out of memory, or a model that was
    half-moved between devices by a concurrent fallback)."""
    import torch
    oom = getattr(torch.cuda, "OutOfMemoryError", None)
    if oom is not None and isinstance(exc, oom):
        return True
    text = str(exc).lower()
    return "out of memory" in text or "same device" in text


def _move_to_cpu():
    """Move the loaded model to the CPU (ordinary RAM). Other programs share this GPU (for example
    Ollama's query-rewrite model), so it can fill up; slower beats failing. The model returns to the
    GPU the next time it is loaded after an idle unload."""
    global _device
    import torch
    with _lock:
        if _model is not None and _device != "cpu":
            print("GPU out of memory or contended -- moving the reranker to the CPU", flush=True)
            _model.to("cpu")
            _device = "cpu"
            if torch.cuda.is_available():
                torch.cuda.empty_cache()


def _score_batch(query: str, batch: list[str]) -> list[float]:
    for attempt in (0, 1):
        with _lock:
            tokenizer, model, device = _tokenizer, _model, _device
        try:
            enc = tokenizer([query] * len(batch), batch, padding=True, truncation=True,
                            max_length=MAX_LENGTH, return_tensors="pt").to(device)
            return model(**enc).logits.view(-1).tolist()
        except Exception as exc:
            if attempt == 0 and device != "cpu" and _gpu_trouble(exc):
                _move_to_cpu()
                continue
            raise
    raise RuntimeError("unreachable")


def score(query: str, texts: list[str]) -> list[float]:
    global _busy, _last_used
    import torch
    with _lock:  # load and mark busy in one step: no gap for the idle-unload thread to slip into
        _ensure_loaded()
        _busy += 1
    try:
        out: list[float] = []
        with torch.no_grad():
            for start in range(0, len(texts), BATCH):
                out.extend(_score_batch(query, texts[start:start + BATCH]))
        return out
    finally:
        with _lock:
            _busy -= 1
            _last_used = time.monotonic()  # restart the idle clock from completion, not start


class Handler(BaseHTTPRequestHandler):
    timeout = 60   # a caller that connects and says nothing does not hold a thread for ever

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if self.path == "/health":
            self._send(200, {"status": "ok", "loaded": _model is not None, "device": _device})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path == "/rerank":
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                t0 = time.time()
                scores = score(body["query"], body["texts"])
                self._send(200, {"scores": scores, "seconds": time.time() - t0})
            except Exception as exc:
                self._send(400, {"error": str(exc)})
        else:
            self._send(404, {"error": "not found"})

    def _send(self, code: int, payload: dict):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def make_server(address: tuple[str, int], cert: str = "", key: str = "") -> ThreadingHTTPServer:
    """The HTTP server, wrapped in TLS when a certificate and key are given. One without the other is a mistake, not a reason to serve in the clear."""
    if bool(cert) != bool(key):
        raise SystemExit("Set both RERANK_TLS_CERT and RERANK_TLS_KEY, or neither.")
    server = ThreadingHTTPServer(address, Handler)
    if cert:
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(cert, key)
        # The handshake happens on the first read, in the request's own thread, so a slow caller does not stall the others.
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    return server


if __name__ == "__main__":
    threading.Thread(target=_unload_if_idle, daemon=True).start()
    server = make_server((HOST, PORT), TLS_CERT, TLS_KEY)
    if not TLS_CERT:
        print("WARNING: no certificate set, so questions and passages arrive unencrypted (see docs/DEPLOYMENT.md)", flush=True)
    print(f"listening on {HOST}:{PORT}, {'TLS' if TLS_CERT else 'plain HTTP'} (idle unload: "
          f"{'disabled' if IDLE_SECONDS <= 0 else f'{IDLE_SECONDS:.0f}s'})", flush=True)
    server.serve_forever()
