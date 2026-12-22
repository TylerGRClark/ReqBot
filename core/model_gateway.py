"""One place that decides which model server each job talks to.

Every generation job has a ROLE. By default each role uses the local Ollama server at `ollama_url`, through the same `ollama` client as before, so the default behaves
exactly as it did. An operator can point a role at another server that speaks the OpenAI-style HTTP API (OpenAI itself, vLLM, the llama.cpp server, LM Studio, a company
gateway, or Ollama's own `/v1`) with two settings:

    "connections":      {"gateway": {"type": "openai", "base_url": "https://models.example.mil/v1", "api_key_env": "REQBOT_GATEWAY_KEY"}}
    "role_connections": {"synthesis": "gateway", "rewrite": "gateway"}

Optional per connection: "timeout" (seconds) and "min_output_tokens" (the least room to answer in; models that reason before answering can spend a small limit
entirely on reasoning and return nothing; structured answers get at least 1000 unless set).

A connection holds the NAME of the environment variable with the key, never the key. A role that names a connection which does not exist, or an OpenAI-style connection
whose key variable is empty, is an error: there is no silent fall back to another server. Jobs move onto it one at a time.

OpenAIClient answers like ollama.Client for the calls ReqBot makes (`generate(...).response`, `embed(...).embeddings`), so a call site only changes how it gets its client.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from types import SimpleNamespace
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

# "hyde" uses the rewrite role's connection unless it is given its own.
ROLES = ("rewrite", "hyde", "synthesis", "labeling", "questions", "criticality", "titles", "embedding")
_INHERITS = {"hyde": "rewrite"}
WIRED_ROLES = ("rewrite", "hyde", "synthesis", "labeling", "titles", "questions", "criticality", "embedding")   # the jobs that read their connection so far; naming another is an error, not a setting that silently does nothing
TYPES = ("ollama", "openai")
DEFAULT_TIMEOUT_SECONDS = 600
STRUCTURED_MIN_OUTPUT_TOKENS = 1000
EMBEDDING_BATCH = 100        # most hosted services cap how many texts one embedding request may carry
RATE_LIMIT_RETRIES = 3
RATE_LIMIT_MAX_WAIT_SECONDS = 60     # a longer Retry-After means a spent daily quota: report it instead of hanging
_announced: set[tuple[str, str]] = set()


@dataclass(frozen=True)
class Connection:
    name: str
    kind: str                 # "ollama" or "openai"
    base_url: str             # for "openai": up to and including the version segment, e.g. https://host/v1
    api_key_env: str = ""     # name of the environment variable holding the key; "" sends no Authorization header
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    min_output_tokens: int | None = None
    embedding_batch: int = EMBEDDING_BATCH

    def api_key(self) -> str:
        if not self.api_key_env:
            return ""
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            raise RuntimeError(f"Model connection '{self.name}' needs the environment variable {self.api_key_env}, which is not set.")
        return key


def connection_for(cfg, role: str, ollama_url: str | None = None) -> Connection:
    """The connection a role uses. `ollama_url` (a command-line override) applies only to roles still on the default connection."""
    if role not in ROLES:
        raise ValueError(f"Unknown model role '{role}'")
    chosen = getattr(cfg, "role_connections", None) or {}
    if not isinstance(chosen, dict):
        raise ValueError("role_connections must be a table of role -> connection name")
    unknown = sorted(set(chosen) - set(ROLES))
    if unknown:
        raise ValueError(f"role_connections names unknown role(s): {', '.join(unknown)}. Roles: {', '.join(ROLES)}")
    waiting = sorted(r for r, n in chosen.items() if n and r not in WIRED_ROLES)
    if waiting:
        raise ValueError(f"role_connections cannot move {', '.join(waiting)} yet; only {', '.join(WIRED_ROLES)} can use another connection so far.")
    table = getattr(cfg, "connections", None) or {}
    if isinstance(table, dict) and "ollama" in table:
        raise ValueError("'ollama' is the name of the default connection (ollama_url); give your connection another name.")
    name = chosen.get(role) or (chosen.get(_INHERITS[role]) if role in _INHERITS else None)
    if not name:
        return Connection("ollama", "ollama", (ollama_url or cfg.ollama_url).rstrip("/"))
    table = getattr(cfg, "connections", None) or {}
    spec = table.get(name) if isinstance(table, dict) else None
    if not isinstance(spec, dict):
        raise ValueError(f"Role '{role}' is set to model connection '{name}', which is not defined under connections.")
    kind = str(spec.get("type") or "").lower()
    if kind not in TYPES:
        raise ValueError(f"Model connection '{name}' has type '{spec.get('type')}'; use one of: {', '.join(TYPES)}.")
    base = str(spec.get("base_url") or "").rstrip("/")
    if urlsplit(base).scheme not in ("http", "https") or not urlsplit(base).netloc:
        raise ValueError(f"Model connection '{name}' needs a base_url that starts with http:// or https://.")
    if "@" in urlsplit(base).netloc:
        raise ValueError(f"Model connection '{name}' must not carry a user or password in base_url; name the key's environment variable in api_key_env.")
    floor = spec.get("min_output_tokens")
    return Connection(name, kind, base, str(spec.get("api_key_env") or ""), float(spec.get("timeout") or DEFAULT_TIMEOUT_SECONDS),
                      int(floor) if floor is not None else None, max(1, int(spec.get("embedding_batch") or EMBEDDING_BATCH)))


def client_for(cfg, role: str, ollama_url: str | None = None):
    """A client for the role: an ollama.Client for Ollama connections (unchanged behaviour), an OpenAIClient otherwise."""
    conn = connection_for(cfg, role, ollama_url)
    if conn.name != "ollama" and (role, conn.name) not in _announced:
        _announced.add((role, conn.name))
        log.warning("The %s step sends its text to model connection '%s' (%s).", role, conn.name, urlsplit(conn.base_url).netloc)
    if conn.kind == "ollama":
        import ollama
        if conn.name == "ollama":
            return ollama.Client(host=conn.base_url)          # the default connection, exactly as before the gateway
        extra: dict = {"timeout": conn.timeout}
        if key := conn.api_key():                             # an Ollama server behind a bearer-token proxy
            extra.update(headers={"Authorization": f"Bearer {key}"}, follow_redirects=False)
        return ollama.Client(host=conn.base_url, **extra)
    return OpenAIClient(conn)


def _retry_after(resp) -> float | None:
    try:
        return max(0.0, float(resp.headers.get("Retry-After")))
    except (TypeError, ValueError, AttributeError):
        return None


def _raise_for_status(resp, connection: str) -> None:
    """Like raise_for_status, but saying what the server said: its message, the request id to quote to its support desk, and an unlock address for a locked key."""
    import requests

    if resp.status_code < 400:
        return
    parts = [f"Model connection '{connection}' answered {resp.status_code}"]
    try:
        error = resp.json()["error"]
        for key, label in (("message", ""), ("unlock_url", "unlock at ")):
            value = error.get(key) if isinstance(error, dict) else (error if key == "message" else None)
            if value:
                parts.append(label + str(value)[:300])
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    request_id = getattr(resp, "headers", {}).get("x-request-id")
    if request_id:
        parts.append(f"request id {request_id}")
    raise requests.HTTPError(": ".join(parts), response=resp)


def server_tag(conn: Connection) -> str:
    """"" for the default server, else what identifies the server, so saved answers from one server are never reused for another."""
    return "" if conn.name == "ollama" else f"{conn.name} {conn.base_url}"


def ollama_target(conn: Connection, ollama_url: str) -> tuple[str, dict | None]:
    """(address, headers) for code that calls an Ollama server's HTTP API itself."""
    key = conn.api_key()
    return (ollama_url if conn.name == "ollama" else conn.base_url), ({"Authorization": f"Bearer {key}"} if key else None)


