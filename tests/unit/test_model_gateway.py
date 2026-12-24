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


# -- the search jobs that can use another connection -------------------------------------------------

LOCAL_V1 = {"gate": {"type": "openai", "base_url": "http://models/v1"}}


def test_a_job_that_is_not_wired_yet_cannot_be_moved():
    with patch.object(gw, "WIRED_ROLES", ("rewrite",)), pytest.raises(ValueError, match="synthesis yet"):
        gw.connection_for(_cfg(LOCAL_V1, {"synthesis": "gate"}), "rewrite")


def test_synthesis_goes_to_its_connection_without_asking_ollama_for_its_models(monkeypatch):
    from core import synthesis

    monkeypatch.setattr(config, "load", lambda: _cfg(LOCAL_V1, {"synthesis": "gate"}))
    with patch("requests.post", return_value=_answer("an answer [1]")) as post, patch("requests.get") as get, patch("ollama.Client") as ollama_client:
        assert synthesis.synthesize_local("q?", "[1] evidence", "big-model", "http://ollama:11434") == "an answer [1]"
    get.assert_not_called()
    ollama_client.assert_not_called()
    assert post.call_args.args[0] == "http://models/v1/chat/completions"
    sent = post.call_args.kwargs["json"]
    assert sent["model"] == "big-model" and "[1] evidence" in sent["messages"][0]["content"] and sent["max_tokens"] == 2048


def test_a_failing_connection_is_an_error_not_a_quiet_return_to_the_local_model(monkeypatch):
    from core import ask

    monkeypatch.setattr(config, "load", lambda: _cfg(LOCAL_V1, {"synthesis": "gate"}))
    client = MagicMock()
    with patch("requests.post", return_value=_reply(500)), pytest.raises(requests.HTTPError):
        ask.synthesize_answer("q?", "e", "m", client, ollama_url="http://ollama:11434")
    client.generate.assert_not_called()


def _search(monkeypatch, cfg, **options):
    import numpy as np

    from core import ask

    monkeypatch.setattr(config, "load", lambda: cfg)
    qdrant, ollama_client, sparse = MagicMock(), MagicMock(), MagicMock()
    qdrant.query_points.return_value.points = []
    ollama_client.embed.return_value.embeddings = [[0.1]]
    ollama_client.generate.return_value.response = '{"expanded_query": "local words"}'
    emb = MagicMock(indices=np.array([0]), values=np.array([1.0]))
    sparse.embed.side_effect = lambda *_: iter([emb])
    with patch("core.ask.QdrantClient", return_value=qdrant), patch("core.ask.ollama.Client", return_value=ollama_client), patch("core.ask.SparseTextEmbedding", return_value=sparse):
        ask.retrieve("access control", top_k=3, **options)
    return ollama_client


def test_search_rewrite_and_hyde_go_to_their_connection_and_embedding_stays_local(monkeypatch):
    with patch("requests.post", return_value=_answer('{"expanded_query": "remote words"}')) as post:
        ollama_client = _search(monkeypatch, _cfg(LOCAL_V1, {"rewrite": "gate"}), hyde=True)
    assert post.call_count == 2                                  # the rewrite, and the HyDE passage that follows the rewrite role
    ollama_client.generate.assert_not_called()
    assert any("remote words" in str(c.kwargs.get("input")) for c in ollama_client.embed.call_args_list)


def test_search_on_the_default_uses_only_the_ollama_client(monkeypatch):
    with patch("requests.post") as post:
        ollama_client = _search(monkeypatch, _cfg(), hyde=True)
    post.assert_not_called()
    assert ollama_client.generate.call_count == 2


@pytest.mark.parametrize("roles", [{}, {"synthesis": "ollama"}])
def test_a_connection_cannot_take_the_default_connections_name(roles):
    with pytest.raises(ValueError, match="default connection"):
        gw.connection_for(_cfg({"ollama": {"type": "openai", "base_url": "http://x/v1"}}, roles), "synthesis")


# -- ingest: labeling and titles --------------------------------------------------------------------

