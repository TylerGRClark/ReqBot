"""One place decides which model server each job uses; the default is unchanged, and a mistake never silently sends text somewhere else."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from core import config
from core import model_gateway as gw


def _cfg(connections=None, roles=None):
    return SimpleNamespace(ollama_url="http://ollama:11434/", connections=connections or {}, role_connections=roles or {})


GATE = {"gate": {"type": "openai", "base_url": "https://models.example/v1/", "api_key_env": "GATE_KEY"}}


def _reply(status=200, body=None, text="", headers=None):
    r = MagicMock(status_code=status, text=text, headers=headers or {})
    r.json.return_value = body or {}
    return r


def _answer(content="hi", finish="stop"):
    return _reply(body={"choices": [{"message": {"content": content}, "finish_reason": finish}]})


def test_every_role_defaults_to_the_ollama_server_with_the_ollama_client():
    for role in gw.ROLES:
        assert gw.connection_for(_cfg(), role) == gw.Connection("ollama", "ollama", "http://ollama:11434")
    with patch("ollama.Client") as client:
        gw.client_for(_cfg(), "rewrite")
    client.assert_called_once_with(host="http://ollama:11434")


def test_a_command_line_ollama_address_applies_only_to_roles_on_the_default():
    cfg = _cfg(GATE, {"synthesis": "gate"})
    assert gw.connection_for(cfg, "rewrite", "http://other:1").base_url == "http://other:1"
    assert gw.connection_for(cfg, "synthesis", "http://other:1").base_url == "https://models.example/v1"


def test_hyde_follows_rewrite_unless_given_its_own():
    cfg = _cfg({**GATE, "b": {"type": "openai", "base_url": "http://b/v1"}}, {"rewrite": "gate"})
    assert gw.connection_for(cfg, "hyde").name == "gate"
    cfg.role_connections["hyde"] = "b"
    assert gw.connection_for(cfg, "hyde").name == "b"


@pytest.mark.parametrize("connections,roles,words", [
    ({}, {"synthesis": "typo"}, "not defined"),
    (GATE, {"synthesiz": "gate"}, "unknown role"),
    ({"x": {"type": "openia", "base_url": "http://a/v1"}}, {"synthesis": "x"}, "type"),
    ({"x": {"type": "openai", "base_url": "models.example/v1"}}, {"synthesis": "x"}, "base_url"),
    ({"x": {"type": "openai", "base_url": "https://me:pw@models.example/v1"}}, {"synthesis": "x"}, "password"),
])
def test_a_wrong_setting_is_an_error_never_a_silent_fallback(connections, roles, words):
    with pytest.raises(ValueError, match=words):
        gw.connection_for(_cfg(connections, roles), "synthesis")


def test_the_key_is_read_from_the_named_variable_and_a_missing_one_stops_before_any_request(monkeypatch):
    client = gw.client_for(_cfg(GATE, {"synthesis": "gate"}), "synthesis")
    monkeypatch.delenv("GATE_KEY", raising=False)
    with patch("requests.post") as post, pytest.raises(RuntimeError, match="GATE_KEY"):
        client.generate("m", "p")
    post.assert_not_called()
    monkeypatch.setenv("GATE_KEY", "s3cret")
    with patch("requests.post", return_value=_answer()) as post:
        assert client.generate("m", "p").response == "hi"
    assert post.call_args.kwargs["headers"] == {"Authorization": "Bearer s3cret"}
    assert post.call_args.kwargs["allow_redirects"] is False


def _local():
    return gw.OpenAIClient(gw.Connection("local", "openai", "http://llama/v1"))


def test_generate_translates_the_ollama_style_request():
    with patch("requests.post", return_value=_answer('{"a":1}')) as post:
        _local().generate("m", "prompt", format="json", options={"temperature": 0.1, "num_predict": 9, "num_ctx": 8192, "seed": 1})
    assert post.call_args.args[0] == "http://llama/v1/chat/completions"
    assert post.call_args.kwargs["json"] == {"model": "m", "messages": [{"role": "user", "content": "prompt"}], "temperature": 0.1, "max_tokens": 1000,
                                             "seed": 1, "response_format": {"type": "json_object"}}
    assert post.call_args.kwargs["headers"] == {}


def test_generate_sends_a_schema_as_a_json_schema_response_format():
    schema = {"type": "object"}
    with patch("requests.post", return_value=_answer()) as post:
        _local().generate("m", "p", format=schema)
    assert post.call_args.kwargs["json"]["response_format"] == {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}


def test_settings_a_newer_model_refuses_are_adjusted_and_retried():
    refusals = [_reply(400, text="Unsupported parameter: max_tokens. Use max_completion_tokens instead."), _reply(400, text="temperature is not supported"), _answer("ok")]
    seen = []
    with patch("requests.post", side_effect=lambda url, **kw: (seen.append(dict(kw["json"])), refusals.pop(0))[1]):
        assert _local().generate("m", "p", options={"temperature": 0.2, "num_predict": 5}).response == "ok"
    assert seen[-1]["max_completion_tokens"] == 5 and "max_tokens" not in seen[-1] and "temperature" not in seen[-1]


@pytest.mark.parametrize("status", [401, 429, 500])
def test_an_error_status_is_a_requests_error_the_callers_already_handle(status):
    with patch("requests.post", return_value=_reply(status)), pytest.raises(OSError):
        _local().generate("m", "p")


def test_a_redirect_is_refused():
    with patch("requests.post", return_value=_reply(302)), pytest.raises(requests.HTTPError, match="redirect"):
        _local().generate("m", "p")


def test_embeddings_come_back_in_input_order_and_a_short_answer_is_an_error():
    body = {"data": [{"index": 1, "embedding": [2.0]}, {"index": 0, "embedding": [1.0]}]}
    with patch("requests.post", return_value=_reply(body=body)):
        assert _local().embed("m", ["a", "b"]).embeddings == [[1.0], [2.0]]
    with patch("requests.post", return_value=_reply(body={"data": body["data"][:1]})), pytest.raises(ValueError, match="1 vectors for 2"):
        _local().embed("m", ["a", "b"])


def test_first_token_probabilities_are_returned_and_absent_ones_are_an_empty_list():
    top = [{"token": "4", "logprob": -0.1}]
    with patch("requests.post", return_value=_reply(body={"choices": [{"logprobs": {"content": [{"top_logprobs": top}]}}]})):
        assert _local().first_token_alternatives("m", "p") == top
    with patch("requests.post", return_value=_answer()):
        assert _local().first_token_alternatives("m", "p") == []


def test_the_settings_load_from_the_file_and_the_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "none.json")
    assert config.load().role_connections == {} and config.load().connections == {}
    monkeypatch.setenv("REQBOT_CONNECTIONS", '{"gate": {"type": "openai", "base_url": "http://g/v1"}}')
    monkeypatch.setenv("REQBOT_ROLE_CONNECTIONS", "synthesis=gate, rewrite=gate")
    cfg = config.load()
    assert cfg.role_connections == {"synthesis": "gate", "rewrite": "gate"} and gw.connection_for(cfg, "hyde").base_url == "http://g/v1"


@pytest.mark.parametrize("var,value", [("REQBOT_CONNECTIONS", "{not json"), ("REQBOT_CONNECTIONS", "[]"), ("REQBOT_ROLE_CONNECTIONS", "synthesis")])
def test_a_malformed_environment_setting_stops_loading(tmp_path, monkeypatch, var, value):
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "none.json")
    monkeypatch.setenv(var, value)
    with pytest.raises(ValueError, match=var):
        config.load()


def test_a_structured_answer_gets_room_and_plain_text_keeps_its_limit():
    with patch("requests.post", return_value=_answer()) as post:
        _local().generate("m", "p", format="json", options={"num_predict": 20})
        _local().generate("m", "p", options={"num_predict": 20})
        gw.OpenAIClient(gw.Connection("x", "openai", "http://x/v1", min_output_tokens=500)).generate("m", "p", options={"num_predict": 20})
    assert [c.kwargs["json"]["max_tokens"] for c in post.call_args_list] == [1000, 20, 500]


def test_a_short_rate_limit_is_waited_out():
    with patch("requests.post", side_effect=[_reply(429, headers={"Retry-After": "2"}), _answer("ok")]) as post, patch("time.sleep") as sleep:
        assert _local().generate("m", "p").response == "ok"
    sleep.assert_called_once_with(2.0)
    assert post.call_count == 2


def test_a_long_rate_limit_is_reported_at_once_with_what_the_server_said():
    reply = _reply(429, body={"error": {"message": "daily allowance used up"}}, headers={"Retry-After": "3600", "x-request-id": "abc-1"})
    with patch("requests.post", return_value=reply) as post, patch("time.sleep") as sleep, pytest.raises(requests.HTTPError, match="daily allowance used up.*abc-1"):
        _local().generate("m", "p")
    sleep.assert_not_called()
    assert post.call_count == 1


def test_a_locked_key_error_says_where_to_unlock_it():
    body = {"error": {"message": "API key locked", "unlock_url": "https://models.example/unlock/1"}}
    with patch("requests.post", return_value=_reply(401, body=body)), pytest.raises(requests.HTTPError, match="unlock at https://models.example/unlock/1"):
        _local().generate("m", "p")


def test_a_named_ollama_connection_gets_its_timeout_and_key(monkeypatch):
    spec = {"type": "ollama", "base_url": "http://gpu:11434", "timeout": 30}
    with patch("ollama.Client") as client:
        gw.client_for(_cfg({"g": spec}, {"rewrite": "g"}), "rewrite")
    client.assert_called_once_with(host="http://gpu:11434", timeout=30.0)
    monkeypatch.setenv("G_KEY", "k")
    with patch("ollama.Client") as client:
        gw.client_for(_cfg({"g": {**spec, "api_key_env": "G_KEY"}}, {"rewrite": "g"}), "rewrite")
    client.assert_called_once_with(host="http://gpu:11434", timeout=30.0, headers={"Authorization": "Bearer k"}, follow_redirects=False)
    monkeypatch.delenv("G_KEY")
    with patch("ollama.Client") as client, pytest.raises(RuntimeError, match="G_KEY"):
        gw.client_for(_cfg({"g": {**spec, "api_key_env": "G_KEY"}}, {"rewrite": "g"}), "rewrite")
    client.assert_not_called()


def test_the_real_ollama_client_accepts_those_settings():
    import ollama

    client = ollama.Client(host="http://gpu:11434", timeout=30.0, headers={"Authorization": "Bearer k"}, follow_redirects=False)
    assert client._client.headers["authorization"] == "Bearer k" and client._client.follow_redirects is False
