"""The connect bundle's sign-in checker (deploy/connect/verify.py): what it lets through and what it refuses.

A throwaway key pair stands in for the sign-in service (Cloudflare Access, Okta, ...); the key list is served from memory, so no network is touched.
"""
import json
import sys
import time
from pathlib import Path

import pytest

jwt = pytest.importorskip("jwt")
rsa = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.rsa")
from cryptography.hazmat.primitives import serialization  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "deploy" / "connect"))
import verify  # noqa: E402

ISS, AUD = "https://idp.test", "reqbot-connect"


def _key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


KEY, OTHER = _key(), _key()


def _jwks(key=KEY, kid="k1"):
    pub = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    pub.update(kid=kid, use="sig", alg="RS256")
    return {"keys": [pub]}


def _token(key=KEY, kid="k1", alg="RS256", **override):
    claims = {"iss": ISS, "aud": AUD, "exp": int(time.time()) + 600, "email": "pat@example.org"}
    claims.update(override)
    claims = {k: v for k, v in claims.items() if v is not None}
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return jwt.encode(claims, pem, algorithm=alg, headers={"kid": kid})


def _verifier(**kw):
    kw.setdefault("fetch", lambda url: _jwks())
    return verify.Verifier("https://idp.test/keys", ISS, AUD, **kw)


def _check(v, token, header="authorization", prefix="Bearer "):
    return v.check({header: prefix + token})


def test_a_valid_token_names_the_person():
    assert _check(_verifier(), _token()) == ("pat@example.org", "")


@pytest.mark.parametrize("override,why", [
    ({"exp": int(time.time()) - 600}, "ExpiredSignatureError"),
    ({"aud": "someone-else"}, "InvalidAudienceError"),
    ({"iss": "https://evil.test"}, "InvalidIssuerError"),
])
def test_wrong_expiry_audience_or_issuer_is_refused(override, why):
    who, reason = _check(_verifier(), _token(**override))
    assert who is None and reason == why


def test_a_token_signed_by_another_key_is_refused():
    who, reason = _check(_verifier(), _token(key=OTHER))
    assert who is None and reason == "InvalidSignatureError"


def test_an_unknown_key_id_is_refused():
    assert _check(_verifier(), _token(kid="zzz")) == (None, "unknown key")


def test_a_token_with_no_expiry_is_refused():
    who, _ = _check(_verifier(), _token(exp=None))
    assert who is None


def test_an_unsigned_or_symmetric_token_is_refused_before_any_key_lookup():
    unsigned = jwt.encode({"iss": ISS, "aud": AUD, "exp": int(time.time()) + 600, "email": "pat@example.org"}, key=None, algorithm="none")
    assert _check(_verifier(), unsigned) == (None, "algorithm")
    hs = jwt.encode({"iss": ISS, "aud": AUD, "exp": int(time.time()) + 600, "email": "pat@example.org"}, "secret" * 8, algorithm="HS256", headers={"kid": "k1"})
    assert _check(_verifier(), hs) == (None, "algorithm")


def test_no_token_garbage_and_missing_header_are_refused():
    v = _verifier()
    assert v.check({}) == (None, "no token")
    assert v.check({"authorization": "Bearer "}) == (None, "no token")
    assert _check(v, "a.b.c")[0] is None
    assert v.check({"authorization": "Basic abc"})[0] is None


def test_a_token_that_names_no_person_is_refused():
    who, reason = _check(_verifier(), _token(email=None, sub="service-1"))
    assert who is None and "not a person" in reason


def test_the_identity_claim_can_be_changed_for_services_that_put_no_email_in_the_token():
    v = _verifier(claim="sub")
    assert _check(v, _token(email=None, sub="user-42")) == ("user-42", "")


def test_the_allow_list_takes_people_and_domains_and_ignores_case():
    v = _verifier(allowed="@example.org, boss@elsewhere.com")
    assert _check(v, _token(email="PAT@Example.org"))[0] == "PAT@Example.org"
    assert _check(v, _token(email="Boss@elsewhere.com"))[0] is not None
    assert _check(v, _token(email="eve@evil.org")) == (None, "person not permitted")
    assert _check(v, _token(email="pat@notexample.org")) == (None, "person not permitted")


def test_a_custom_header_carries_the_bare_token():
    v = _verifier(header="Cf-Access-Jwt-Assertion")
    assert v.check({"cf-access-jwt-assertion": _token()}) == ("pat@example.org", "")
    assert v.check({"authorization": "Bearer " + _token()}) == (None, "no token")


def test_the_key_list_is_fetched_once_and_a_failed_fetch_refuses_instead_of_crashing():
    calls = []

    def fetch(url):
        calls.append(url)
        return _jwks()

    v = _verifier(fetch=fetch)
    for _ in range(3):
        assert _check(v, _token())[0] is not None
    assert calls == ["https://idp.test/keys"]

    def broken(url):
        raise verify.httpx.ConnectError("down")
    assert _check(_verifier(fetch=broken), _token()) == (None, "unknown key")


def test_the_http_answer_is_204_with_the_person_or_401_with_nothing():
    client = TestClient(verify.make_app(_verifier()))
    ok = client.get("/verify", headers={"Authorization": "Bearer " + _token()})
    assert ok.status_code == 204 and ok.headers["x-auth-user"] == "pat@example.org"
    no = client.get("/verify", headers={"Authorization": "Bearer " + _token(aud="x")})
    assert no.status_code == 401 and no.content == b"" and "x-auth-user" not in no.headers
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404


def test_the_service_refuses_to_start_without_its_settings(monkeypatch):
    for name in ("CONNECT_JWKS_URL", "CONNECT_ISSUER", "CONNECT_AUDIENCE"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match="CONNECT_JWKS_URL"):
        verify.app_from_environment()


def test_a_retired_key_stops_being_accepted_once_the_key_list_is_refreshed():
    served = {"keys": _jwks()}
    v = _verifier(fetch=lambda url: served["keys"])
    assert _check(v, _token())[1] == ""
    served["keys"] = _jwks(OTHER, "k2")
    v._at -= verify.JWKS_MAX_AGE + 1
    v._tried -= verify.JWKS_RETRY_SECONDS + 1
    assert _check(v, _token()) == (None, "unknown key")


def test_old_keys_are_trusted_through_a_short_outage_but_not_forever():
    served = [_jwks()]

    def fetch(url):
        if not served:
            raise ValueError("unreachable")
        return served.pop()

    v = _verifier(fetch=fetch)
    assert _check(v, _token())[1] == ""
    v._at -= verify.JWKS_MAX_AGE + 1
    v._tried -= verify.JWKS_RETRY_SECONDS + 1
    assert _check(v, _token())[1] == ""
    v._at -= verify.JWKS_STALE_LIMIT
    v._tried -= verify.JWKS_RETRY_SECONDS + 1
    assert _check(v, _token()) == (None, "unknown key")


@pytest.mark.parametrize("value", [False, "false"])
def test_an_email_address_marked_unverified_is_refused(value):
    assert _check(_verifier(), _token(email_verified=value)) == (None, "email address not verified")


@pytest.mark.parametrize("override", [{"email_verified": True}, {"email_verified": None}])
def test_a_verified_address_or_no_statement_is_accepted(override):
    assert _check(_verifier(), _token(**override)) == ("pat@example.org", "")


def test_the_email_statement_does_not_matter_when_people_are_named_another_way():
    assert _check(_verifier(claim="sub"), _token(sub="pat-1", email_verified=False)) == ("pat-1", "")