def _chunks(tmp_path):
    import json

    path = tmp_path / "doc_chunks.jsonl"
    path.write_text(json.dumps({"chunk_id": 1, "text": "The unit will report.", "raw_text": "The unit will report.", "section_ref_path": ["1"], "section_title_path": ["One"],
                                "page_start": 1, "page_end": 1, "document_id": "d" * 16, "source_pdf": "doc.pdf"}) + "\n", encoding="utf-8")
    return path


def _label(tmp_path, monkeypatch, cfg, **kw):
    from pipeline import clause_labeling as cl

    monkeypatch.setattr(config, "load", lambda: cfg)
    return cl.run(str(_chunks(tmp_path)), str(tmp_path), model="m", ollama_url="http://ollama:11434", **kw)


def test_labeling_on_a_connection_gets_room_and_never_calls_ollama(tmp_path, monkeypatch):
    listing = _reply(body={"data": [{"id": "m"}]})
    with patch("requests.get", return_value=listing) as get, patch("requests.post", return_value=_answer('[{"id": 1, "label": "DUTY"}]')) as post:
        _label(tmp_path, monkeypatch, _cfg(LOCAL_V1, {"labeling": "gate"}))
    assert get.call_args.args[0] == "http://models/v1/models"
    assert [c.args[0] for c in post.call_args_list] == ["http://models/v1/chat/completions"]
    assert post.call_args.kwargs["json"]["max_tokens"] == 1000 and post.call_args.kwargs["json"]["temperature"] == 0


def test_saved_labels_are_not_reused_across_model_servers(tmp_path, monkeypatch):
    from pipeline import clause_labeling as cl

    tags = _reply(body={"models": [{"name": "m"}]})
    local = _reply(body={"message": {"content": '[{"id": 1, "label": "DUTY"}]'}})
    with patch("requests.get", return_value=tags), patch("requests.post", return_value=local):
        _label(tmp_path, monkeypatch, _cfg())
    with patch("requests.get", return_value=_reply(body={"data": []})), patch("requests.post", return_value=_answer('[{"id": 1, "label": "PERMISSION"}]')) as post:
        _label(tmp_path, monkeypatch, _cfg(LOCAL_V1, {"labeling": "gate"}))
    assert post.call_count == 1                      # asked again, not taken from the local run's ledger
    with patch("requests.get", return_value=_reply(body={"data": []})), patch("requests.post") as post:
        _label(tmp_path, monkeypatch, _cfg(LOCAL_V1, {"labeling": "gate"}))
    post.assert_not_called()                         # the same server resumes from its own answers
    assert cl


def test_a_refused_key_stops_labeling_before_the_first_batch(tmp_path, monkeypatch):
    with patch("requests.get", return_value=_reply(401, body={"error": {"message": "bad key"}})), patch("requests.post") as post, pytest.raises(RuntimeError, match="bad key"):
        _label(tmp_path, monkeypatch, _cfg(LOCAL_V1, {"labeling": "gate"}))
    post.assert_not_called()


def test_a_job_needs_nothing_from_ollama_for_work_that_moved():
    from services import job_service

    assert job_service._moved(_cfg(LOCAL_V1, {"labeling": "gate"}), "labeling") is True
    assert job_service._moved(_cfg(), "labeling") is False


def test_labeling_on_another_ollama_server_uses_the_same_request_with_its_key(tmp_path, monkeypatch):
    monkeypatch.setenv("G_KEY", "k")
    cfg = _cfg({"gpu": {"type": "ollama", "base_url": "http://gpu:11434", "api_key_env": "G_KEY", "timeout": 30}}, {"labeling": "gpu"})
    tags = _reply(body={"models": [{"name": "m"}]})
    chat = _reply(body={"message": {"content": '[{"id": 1, "label": "DUTY"}]'}})
    with patch("requests.get", return_value=tags) as get, patch("requests.post", return_value=chat) as post:
        _label(tmp_path, monkeypatch, cfg)
    assert get.call_args.args[0] == "http://gpu:11434/api/tags" and get.call_args.kwargs["headers"] == {"Authorization": "Bearer k"}
    assert post.call_args.args[0] == "http://gpu:11434/api/chat" and post.call_args.kwargs["timeout"] == 30.0
    assert post.call_args.kwargs["headers"] == {"Authorization": "Bearer k"} and post.call_args.kwargs["json"]["options"]["num_ctx"] == 8192


