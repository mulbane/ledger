"""Single sign-on set up from the board, against a fake provider that signs real ID tokens."""

from __future__ import annotations

import time
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from ledger import sso
from ledger.web import auth

ISSUER = "https://id.example.com"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class Provider:
    """Discovery, a token endpoint and a signing key; `claims` are what the next token says."""

    def __init__(self):
        self.claims: dict = {"preferred_username": "alice", "groups": ["ledger-users"]}
        self.nonce = ""
        self.up = True

    def handler(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("unreachable", request=request)
        if request.url.path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/authorize",
                    "token_endpoint": f"{ISSUER}/token",
                    "jwks_uri": f"{ISSUER}/jwks",
                },
            )
        if request.url.path == "/token":
            token = jwt.encode(
                {
                    "iss": ISSUER,
                    "aud": "ledger",
                    "sub": "u-1",
                    "nonce": self.nonce,
                    "iat": int(time.time()),
                    "exp": int(time.time()) + 300,
                    **self.claims,
                },
                KEY,
                algorithm="RS256",
            )
            return httpx.Response(200, json={"id_token": token})
        return httpx.Response(404)


class _Key:
    key = KEY.public_key()


class _Jwks:
    def get_signing_key_from_jwt(self, token):
        return _Key()


@pytest.fixture
def provider(monkeypatch):
    p = Provider()
    monkeypatch.setattr(
        auth, "_http", lambda: httpx.Client(transport=httpx.MockTransport(p.handler))
    )
    monkeypatch.setattr(auth, "_jwks", lambda uri: _Jwks())
    auth.discovery.cache_clear()
    sso.forget()
    yield p
    auth.discovery.cache_clear()
    sso.forget()


@pytest.fixture
def visitor():
    """Someone not signed in, on their own app instance (MCP's startup runs once per app)."""
    from fastapi.testclient import TestClient

    from ledger.asgi import create_app

    with TestClient(create_app(), headers={"origin": "http://testserver"}) as c:
        yield c


def _text(r) -> str:
    import html

    return html.unescape(r.text)


def _sign_in_at_provider(client, provider, start: str):
    """Follow a sign-in from `start` through the fake provider; returns the callback response."""
    r = client.get(start, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith(f"{ISSUER}/authorize"), r.text
    q = parse_qs(urlparse(r.headers["location"]).query)
    provider.nonce = q["nonce"][0]
    assert q["code_challenge_method"] == ["S256"]
    return client.get(f"/auth/callback?code=c-1&state={q['state'][0]}", follow_redirects=False), q[
        "scope"
    ][0]


SETTINGS = {
    "oidc_issuer": ISSUER,
    "oidc_client_id": "ledger",
    "oidc_client_secret": "s3cret-value",
    "oidc_scopes": "openid profile email groups",
    "oidc_group": "ledger-users",
    "oidc_groups_claim": "groups",
}


def test_sso_is_set_up_tested_and_switched_on_from_the_board(board, visitor, provider):
    page = board.get("/settings").text
    assert 'id="sso"' in page and "http://localhost:8000/auth/callback" in page

    r = board.post("/settings/sso", data=SETTINGS, follow_redirects=False)
    assert r.status_code == 303
    # Not before a test sign-in has worked with exactly these settings.
    board.post(
        "/settings/sso/switch", data={"action": "on", "passwords": "1"}, follow_redirects=False
    )
    assert auth.mode() == "local"

    r, scope = _sign_in_at_provider(board, provider, "/auth/login?test=1")
    assert scope == "openid profile email groups"
    assert r.status_code == 302 and "test+sign-in+worked" in r.headers["location"]
    assert auth.mode() == "local", "a test changes nothing"

    board.post(
        "/settings/sso/switch", data={"action": "on", "passwords": "1"}, follow_redirects=False
    )
    assert auth.mode() == "oidc" and auth.passwords_allowed()
    login = visitor.get("/login").text
    assert "Sign in with single sign-on" in login and 'name="password"' in login
    assert board.get("/").status_code == 200, "the password session still works"

    # Someone signs in through the provider.
    r, _ = _sign_in_at_provider(visitor, provider, "/auth/login")
    assert r.status_code == 302
    assert visitor.get("/settings").status_code == 200

    # The secret is never shown, and the page says where values came from.
    page = board.get("/settings").text
    assert "s3cret-value" not in page and ">board<" in page

    # Changing the provider's details switches SSO off until a new test works.
    board.post("/settings/sso", data={**SETTINGS, "oidc_client_id": "ledger-2"})
    assert auth.mode() == "local"


def test_group_membership_is_exact_and_refusals_say_why(board, visitor, provider):
    board.post("/settings/sso", data=SETTINGS)
    _sign_in_at_provider(board, provider, "/auth/login?test=1")
    board.post(
        "/settings/sso/switch", data={"action": "on"}, follow_redirects=False
    )  # passwords off
    assert auth.mode() == "oidc" and not auth.passwords_allowed()
    assert (
        visitor.get("/login", follow_redirects=False).headers["location"].startswith("/auth/login")
    )
    assert visitor.post("/login", data={"username": "x", "password": "y"}).status_code == 404

    provider.claims = {"preferred_username": "bob", "groups": ["ledger-users-old"]}
    r, _ = _sign_in_at_provider(visitor, provider, "/auth/login")
    assert r.status_code == 403 and "isn't in the group" in _text(r) and "ledger-users" in _text(r)

    provider.claims = {"preferred_username": "carol", "groups": "ledger-users-admins"}
    r, _ = _sign_in_at_provider(visitor, provider, "/auth/login")
    assert r.status_code == 403, "a string claim is split, never matched as a substring"

    provider.claims = {"preferred_username": "dan"}
    r, _ = _sign_in_at_provider(visitor, provider, "/auth/login")
    assert r.status_code == 403 and "no 'groups' claim" in _text(r) and "scope" in _text(r)

    provider.claims = {"preferred_username": "erin", "groups": "staff, ledger-users"}
    r, _ = _sign_in_at_provider(visitor, provider, "/auth/login")
    assert r.status_code == 302


def test_an_unreachable_provider_gets_a_readable_page(board, provider):
    board.post("/settings/sso", data=SETTINGS)
    provider.up = False
    r = board.get("/auth/login?test=1", follow_redirects=False)
    assert r.status_code == 502
    assert "Couldn't reach the sign-in provider at https://id.example.com" in _text(r)
    assert "<style>" in r.text, "a styled page, not a bare error"


def test_operator_settings_win_and_are_read_only(board, provider, monkeypatch):
    from ledger import config

    monkeypatch.setenv("LEDGER_OIDC_CLIENT_ID", "from-env")
    config.reset()
    board.post("/settings/sso", data=SETTINGS)
    cfg = sso.get()
    assert cfg.oidc_client_id == "from-env" and cfg.locked("oidc_client_id")
    assert "Set by LEDGER_OIDC_CLIENT_ID" in board.get("/settings").text
    monkeypatch.delenv("LEDGER_OIDC_CLIENT_ID")
    config.reset()


def test_the_test_sign_in_needs_someone_signed_in(anonymous, provider):
    r = anonymous.get("/auth/login?test=1", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("/login")


def test_in_group():
    assert sso.in_group({"g": ["a", "b"]}, "g", "a")
    assert not sso.in_group({"g": "devops"}, "g", "dev")
    assert sso.in_group({"g": "x, dev"}, "g", "dev")
    assert not sso.in_group({}, "g", "a")
