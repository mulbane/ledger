"""Signing in: first-run setup, login and logout, throttling, CSRF, `none` mode, and API tokens."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from conftest import ORIGIN, OWNER, PASSWORD, signed_in
from ledger import tokens, users
from ledger.db import session
from ledger.web import auth


@pytest.fixture(autouse=True)
def fresh_throttle():
    auth.throttle.failures.clear()
    users._setup_code = None
    yield
    auth.throttle.failures.clear()


def test_the_first_run_needs_the_setup_code_from_the_log(anonymous, caplog):
    r = anonymous.get("/", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/setup"
    with session() as db, caplog.at_level("WARNING", logger="ledger"):
        users.announce(db)
        code = users.setup_code(db)
    assert code and code in caplog.text, "the code is printed to the server's log"
    form = {"username": "alex", "password": "long-enough-pw", "password2": "long-enough-pw"}
    bad = anonymous.post("/setup", data={**form, "code": "not-the-code"})
    assert bad.status_code == 401 and "setup code" in bad.text
    short = anonymous.post("/setup", data={**form, "code": code, "password": "x", "password2": "x"})
    assert short.status_code == 400 and "at least 8" in short.text
    ok = anonymous.post("/setup", data={**form, "code": code}, follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/settings#connect", (
        "next: connect a tool"
    )
    assert anonymous.get("/").status_code == 200, "signed in straight away"
    with session() as db:
        assert users.setup_code(db) is None, "spent once a user exists"
    again = anonymous.post("/setup", data={**form, "code": code}, follow_redirects=False)
    assert again.headers["location"] == "/login"
    assert anonymous.get("/setup", follow_redirects=False).headers["location"] == "/login"


def test_login_logout_and_a_wrong_password(anonymous):
    with session() as db:
        users.create(db, OWNER, PASSWORD)
    r = anonymous.get("/projects?client=x", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("/login?next=")
    assert "Sign in" in anonymous.get("/login").text
    wrong = anonymous.post("/login", data={"username": OWNER, "password": "nope"})
    assert wrong.status_code == 401 and "Wrong username or password" in wrong.text
    nobody = anonymous.post("/login", data={"username": "ghost", "password": PASSWORD})
    assert nobody.status_code == 401 and "Wrong username or password" in nobody.text
    ok = anonymous.post(
        "/login",
        data={"username": OWNER, "password": PASSWORD, "next": "/projects"},
        follow_redirects=False,
    )
    assert ok.status_code == 303 and ok.headers["location"] == "/projects"
    cookie = ok.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert anonymous.get("/projects").status_code == 200
    away = anonymous.post(
        "/login",
        data={"username": OWNER, "password": PASSWORD, "next": "//elsewhere.example/"},
        follow_redirects=False,
    )
    assert away.headers["location"] == "/", "never sent to another site after sign-in"
    out = anonymous.post("/logout", follow_redirects=False)
    assert out.status_code == 303
    assert anonymous.get("/projects", follow_redirects=False).status_code == 302


def test_a_password_change_signs_out_old_sessions(board):
    assert board.get("/projects").status_code == 200
    with session() as db:
        users.set_password(db, OWNER, "a-brand-new-password")
    assert board.get("/projects", follow_redirects=False).status_code == 302


def test_the_session_cookie_is_secure_on_an_https_board(s, monkeypatch, anonymous):
    monkeypatch.setattr(s, "board_url", "https://ledger.example.com")
    with session() as db:
        users.create(db, OWNER, PASSWORD)
    r = anonymous.post(
        "/login",
        data={"username": OWNER, "password": PASSWORD},
        headers={"origin": "https://ledger.example.com"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and "secure" in r.headers["set-cookie"].lower()


def test_failed_logins_are_throttled_per_address(s, monkeypatch, anonymous):
    monkeypatch.setattr(s, "login_attempts", 3)
    with session() as db:
        users.create(db, OWNER, PASSWORD)
    for _ in range(3):
        assert (
            anonymous.post("/login", data={"username": OWNER, "password": "x"}).status_code == 401
        )
    r = anonymous.post("/login", data={"username": OWNER, "password": PASSWORD})
    assert r.status_code == 429 and "Try again in" in r.text, "even the right password waits"
    auth.throttle.failures.clear()
    ok = anonymous.post(
        "/login", data={"username": OWNER, "password": PASSWORD}, follow_redirects=False
    )
    assert ok.status_code == 303


def test_posts_from_other_sites_are_refused(board, stranger):
    form = {"client": "Globex", "priority": "1"}
    from ledger import service

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
    assert stranger.post("/projects/billing-api/settings", data=form).status_code == 403
    evil = {"origin": "https://elsewhere.example"}
    assert board.post("/projects/billing-api/settings", data=form, headers=evil).status_code == 403
    assert board.post("/login", data={}, headers=evil).status_code == 403
    r = board.post("/projects/billing-api/settings", data=form, follow_redirects=False)
    assert r.status_code == 303


def test_none_mode_needs_a_localhost_bind(s, monkeypatch, anonymous):
    monkeypatch.setattr(s, "auth_mode", "none")
    for host in ("127.0.0.1", "::1", "localhost", "[::1]"):
        auth.check_bind(host)
    for host in ("0.0.0.0", "192.0.2.10", "::"):
        with pytest.raises(SystemExit, match="only works when Ledger listens on localhost"):
            auth.check_bind(host)
    from ledger.cli import app

    r = CliRunner().invoke(app, ["serve", "--host", "0.0.0.0"])
    assert r.exit_code != 0 and "localhost" in str(r.exception)
    assert anonymous.get("/").status_code == 200, "no sign-in in none mode"
    monkeypatch.setattr(s, "auth_mode", "local")
    auth.check_bind("0.0.0.0")  # local and oidc may listen anywhere


def test_api_tokens_work_in_every_mode(s, monkeypatch):
    from ledger.asgi import create_app

    with session() as db:
        _, token = tokens.new(db, "hook")
    for i, mode in enumerate(("local", "oidc", "none")):
        monkeypatch.setattr(s, "auth_mode", mode)
        body = {"dir": "x", "branch": "", "session_id": f"s{i}", "event": "prompt"}
        with TestClient(create_app()) as c:
            assert c.post("/api/activity", json=body).status_code == 401, mode
            ok = c.post("/api/activity", json=body, headers={"authorization": f"Bearer {token}"})
            assert ok.status_code == 200, mode


def test_user_commands(anonymous):
    from ledger.cli import app

    r = CliRunner().invoke(app, ["user", "create", "sam"], input="sam-password-1\nsam-password-1\n")
    assert r.exit_code == 0, r.output
    again = CliRunner().invoke(
        app, ["user", "create", "sam"], input="x" * 9 + "\n" + "x" * 9 + "\n"
    )
    assert again.exit_code == 1 and "already exists" in again.output
    r = CliRunner().invoke(app, ["user", "passwd", "sam"], input="new-password-2\nnew-password-2\n")
    assert r.exit_code == 0
    ok = anonymous.post(
        "/login", data={"username": "sam", "password": "new-password-2"}, follow_redirects=False
    )
    assert ok.status_code == 303
    assert "sam" in CliRunner().invoke(app, ["user", "list"]).output


def test_seed_demo_makes_a_demo_user(anonymous):
    from ledger.cli import app

    assert CliRunner().invoke(app, ["seed-demo"]).exit_code == 0
    ok = anonymous.post("/login", data={"username": "demo", "password": "demo"}, headers=ORIGIN)
    assert ok.status_code == 200 and "ACME-42" in ok.text


def test_the_signed_in_board_works(board):
    assert signed_in(board).get("/settings").status_code == 200