def test_label_batch_without_a_ledger_name_keys_by_the_model_as_before():
    from pipeline import clause_labeling as cl

    batch = {"batch_id": 1, "chunk_ids": [1], "clause_keys": ["1:0"], "clauses": []}
    rec = cl.label_batch(batch, "p", model="m", call=lambda _prompt: "[]")
    assert rec["input_hash"] == cl.input_hash("m", "p")


# -- audit questions and criticality ----------------------------------------------------------------

ITEM = {"checklist_item_id": "CHK-1", "source_quote": "The unit commander will review the access list monthly.", "source_ref": "1.1", "passage": "1.1. The unit commander will review the access list monthly."}


def test_questions_on_a_connection_send_the_schema_and_are_not_reused_by_another_server(tmp_path, monkeypatch):
    from services import audit_questions as aq

    path = tmp_path / "q.jsonl"
    monkeypatch.setattr(config, "load", lambda: _cfg(LOCAL_V1, {"questions": "gate"}))
    with patch("requests.post", return_value=_answer('{"question": "Is the list reviewed monthly?"}')) as post:
        counts = aq.draft_questions([ITEM], path, model="m", ollama_url="http://ollama:11434")
    assert counts["questions"] == 1 and post.call_args.args[0] == "http://models/v1/chat/completions"
    assert post.call_args.kwargs["json"]["response_format"]["type"] == "json_schema" and post.call_args.kwargs["json"]["max_tokens"] >= 1000
    assert aq.load(path)["CHK-1"]["model_server"] == "gate http://models/v1"
    with patch("requests.post") as post:
        assert aq.draft_questions([ITEM], path, model="m", ollama_url="http://ollama:11434")["reused"] == 1
    post.assert_not_called()
    monkeypatch.setattr(config, "load", lambda: _cfg())
    local = _reply(body={"response": '{"question": "Is it?"}'})
    with patch("requests.post", return_value=local) as post:
        assert aq.draft_questions([ITEM], path, model="m", ollama_url="http://ollama:11434")["reused"] == 0
    assert "model_server" not in aq.load(path)["CHK-1"]


def test_criticality_uses_first_token_probabilities_from_a_connection(tmp_path, monkeypatch):
    from services import criticality

    monkeypatch.setattr(config, "load", lambda: _cfg(LOCAL_V1, {"criticality": "gate"}))
    top = {"choices": [{"logprobs": {"content": [{"top_logprobs": [{"token": "4", "logprob": -0.1}, {"token": "x", "logprob": -3}]}]}}]}
    with patch("requests.post", return_value=_reply(body=top)):
        counts = criticality.score_rows([ITEM], tmp_path / "c.jsonl", model="m", ollama_url="http://ollama:11434")
    assert counts["scored"] == 1 and criticality.load(tmp_path / "c.jsonl")["CHK-1"]["score"] == 4.0


@pytest.mark.parametrize("refusal", [_answer("4"), _reply(400, body={"error": {"message": "logprobs is not supported"}})])
def test_a_server_without_probabilities_is_asked_for_a_number(tmp_path, monkeypatch, refusal):
    from services import criticality

    monkeypatch.setattr(config, "load", lambda: _cfg(LOCAL_V1, {"criticality": "gate"}))
    with patch("requests.post", side_effect=lambda url, json, **kw: refusal if json.get("logprobs") else _answer("50")):
        counts = criticality.score_rows([ITEM], tmp_path / "c.jsonl", model="m", ollama_url="http://ollama:11434")
    record = criticality.load(tmp_path / "c.jsonl")["CHK-1"]
    assert counts["scored"] == 1 and (record["score"], record["method"]) == (3.0, "hundred")