KEYWORD_ONLY_WARNING = ("The search index was built by a different embedding model or server than the one now configured, so this search used keywords only. "
                        "Run `reqbot reindex` to rebuild the index.")


def other_source(qdrant, collection: str, model: str, tag: str) -> tuple[str, str] | None:
    """(model, server tag) of stored vectors that did not come from `model` on server `tag`, or None when they match. Numbers from different sources do not compare.
    Only judged when this run or the stored points use a non-default server: the default path behaves as before (a model change there is only warned about)."""
    try:
        points = qdrant.scroll(collection_name=collection, limit=64, with_payload=["embedding_model", "embedding_server"], with_vectors=False)[0]
    except Exception as e:  # noqa: BLE001 -- the search or upsert that follows reports a missing or unreachable index itself
        log.debug("Could not read the source of '%s': %s", collection, e)
        return None
    for point in points:
        payload = point.payload or {}
        stored_tag = payload.get("embedding_server", "")
        stored_model = payload.get("embedding_model") or "nomic-embed-text"   # points indexed before the field existed
        if (tag or stored_tag) and (stored_tag, stored_model) != (tag, model):
            return stored_model, stored_tag
    return None


def refuse_mixed_index(qdrant, collection: str, model: str, tag: str) -> None:
    """Stop before adding vectors to a collection built by another model server or model: search would degrade without saying so."""
    found = other_source(qdrant, collection, model, tag)
    if found:
        raise RuntimeError(
            f"The index '{collection}' was built with {found[0]} on {found[1] or 'the default Ollama server'}, but this run would add vectors from {model} on "
            f"{tag or 'the default Ollama server'}. Vectors from different models do not compare: run `reqbot reindex` to rebuild the whole index with one.")


