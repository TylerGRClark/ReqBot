"""Service keys for the public checklist interface (core/service_keys.py) and `reqbot service-key`."""
import argparse
import json
import os
import stat

import pytest

from core import service_keys as sk


@pytest.fixture(autouse=True)
def keys_file(tmp_path, monkeypatch):
    monkeypatch.setattr(sk, "KEYS_PATH", tmp_path / "service_keys.json")
    monkeypatch.delenv(sk.ENV_KEYS, raising=False)
    return tmp_path / "service_keys.json"


def test_a_new_key_is_shown_once_and_only_its_hash_is_saved(keys_file):
    key = sk.add("checklists-gateway")
    assert key.startswith("rbsvc_") and len(key) > 40
    saved = keys_file.read_text(encoding="utf-8")
    assert key not in saved and "checklists-gateway" in saved
    assert stat.S_IMODE(os.stat(keys_file).st_mode) == 0o600


def test_verify_names_the_key_and_refuses_everything_else(keys_file):
    a, b = sk.add("alpha"), sk.add("beta")
    assert sk.verify(a) == "alpha" and sk.verify(f"  {b}\n") == "beta"
    for bad in (None, "", "rbsvc_nope", a[:-1], a + "x", a.upper()):
        assert sk.verify(bad) is None


def test_a_revoked_key_stops_working_at_once_and_other_keys_are_untouched():
    a, b = sk.add("alpha"), sk.add("beta")
    assert sk.revoke("ALPHA") is True
    assert sk.verify(a) is None and sk.verify(b) == "beta"
    assert sk.revoke("alpha") is False


def test_names_are_checked_and_cannot_repeat():
    for bad in ("", "-x", "a b", "a/b", "x" * 41):
        with pytest.raises(ValueError):
            sk.add(bad)
    sk.add("alpha")
    with pytest.raises(ValueError, match="already exists"):
        sk.add("Alpha")


@pytest.mark.parametrize("bad", ["https://x.example.mil", "x.example.mil:8443", "x.example.mil/path", "*.example.mil", "a b", "-x.example.mil", "x..example.mil", "x" * 300])
def test_a_callback_host_must_be_a_plain_host_name(bad):
    with pytest.raises(ValueError, match="plain host name"):
        sk.add("alpha", [bad])
    assert sk.listing() == []


def test_callback_hosts_are_normalised_kept_and_looked_up_by_name():
    sk.add("alpha", ["Results.Example.MIL", "results.example.mil", "b.example.mil"])
    assert sk.callback_hosts("alpha") == ["b.example.mil", "results.example.mil"]
    assert sk.callback_hosts("ALPHA") == ["b.example.mil", "results.example.mil"]
    assert sk.callback_hosts("nobody") == []
    sk.add("beta")
    assert sk.callback_hosts("beta") == []                 # none listed: no callbacks for this key
    with pytest.raises(ValueError):
        sk.add("gamma", [f"h{i}.example.mil" for i in range(11)])


def test_the_listing_never_contains_a_key_or_a_hash(keys_file):
    key = sk.add("alpha", ["x.example.mil"])
    rows = sk.listing()
    assert rows[0]["name"] == "alpha" and rows[0]["callback_hosts"] == ["x.example.mil"]
    blob = json.dumps(rows)
    assert key not in blob and json.loads(keys_file.read_text())["keys"][0]["hash"] not in blob


def test_keys_from_the_environment_work_but_a_short_one_is_refused_and_they_cannot_be_revoked_here(monkeypatch):
    good = "g" * 30
    monkeypatch.setenv(sk.ENV_KEYS, f"envone={good}, short=abc, ={good}")
    assert sk.verify(good) == "envone" and sk.verify("abc") is None
    assert sk.rejected_from_environment() == ["short", "?"]
    assert [r["source"] for r in sk.listing()] == ["environment"]
    with pytest.raises(ValueError, match="environment"):
        sk.revoke("envone")
    assert sk.callback_hosts("envone") == []


def test_a_damaged_keys_file_means_no_keys_not_a_crash(keys_file):
    keys_file.write_text("{not json")
    assert sk.verify("rbsvc_x") is None and sk.listing() == []
    keys_file.write_text(json.dumps({"keys": [{"name": 5}, "x", {"name": "ok", "hash": "h", "callback_hosts": ["bad host", "ok.example.mil"]}]}))
    assert [r["name"] for r in sk.listing()] == ["ok"] and sk.callback_hosts("ok") == ["ok.example.mil"]


@pytest.mark.parametrize("junk", [42, True, "results.example.mil", {"a": 1}, 3.5])
def test_a_malformed_host_list_in_one_entry_never_breaks_the_other_keys(keys_file, junk):
    good = sk.add("good")
    data = json.loads(keys_file.read_text())
    data["keys"].append({"name": "odd", "hash": sk._hash("rbsvc_odd"), "callback_hosts": junk})
    keys_file.write_text(json.dumps(data))
    assert sk.verify(good) == "good" and sk.verify("rbsvc_odd") == "odd"
    assert sk.callback_hosts("odd") == [] and {r["name"] for r in sk.listing()} == {"good", "odd"}
    assert sk.revoke("odd") is True and sk.verify(good) == "good"


def test_the_command_adds_lists_and_revokes_and_prints_the_key_once(capsys):
    from cli.reqbot import cmd_service_key

    def run(**kw):
        return cmd_service_key(argparse.Namespace(callback_host=[], name=None, **kw))

    assert run(service_key_command="list") == 0 and "No service keys" in capsys.readouterr().out
    assert cmd_service_key(argparse.Namespace(service_key_command="add", name="gw", callback_host=["x.example.mil"])) == 0
    out = capsys.readouterr().out
    key = next(w for w in out.split() if w.startswith("rbsvc_"))
    assert sk.verify(key) == "gw" and "x.example.mil" in out
    assert run(service_key_command="list") == 0
    listed = capsys.readouterr().out
    assert "gw" in listed and key not in listed
    assert cmd_service_key(argparse.Namespace(service_key_command="revoke", name="gw", callback_host=[])) == 0
    assert sk.verify(key) is None
    assert cmd_service_key(argparse.Namespace(service_key_command="revoke", name="gw", callback_host=[])) == 1
    assert cmd_service_key(argparse.Namespace(service_key_command="add", name="bad name", callback_host=[])) == 1