@pytest.mark.parametrize("spec,expected", [({}, 120), ({"gpu": {"type": "ollama", "base_url": "http://gpu:11434", "timeout": 900}}, 900.0)])
def test_questions_and_criticality_keep_the_connections_time_limit(monkeypatch, spec, expected):
    from services import audit_questions as aq
    from services import criticality

    roles = {"questions": "gpu", "criticality": "gpu"} if spec else {}
    monkeypatch.setattr(config, "load", lambda: _cfg(spec, roles))
    ask, score, _ = aq._calls_for("m", "http://ollama:11434")
    rank, _tag, number = criticality._call_for("m", "http://ollama:11434")
    assert number is None   # an Ollama server is never asked for a 0 to 100 number
    with patch("requests.post", return_value=_reply(body={"response": "{}", "logprobs": [{"top_logprobs": []}]})) as post:
        ask("p")
        score("p")
        rank("p")
    assert [c.kwargs["timeout"] for c in post.call_args_list] == [expected] * 3


def test_switching_to_another_server_replaces_the_old_servers_scores(tmp_path, monkeypatch):
    from services import criticality

    path = tmp_path / "c.jsonl"
    monkeypatch.setattr(config, "load", lambda: _cfg())
    local = _reply(body={"logprobs": [{"top_logprobs": [{"token": "3", "logprob": -0.1}]}]})
    with patch("requests.post", return_value=local):
        assert criticality.score_rows([ITEM], path, model="m", ollama_url="http://ollama:11434")["scored"] == 1
    monkeypatch.setattr(config, "load", lambda: _cfg(LOCAL_V1, {"criticality": "gate"}))
    with patch("requests.post", return_value=_answer("I cannot say")):
        assert criticality.score_rows([ITEM], path, model="m", ollama_url="http://ollama:11434")["errors"] == 1
    assert criticality.load(path) == {}


# -- embeddings --------------------------------------------------------------------------------------

def test_large_embedding_requests_are_split_and_stay_in_order():
    conn = gw.Connection("x", "openai", "http://x/v1", embedding_batch=2)
    replies = [_reply(body={"data": [{"index": i, "embedding": [float(n)]} for i, n in enumerate(part)]}) for part in ([0, 1], [2, 3], [4])]
    with patch("requests.post", side_effect=replies) as post:
        assert gw.OpenAIClient(conn).embed("m", list("abcde")).embeddings == [[0.0], [1.0], [2.0], [3.0], [4.0]]
    assert [len(c.kwargs["json"]["input"]) for c in post.call_args_list] == [2, 2, 1]


def _qdrant(*payloads):
    q = MagicMock()
    q.scroll.return_value = ([MagicMock(payload=p) for p in payloads], None)
    return q


@pytest.mark.parametrize("stored,model,tag,refused", [
    ({"embedding_model": "nomic-embed-text"}, "nomic-embed-text", "", False),
    ({}, "other-model", "", False),                                                              # default path: behaves as before (search warns)
    ({"embedding_model": "nomic-embed-text"}, "nomic-embed-text", "gate http://g/v1", True),     # same name, another server
    ({"embedding_model": "g", "embedding_server": "gate http://g/v1"}, "g", "gate http://g/v1", False),
    ({"embedding_model": "g", "embedding_server": "gate http://g/v1"}, "h", "gate http://g/v1", True),
    ({"embedding_model": "g", "embedding_server": "gate http://g/v1"}, "nomic-embed-text", "", True),
])
def test_an_index_is_never_extended_with_vectors_from_another_source(stored, model, tag, refused):
    if refused:
        with pytest.raises(RuntimeError, match="reqbot reindex"):
            gw.refuse_mixed_index(_qdrant(stored), "c", model, tag)
    else:
        gw.refuse_mixed_index(_qdrant(stored), "c", model, tag)