def embedding_tag(cfg, ollama_url: str | None = None) -> str:
    return server_tag(connection_for(cfg, "embedding", ollama_url))


class OpenAIClient:
    """The few calls ReqBot makes, over the OpenAI-style HTTP API. Errors are requests exceptions, so call sites' retry handling applies."""

    def __init__(self, connection: Connection):
        self.connection = connection

    def _request(self, path: str, body: dict | None = None):
        import requests

        key = self.connection.api_key()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        url = self.connection.base_url + path
        for attempt in range(RATE_LIMIT_RETRIES + 1):
            # no redirects: a key must never follow a server to another address
            if body is None:
                resp = requests.get(url, headers=headers, timeout=self.connection.timeout, allow_redirects=False)
            else:
                resp = requests.post(url, json=body, headers=headers, timeout=self.connection.timeout, allow_redirects=False)
            wait = _retry_after(resp) if resp.status_code == 429 else None
            if wait is None or wait > RATE_LIMIT_MAX_WAIT_SECONDS or attempt == RATE_LIMIT_RETRIES:
                break
            log.warning("Model connection '%s' is rate limiting; waiting %.0fs.", self.connection.name, wait)
            time.sleep(wait)
        if 300 <= resp.status_code < 400:
            raise requests.HTTPError(f"Model connection '{self.connection.name}' answered with a redirect; set base_url to the final address.", response=resp)
        return resp

    def _chat(self, body: dict) -> dict:
        """POST /chat/completions, adjusting the two settings some newer models refuse."""
        resp = self._request("/chat/completions", body)
        for _ in range(2):
            if resp.status_code != 400:
                break
            text = resp.text.lower()
            if "max_tokens" in body and "max_completion_tokens" in text:
                body["max_completion_tokens"] = body.pop("max_tokens")
            elif "temperature" in body and "temperature" in text:
                body.pop("temperature")
            else:
                break
            resp = self._request("/chat/completions", body)
        _raise_for_status(resp, self.connection.name)
        return resp.json()

    def generate(self, model: str, prompt: str, format=None, options: dict | None = None):
        """One answer to one prompt. `format` is "json" or a JSON schema; `options` takes Ollama's temperature, num_predict and seed (num_ctx is the server's setting here)."""
        options = options or {}
        body: dict = {"model": model, "messages": [{"role": "user", "content": prompt}]}
        for ours, theirs in (("temperature", "temperature"), ("num_predict", "max_tokens"), ("seed", "seed")):
            if ours in options:
                body[theirs] = options[ours]
        if format == "json":
            body["response_format"] = {"type": "json_object"}
        elif isinstance(format, dict):
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": format}}
        floor = self.connection.min_output_tokens
        if floor is None and format:
            floor = STRUCTURED_MIN_OUTPUT_TOKENS
        if floor and "max_tokens" in body:
            body["max_tokens"] = max(body["max_tokens"], floor)
        data = self._chat(body)
        choice = (data.get("choices") or [{}])[0]
        if choice.get("finish_reason") == "length":
            log.warning("Model '%s' stopped at its length limit; the answer is cut off.", model)
        return SimpleNamespace(response=(choice.get("message") or {}).get("content") or "")

    def embed(self, model: str, input):
        """Vectors in the order of the inputs."""
        texts = [input] if isinstance(input, str) else list(input)
        vectors: list = []
        for start in range(0, len(texts), self.connection.embedding_batch):
            part = texts[start:start + self.connection.embedding_batch]
            resp = self._request("/embeddings", {"model": model, "input": part})
            _raise_for_status(resp, self.connection.name)
            rows = sorted(resp.json().get("data") or [], key=lambda r: r.get("index", 0))
            got = [r.get("embedding") for r in rows]
            if len(got) != len(part) or not all(got):
                raise ValueError(f"Model connection '{self.connection.name}' returned {len(got)} vectors for {len(part)} texts.")
            vectors.extend(got)
        return SimpleNamespace(embeddings=vectors)

    def first_token_alternatives(self, model: str, prompt: str, top: int = 20, options: dict | None = None) -> list[dict]:
        """[{"token", "logprob"}] for the first answer token; [] when the server does not give probabilities."""
        options = options or {}
        body = {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 1, "logprobs": True, "top_logprobs": top,
                "temperature": options.get("temperature", 0)}
        if "seed" in options:
            body["seed"] = options["seed"]
        data = self._chat(body)
        try:
            return list(data["choices"][0]["logprobs"]["content"][0]["top_logprobs"])
        except (KeyError, IndexError, TypeError):
            return []

    def list_models(self) -> list[str]:
        resp = self._request("/models")
        _raise_for_status(resp, self.connection.name)
        return [str(m.get("id")) for m in resp.json().get("data") or [] if isinstance(m, dict)]
