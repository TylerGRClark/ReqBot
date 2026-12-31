"""Sign-in check for the connect bundle (docs/CONNECTING_AI_TOOLS.md). nginx asks it about every request.

It checks a signed token from YOUR sign-in service (Cloudflare Access, Okta, Entra ID, Keycloak, anything that issues RS256 JWTs with a
published key list): the signature against the service's published keys, the issuer, the audience, the expiry, and that the token names a person.
An email address the service marks as unverified is refused.
It replies 204 (with X-Auth-User, for the log) or 401. It stores nothing and logs only the reason for a refusal, never the token.

Settings (environment):
  CONNECT_JWKS_URL       where the service publishes its signing keys                      (required)
  CONNECT_ISSUER         the exact issuer the tokens carry                                 (required)
  CONNECT_AUDIENCE       the audience the tokens carry                                     (required)
  CONNECT_TOKEN_HEADER   "Authorization" (Bearer token, the default) or e.g. "Cf-Access-Jwt-Assertion"
  CONNECT_IDENTITY_CLAIM the claim naming the person (default "email"; use "sub" if the service does not put an email in the token)
  CONNECT_ALLOWED        optional comma list of people (a@x.org) or domains (@x.org); empty = anyone the sign-in service lets through
"""
import json
import logging
import os
import time

import httpx
import jwt
from fastapi import FastAPI, Request, Response

log = logging.getLogger("connect-verify")
ALGORITHMS = ["RS256"]
JWKS_MAX_AGE = 3600
JWKS_STALE_LIMIT = 86400   # how long the last keys are still trusted when the sign-in service cannot be reached
JWKS_RETRY_SECONDS = 60


def _setting(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None or not value.strip():
        raise RuntimeError(f"{name} is not set (see docs/CONNECTING_AI_TOOLS.md)")
    return value.strip()


class Verifier:
    def __init__(self, jwks_url: str, issuer: str, audience: str, header: str = "Authorization",
                 claim: str = "email", allowed: str = "", fetch=None):
        self.jwks_url, self.issuer, self.audience = jwks_url, issuer, audience
        self.header, self.claim = header.lower(), claim
        self.allowed = [a.strip().lower() for a in allowed.split(",") if a.strip()]
        self._keys: dict = {}
        self._at = 0.0
        self._tried = 0.0
        self._fetch = fetch or self._fetch_over_http

    @staticmethod
    def _fetch_over_http(url: str) -> dict:
        with httpx.Client(timeout=5) as client:
            return client.get(url).raise_for_status().json()

    def _key(self, kid: str):
        now = time.time()
        # refreshed when the key is unknown, and also when the set is old: a key the sign-in service has retired must stop being accepted
        if (kid not in self._keys or now - self._at > JWKS_MAX_AGE) and now - self._tried > JWKS_RETRY_SECONDS:
            self._tried = now
            try:
                data = self._fetch(self.jwks_url)
                self._keys = {k["kid"]: jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(k))
                              for k in data.get("keys", []) if k.get("kty") == "RSA" and k.get("kid")}
                self._at = now
            except (httpx.HTTPError, ValueError, KeyError):
                log.warning("could not fetch the sign-in service's signing keys")
        if now - self._at > JWKS_STALE_LIMIT:
            return None
        return self._keys.get(kid)

    def _permitted(self, who: str) -> bool:
        who = who.strip().lower()
        if not who:
            return False
        if not self.allowed:
            return True
        return any(who.endswith(a) if a.startswith("@") else who == a for a in self.allowed)

    def check(self, headers) -> tuple[str | None, str]:
        """(person, "") for a valid token, or (None, the reason). The reason is for the log only."""
        raw = headers.get(self.header, "")
        token = raw[7:].strip() if self.header == "authorization" and raw[:7].lower() == "bearer " else raw.strip()
        if not token:
            return None, "no token"
        try:
            head = jwt.get_unverified_header(token)  # NOSONAR - the header only picks the key; jwt.decode below verifies signature, audience, issuer and expiry
            if head.get("alg") not in ALGORITHMS:
                return None, "algorithm"
            key = self._key(str(head.get("kid", "")))
            if key is None:
                return None, "unknown key"
            claims = jwt.decode(token, key, algorithms=ALGORITHMS, audience=self.audience, issuer=self.issuer,
                                leeway=30, options={"require": ["exp", "iss", "aud"]})
        except jwt.PyJWTError as exc:
            return None, type(exc).__name__
        who = claims.get(self.claim)
        if not isinstance(who, str) or not who.strip():
            return None, f"no {self.claim} in the token (not a person)"
        # A service that says the address is unverified may let anyone type in someone@yourcompany.com. Many services send no such claim, so only an explicit "no" is refused.
        if self.claim == "email" and str(claims.get("email_verified")).lower() == "false":
            return None, "email address not verified"
        if not self._permitted(who):
            return None, "person not permitted"
        return who, ""


def make_app(verifier: Verifier) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/verify")
    def verify(request: Request):
        who, why = verifier.check(request.headers)
        if who is None:
            log.info("refused: %s", why)
            return Response(status_code=401)
        return Response(status_code=204, headers={"X-Auth-User": who})

    return app


def app_from_environment() -> FastAPI:
    return make_app(Verifier(
        jwks_url=_setting("CONNECT_JWKS_URL"), issuer=_setting("CONNECT_ISSUER"), audience=_setting("CONNECT_AUDIENCE"),
        header=_setting("CONNECT_TOKEN_HEADER", "Authorization"), claim=_setting("CONNECT_IDENTITY_CLAIM", "email"),
        allowed=os.environ.get("CONNECT_ALLOWED", "")))