def test_indexing_on_a_connection_records_the_server_and_stops_on_a_bad_key(tmp_path, monkeypatch):
    import json

    from pipeline import embed_and_index as ei

    reqs = tmp_path / "doc_requirements_normalized.jsonl"
    reqs.write_text(json.dumps({"requirement_id": "REQ-1", "source_quote": "Units will report.", "document_id": "d" * 16}) + "\n", encoding="utf-8")
    monkeypatch.setattr(config, "load", lambda: _cfg(LOCAL_V1, {"embedding": "gate"}))
    qdrant = MagicMock()
    qdrant.collection_exists.return_value = False
    sparse = MagicMock()
    sparse.embed.side_effect = lambda texts: iter([MagicMock(indices=MagicMock(tolist=lambda: [0]), values=MagicMock(tolist=lambda: [1.0])) for _ in texts])
    def vectors(url, **kw):
        return _reply(body={"data": [{"index": i, "embedding": [0.1, 0.2]} for i in range(len(kw["json"]["input"]))]})

    with patch("pipeline.embed_and_index.QdrantClient", return_value=qdrant), patch("pipeline.embed_and_index.SparseTextEmbedding", return_value=sparse), \
            patch("requests.post", side_effect=vectors), patch("ollama.Client") as ollama_client:
        ei.run(str(reqs), qdrant_url="http://q", ollama_url="http://ollama:11434", embedding_model="g")
    ollama_client.assert_not_called()
    assert qdrant.upsert.call_args.kwargs["points"][0].payload["embedding_server"] == "gate http://models/v1"
    with patch("pipeline.embed_and_index.QdrantClient", return_value=qdrant), patch("pipeline.embed_and_index.SparseTextEmbedding", return_value=sparse), \
            patch("requests.post", return_value=_reply(401, body={"error": {"message": "bad key"}})), pytest.raises(requests.HTTPError, match="bad key"):
        ei.run(str(reqs), qdrant_url="http://q", ollama_url="http://ollama:11434", embedding_model="g")


def test_search_and_compare_embed_on_the_embedding_connection(monkeypatch):
    reply = _reply(body={"data": [{"index": 0, "embedding": [0.5]}]})
    with patch("requests.post", return_value=reply) as post:
        ollama_client = _search(monkeypatch, _cfg(LOCAL_V1, {"embedding": "gate"}), no_rewrite=True, hyde=False)
    ollama_client.embed.assert_not_called()
    assert post.call_args.args[0] == "http://models/v1/embeddings"


def test_search_uses_keywords_only_while_the_index_is_from_another_source(monkeypatch):
    import numpy as np

    from core import ask

    monkeypatch.setattr(config, "load", lambda: _cfg(LOCAL_V1, {"embedding": "gate"}))
    qdrant = _qdrant({"embedding_model": "nomic-embed-text"})                  # built by the default server, not rebuilt yet
    qdrant.query_points.return_value.points = []
    sparse = MagicMock()
    sparse.embed.side_effect = lambda *_: iter([MagicMock(indices=np.array([0]), values=np.array([1.0]))])
    with patch("core.ask.QdrantClient", return_value=qdrant), patch("core.ask.ollama.Client"), patch("core.ask.SparseTextEmbedding", return_value=sparse), \
            patch("requests.post") as post:
        result = ask.retrieve("access control", no_rewrite=True, hyde=True, embedding_model="nomic-embed-text")
    post.assert_not_called()                                                   # nothing was embedded or generated
    assert [leg.using for leg in qdrant.query_points.call_args.kwargs["prefetch"]] == ["sparse"]
    assert gw.KEYWORD_ONLY_WARNING in result["warnings"]


# -- status and setup --------------------------------------------------------------------------------

ALL_JOBS = {role: "gate" for role in ("embedding", "labeling", "rewrite", "synthesis", "questions", "criticality", "titles")}


def test_probe_says_what_happened_without_the_key_or_the_exception_text(monkeypatch):
    conn = gw.Connection("g", "openai", "http://secret-host/v1", "G_KEY")
    monkeypatch.delenv("G_KEY", raising=False)
    assert gw.probe(conn)[:2] == (False, "The environment variable G_KEY with its key is not set.")
    monkeypatch.setenv("G_KEY", "s3cret")
    for reply, ok in ((_reply(body={"data": [{"id": "a"}]}), True), (_reply(401), False), (_reply(404), True), (_reply(500), False), (_reply(429), True)):
        with patch("requests.get", return_value=reply):
            answered, sentence, _ = gw.probe(conn)
        assert answered is ok and "s3cret" not in sentence and "secret-host" not in sentence
    with patch("requests.get", side_effect=requests.ConnectionError("to http://secret-host with s3cret")):
        assert gw.probe(conn) == (False, "It did not answer.", None)


