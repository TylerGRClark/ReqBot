"""The connect bundle's tool allow-list (deploy/connect/gate.js), run under Node with a stand-in for nginx's request object."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node is not installed")
GATE = Path(__file__).resolve().parent.parent.parent / "deploy" / "connect" / "gate.js"

HARNESS = r"""
const fs = require('fs'), vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8').replace('export default {gate};', 'module.exports = {gate};');
const run = async (req, upstream, env) => {
  const mod = {exports: {}};
  vm.runInNewContext(src, {module: mod, process: {env: env || {}}, JSON, Array, String, Object});
  const out = {status: null, body: null, vars: {tool: '-'}, calls: 0, headers: {}};
  const r = {method: req.method || 'POST', requestText: req.body, variables: out.vars, headersOut: out.headers,
    return: (s, b) => { out.status = s; out.body = b; },
    subrequest: async (uri, opts) => { out.calls++; out.sent = opts.body; return {status: 200, headersOut: {'Content-Type': 'application/json'}, responseBuffer: Buffer.from(upstream)}; }};
  await mod.exports.gate(r);
  return out;
};
(async () => {
  const cases = JSON.parse(fs.readFileSync(0, 'utf8'));
  const results = [];
  for (const c of cases) results.push(await run(c.req, c.upstream || '{"jsonrpc":"2.0","id":1,"result":{}}', c.env));
  console.log(JSON.stringify(results));
})();
"""


def _run(*cases):
    out = subprocess.run([NODE, "-e", HARNESS, str(GATE)], input=json.dumps(list(cases)), capture_output=True, text=True, check=True, timeout=60)
    return json.loads(out.stdout)


def _call(name):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": {}}})


def _rpc(method, **kw):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, **kw})


def test_an_allowed_tool_is_passed_to_reqbot_and_logged_by_name():
    [r] = _run({"req": {"body": _call("search_requirements")}})
    assert r["status"] == 200 and r["calls"] == 1 and r["vars"]["tool"] == "search_requirements"


def test_a_tool_that_is_not_on_the_list_is_refused_and_never_reaches_reqbot():
    for name in ("generate_checklist", "delete_everything", None):
        [r] = _run({"req": {"body": _call(name) if name else _rpc("tools/call", params={})}})
        assert r["status"] == 403 and r["calls"] == 0, name


def test_unknown_methods_get_the_standard_method_not_found_reply_not_an_http_error():
    for method in ("server/discover", "resources/list", "prompts/list", "logging/setLevel"):
        [r] = _run({"req": {"body": _rpc(method)}})
        body = json.loads(r["body"])
        assert r["status"] == 200 and body["error"]["code"] == -32601 and r["calls"] == 0, method


def test_one_bad_call_in_a_batch_refuses_the_whole_batch():
    batch = json.dumps([json.loads(_rpc("tools/list")), json.loads(_call("generate_checklist"))])
    [r] = _run({"req": {"body": batch}})
    assert r["status"] == 403 and r["calls"] == 0


def test_reqbot_is_sent_what_was_checked_not_the_callers_own_text():
    twice = '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"delete_everything","name":"get_status"}}'
    [r] = _run({"req": {"body": twice}})
    assert r["status"] == 200 and "delete_everything" not in r["sent"] and json.loads(r["sent"])["params"] == {"name": "get_status"}


def test_only_post_and_only_json_are_accepted():
    [get, junk] = _run({"req": {"method": "GET", "body": ""}}, {"req": {"body": "hello"}})
    assert get["status"] == 405 and junk["status"] == 400 and get["calls"] == junk["calls"] == 0


def test_the_tool_list_shown_to_a_client_hides_the_tools_that_are_switched_off():
    listing = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": n} for n in ("search_requirements", "generate_checklist", "get_status")]}})
    [r] = _run({"req": {"body": _rpc("tools/list")}, "upstream": listing})
    assert [t["name"] for t in json.loads(r["body"])["result"]["tools"]] == ["search_requirements", "get_status"]


def test_the_deployer_can_change_the_tool_list_with_one_setting():
    env = {"REQBOT_CONNECT_TOOLS": "get_status, generate_checklist"}
    [yes, no] = _run({"req": {"body": _call("generate_checklist")}, "env": env}, {"req": {"body": _call("search_requirements")}, "env": env})
    assert yes["status"] == 200 and no["status"] == 403


def test_a_reply_over_the_size_cap_becomes_a_readable_tool_error_not_a_cut_off_answer():
    [r] = _run({"req": {"body": _call("search_requirements")}, "upstream": "x" * (12 * 1024 * 1024 + 1)})
    body = json.loads(r["body"])
    assert r["status"] == 200 and body["result"]["isError"] is True and "(too large)" in r["vars"]["tool"]
    assert "REPLY_TOO_LARGE" in body["result"]["content"][0]["text"] and "section" in body["result"]["content"][0]["text"]


def test_a_large_but_normal_checklist_reply_gets_through():
    [r] = _run({"req": {"body": _call("search_requirements")}, "upstream": "x" * (7 * 1024 * 1024)})
    assert r["status"] == 200 and len(r["body"]["data"]) == 7 * 1024 * 1024   # the stand-in hands back the raw bytes it was given


def test_an_empty_batch_with_an_oversized_reply_is_still_answered_not_crashed():
    [r] = _run({"req": {"body": "[]"}, "upstream": "x" * (12 * 1024 * 1024 + 1)})
    assert r["status"] == 502 and "REPLY_TOO_LARGE" in json.loads(r["body"])["error"]["message"]


def test_the_readable_too_large_error_always_carries_an_id():
    call = json.dumps({"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "search_requirements", "arguments": {}}})   # no id
    [r] = _run({"req": {"body": call}, "upstream": "x" * (12 * 1024 * 1024 + 1)})
    assert "id" in json.loads(r["body"]) and json.loads(r["body"])["id"] is None


def test_a_tool_list_that_cannot_be_read_is_not_passed_on():
    [r] = _run({"req": {"body": _rpc("tools/list")}, "upstream": 'event: message\ndata: {"result":{"tools":[{"name":"generate_checklist"}]}}'})
    assert r["status"] == 502 and "generate_checklist" not in r["body"]