def test_the_report_names_each_server_and_which_jobs_still_use_ollama():
    cfg = _cfg(LOCAL_V1, {"embedding": "gate", "rewrite": "gate"})
    cfg.synthesis_backend = "local"
    with patch("requests.get", return_value=_reply(body={"data": [{"id": "a"}]})):
        report = gw.server_report(cfg)
    [server] = report["connections"]
    assert server["host"] == "models" and server["jobs"] == ["rewrite", "embedding"] and server["reachable"]
    assert "labeling" in report["ollama_jobs"] and "rewrite" not in report["ollama_jobs"] and "hyde" not in report["ollama_jobs"]
    assert gw.server_report(_cfg(LOCAL_V1, {"rewrite": "s3cret-value"}))["error"] == gw.SETTINGS_ERROR   # the bad value is logged, never shown


def test_status_with_nothing_moved_is_unchanged_apart_from_the_new_fields(tmp_path):
    from services import status_service

    with patch("requests.get", side_effect=requests.ConnectionError()):
        result = status_service.check("http://o", "http://q", tmp_path, {}, cfg=_cfg())
    assert result["ollama_needed"] is True and result["connections"] == [] and result["settings_error"] == ""


def test_setup_is_ready_without_ollama_when_every_model_job_moved(tmp_path):
    from services import setup_service

    cfg = _cfg(LOCAL_V1, ALL_JOBS)
    cfg.synthesis_backend, cfg.questions_model = "local", None
    values = {"ollama_url": "http://nowhere:9", "qdrant_url": "http://q", "embedding_model": "e", "default_model": "m", "synthesis_model": "m", "synthesis_backend": "local"}

    def get(url, **_kw):
        if url.startswith("http://models"):
            return _reply(body={"data": [{"id": "e:latest"}, {"id": "m"}]})
        assert url.startswith("http://q"), "Ollama must not be asked"
        return _reply(body={"result": {"collections": []}})

    with patch("requests.get", side_effect=get):
        result = setup_service.run_check(values, tmp_path, "qwen2.5:14b", cfg=cfg)
    assert result["ready"] is True and result["ollama"]["needed"] is False
    assert {m["role"]: m["server"] for m in result["models"]}["embedding"] == "gate"
    assert next(m for m in result["models"] if m["role"] == "questions")["installed"] is False   # optional, not listed there


def test_the_outside_connector_hears_only_yes_or_no_about_model_servers():
    from mcp_server import network

    full = {"ollama": {"reachable": False}, "qdrant": {"reachable": True, "collections": []}, "processed_documents": [], "ollama_needed": False,
            "connections": [{"name": "secret-name", "host": "secret-host", "reachable": True, "message": "OK", "jobs": ["embedding"]}]}
    with patch.object(network._stdio, "get_status", return_value=full):
        public = network.public_status()
    assert public["model_servers"] == {"reachable": True, "local_needed": False} and "secret" not in str(public)


@pytest.mark.parametrize("body", [{"error": {"message": 'Unknown name "logprobs"'}}, [{"error": {"message": 'Unknown name "logprobs"'}}]])
def test_the_servers_reason_is_kept_whether_or_not_the_error_is_wrapped_in_a_list(body):
    with pytest.raises(requests.HTTPError, match="logprobs"):
        gw._raise_for_status(_reply(400, body), "gate")


def test_an_empty_error_list_still_reports_the_status():
    reply = _reply(500)
    reply.json.return_value = []
    with pytest.raises(requests.HTTPError, match="answered 500"):
        gw._raise_for_status(reply, "gate")


def test_a_model_listed_under_models_slash_is_found_by_its_plain_name():
    assert {"gemini-x", "models/gemini-x", "qwen"} <= gw.with_bare_names(["models/gemini-x", "qwen"])
