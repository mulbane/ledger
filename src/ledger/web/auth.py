"""Who may use the board. MCP and the activity endpoints always need an API token instead.

`auth_mode`:

- `local` (default): usernames and passwords in Ledger's own database (argon2), and a signed
  session cookie. On the first run, `/setup` takes a one-time code from the server's log and
  creates the first user. Failed logins are rate-limited per address.
- `oidc`: OpenID Connect with any provider. Authorization code flow with PKCE; Ledger checks the
  ID token's signature, issuer, audience and nonce itself and, when `oidc_group` is set, lets in
  only members of that group (from the `oidc_groups_claim` claim). On but not configured, every
  page refuses: it fails closed.
- `none`: no sign-in. Allowed only when the server listens on localhost (`check_bind`).

Every form post must come from the board's own pages (`actor`: an Origin/Referer check).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlparse

import httpx
import jwt
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from .. import config, sso, users
from ..config import settings
from ..db import session

SESSION = "ledger_session"
LOGIN = "ledger_login"
LOGIN_SECONDS = 600
MODES = ("local", "oidc", "none")
#: Never behind sign-in: machine endpoints (their own tokens), the sign-in pages themselves, the
#: tab icon, and the Connect page's setup scripts (which hold no token).
OPEN = (
    "/healthz",
    "/favicon.",
    "/api/",
    "/auth/",
    "/mcp",
    "/login",
    "/logout",
    "/setup",
    "/connect/",
)
LOOPBACK = {"127.0.0.1", "::1", "localhost"}

log = logging.getLogger("ledger")
_pages = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def mode() -> str:
    """`auth_mode` when the environment or ledger.toml sets it; otherwise `oidc` once SSO is
    switched on from the board (Settings → Sign-in), else `local`."""
    m = settings().auth_mode.strip().lower()
    if not _mode_set():
        return "oidc" if sso.get().enabled else "local"
    if m not in MODES:
        raise ValueError(f"auth_mode must be one of {', '.join(MODES)}, not {m!r}.")
    return m


def passwords_allowed() -> bool:
    """Password sign-in: always in `local`; beside SSO only when SSO was switched on from the
    board and the owner kept passwords on."""
    m = mode()
    if m == "local":
        return True
    return m == "oidc" and not _mode_set() and sso.get().passwords


def _mode_set() -> bool:
    """Whether the operator chose `auth_mode` (environment, ledger.toml, or a non-default value)."""
    return (
        config.source("auth_mode") != "default" or settings().auth_mode.strip().lower() != "local"
    )


def check_bind(host: str) -> None:
    """`none` means anyone who can reach the board can use it: only on a loopback address."""
    if mode() == "none" and host.strip().strip("[]") not in LOOPBACK:
        raise SystemExit(
            f'auth_mode = "none" only works when Ledger listens on localhost, not {host!r}. '
            'Use auth_mode = "local" (the default) or "oidc", or bind to 127.0.0.1.'
        )


# ---- signed cookies ---------------------------------------------------------------------

_secret_cache: dict[str, str] = {}


def _secret() -> str:
    if settings().session_secret:
        return settings().session_secret
    if "db" not in _secret_cache:
        with session() as db:
            _secret_cache["db"] = users.session_secret(db)
    return _secret_cache["db"]


def _sign(data: dict) -> str:
    # No "=" padding: a cookie value with "=" gets quoted on the way back.
    body = (
        base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode())
        .decode()
        .rstrip("=")
    )
    mac = hmac.new(_secret().encode(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{mac}"


def _unsign(value: str | None) -> dict | None:
    if not value or "." not in value:
        return None
    body, mac = value.rsplit(".", 1)
    good = hmac.new(_secret().encode(), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(mac, good):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(body.encode() + b"=" * (-len(body) % 4)))
    except ValueError:
        return None
    return data if data.get("exp", 0) > time.time() else None


def _cookie(resp, name: str, value: str, max_age: int) -> None:
    secure = settings().board_url.startswith("https://")
    resp.set_cookie(name, value, max_age=max_age, httponly=True, secure=secure, samesite="lax")


def _session_seconds() -> int:
    return max(1, settings().session_hours) * 3600


def user(request: Request) -> str | None:
    """Who is signed in, or None. Local sessions end when the user's password changes."""
    s = _unsign(request.cookies.get(SESSION))
    if not s:
        return None
    if "pv" in s:  # a password session: only while passwords are allowed and it's still valid
        if not passwords_allowed():
            return None
        with session() as db:
            u = users.find(db, s.get("u", ""))
            if u is None or s.get("pv") != users.fingerprint(u):
                return None
        return s.get("u")
    return s.get("u") if mode() == "oidc" else None


def _safe_next(path: str | None) -> str:
    # Only a path on this site: never somewhere else after sign-in.
    return path if path and path.startswith("/") and not path.startswith("//") else "/"


def _from_board(request: Request) -> bool:
    origin = request.headers.get("origin") or request.headers.get("referer") or ""
    netloc = urlparse(origin).netloc
    ours = {urlparse(settings().board_url).netloc, request.headers.get("host", "")}
    return bool(netloc) and netloc in ours


def actor(request: Request) -> str:
    """Who may act on the board, on a request that came from the board itself (CSRF)."""
    if not _from_board(request):
        raise HTTPException(403, "That didn't come from the board.")
    if mode() == "none":
        return "board"
    who = user(request)
    if not who:
        raise HTTPException(403, "Sign in first.")
    return who


def _refuse(why: str, status: int, link: tuple[str, str] = ("/login", "Sign in")):
    """A plain, styled page saying what went wrong. `why` is escaped by the template: it can
    carry the provider's `error` parameter from the URL, or a name."""
    page = _pages.get_template("message.html").render(
        title=settings().title, message=why, link=link[0], link_text=link[1]
    )
    return HTMLResponse(page, status_code=status)


async def _form(request: Request) -> dict:
    raw = parse_qs((await request.body()).decode(), keep_blank_values=True)
    return {k: v[0] for k, v in raw.items()}


# ---- local: login, logout, first-run setup ------------------------------------------------


class Throttle:
    """Failed logins per address: after `login_attempts` failures, a wait that doubles each time
    (from 30 seconds, at most 15 minutes). A success clears it. In memory, per process."""

    def __init__(self):
        self.failures: dict[str, tuple[int, float]] = {}

    def wait(self, ip: str) -> int:
        _, until = self.failures.get(ip, (0, 0.0))
        return max(0, int(until - time.time() + 0.999))

    def failed(self, ip: str) -> None:
        n, _ = self.failures.get(ip, (0, 0.0))
        n += 1
        limit = max(1, settings().login_attempts)
        until = time.time() + min(30 * 2 ** (n - limit), 900) if n >= limit else 0.0
        self.failures[ip] = (n, until)

    def ok(self, ip: str) -> None:
        self.failures.pop(ip, None)


throttle = Throttle()


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _auth_page(request: Request, template: str, status: int = 200, **ctx):
    return _pages.TemplateResponse(
        request, template, {"title": settings().title, **ctx}, status_code=status
    )


def _start_session(resp, username: str, fingerprint: str | None = None) -> None:
    data = {"u": username, "exp": time.time() + _session_seconds()}
    if fingerprint:
        data["pv"] = fingerprint
    _cookie(resp, SESSION, _sign(data), _session_seconds())


async def login_page(request: Request):
    m = mode()
    if m == "none":
        return RedirectResponse("/", 302)
    if m == "oidc" and not passwords_allowed():
        return RedirectResponse("/auth/login?" + urlencode({"next": _next(request)}), 302)
    if m == "local":
        with session() as db:
            if not users.count(db):
                return RedirectResponse("/setup", 302)
    return _login(request)


def _login(request: Request, status: int = 200, error: str = "", nxt: str | None = None):
    return _auth_page(
        request,
        "login.html",
        status,
        next=nxt if nxt is not None else _next(request),
        error=error,
        sso=mode() == "oidc",
    )


def _next(request: Request) -> str:
    return _safe_next(request.query_params.get("next"))


async def login_submit(request: Request):
    if not passwords_allowed():
        raise HTTPException(404, "Not found")
    if not _from_board(request):
        raise HTTPException(403, "That didn't come from the board.")
    f = await _form(request)
    ip, nxt = _ip(request), _safe_next(f.get("next"))
    wait = throttle.wait(ip)
    if wait:
        return _login(request, 429, f"Too many failed sign-ins. Try again in {wait} seconds.", nxt)
    with session() as db:
        u = users.verify(db, f.get("username", ""), f.get("password", ""))
        if u is None:
            throttle.failed(ip)
            return _login(request, 401, "Wrong username or password.", nxt)
        u.last_login_at = datetime.now(UTC)
        name, fp = u.username, users.fingerprint(u)
    throttle.ok(ip)
    resp = RedirectResponse(nxt, status_code=303)
    _start_session(resp, name, fp)
    return resp


async def logout(request: Request):
    resp = RedirectResponse("/login" if passwords_allowed() else "/auth/signed-out", 303)
    resp.delete_cookie(SESSION)
    return resp


async def setup_page(request: Request):
    if mode() != "local":
        raise HTTPException(404, "Not found")
    with session() as db:
        if users.count(db):
            return RedirectResponse("/login", 302)
    return _auth_page(request, "setup.html", error="")


async def setup_submit(request: Request):
    """The first user, with the setup code from the server's log. Closed once a user exists."""
    if mode() != "local":
        raise HTTPException(404, "Not found")
    if not _from_board(request):
        raise HTTPException(403, "That didn't come from the board.")
    f = await _form(request)
    ip = _ip(request)
    wait = throttle.wait(ip)
    if wait:
        return _auth_page(
            request, "setup.html", 429, error=f"Too many tries. Try again in {wait} seconds."
        )
    with session() as db:
        if users.count(db):
            return RedirectResponse("/login", 303)
        if not users.check_setup_code(db, f.get("code", "")):
            throttle.failed(ip)
            return _auth_page(
                request, "setup.html", 401, error="That isn't the setup code in the server's log."
            )
        if f.get("password", "") != f.get("password2", ""):
            return _auth_page(request, "setup.html", 400, error="The passwords don't match.")
        try:
            u = users.create(db, f.get("username", ""), f.get("password", ""))
        except users.Refused as e:
            return _auth_page(request, "setup.html", 400, error=str(e))
        u.last_login_at = datetime.now(UTC)
        name, fp = u.username, users.fingerprint(u)
        users.setup_code(db)  # a user exists now: the code is spent
    throttle.ok(ip)
    resp = RedirectResponse("/settings#connect", status_code=303)  # next: connect a coding tool
    _start_session(resp, name, fp)
    return resp


# ---- oidc ----------------------------------------------------------------------------


def configured() -> bool:
    return sso.get().complete()


def _not_configured() -> HTMLResponse:
    missing = ", ".join(sso.get().missing())
    return _refuse(
        f"Single sign-on is switched on but isn't set up: {missing} missing. Set it under "
        "Settings → Sign-in, or in the environment (LEDGER_OIDC_...).",
        503,
    )


def _http() -> httpx.Client:
    return httpx.Client(timeout=15)


@lru_cache(maxsize=4)
def discovery(issuer: str) -> dict:
    with _http() as c:
        r = c.get(issuer.rstrip("/") + "/.well-known/openid-configuration")
        r.raise_for_status()
        return r.json()


class ProviderUnreachable(Exception):
    pass


def _discover(issuer: str) -> dict:
    try:
        return discovery(issuer)
    except (httpx.HTTPError, ValueError) as e:
        log.warning("Couldn't read the sign-in provider's settings from %s: %s", issuer, e)
        raise ProviderUnreachable(
            f"Couldn't reach the sign-in provider at {issuer} ({type(e).__name__}). Check the "
            "issuer URL, and that Ledger can reach it."
        ) from None


@lru_cache(maxsize=4)
def _jwks(uri: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(uri)


def _redirect_uri() -> str:
    return settings().board_url.rstrip("/") + "/auth/callback"


def oidc_login(request: Request):
    """Start a sign-in at the provider. `?test=1` (signed in, from Settings) tries the current
    settings without switching anything: the callback reports what happened."""
    test = request.query_params.get("test") == "1"
    if test and user(request) is None:
        return RedirectResponse("/login", status_code=302)
    if not test and mode() != "oidc":
        return RedirectResponse("/login", status_code=302)
    cfg = sso.get()
    if not cfg.complete():
        return _not_configured()
    try:
        d = _discover(cfg.oidc_issuer)
    except ProviderUnreachable as e:
        return _refuse(
            str(e), 502, ("/settings#sso", "Back to Settings") if test else ("/login", "Try again")
        )
    verifier = secrets.token_urlsafe(48)
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    query = urlencode(
        {
            "response_type": "code",
            "client_id": cfg.oidc_client_id,
            "redirect_uri": _redirect_uri(),
            "scope": sso.scopes(cfg),
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    resp = RedirectResponse(f"{d['authorization_endpoint']}?{query}", status_code=302)
    pending = {
        "state": state,
        "nonce": nonce,
        "verifier": verifier,
        "next": _next(request),
        "test": test,
        "exp": time.time() + LOGIN_SECONDS,
    }
    _cookie(resp, LOGIN, _sign(pending), LOGIN_SECONDS)
    return resp


def oidc_callback(request: Request):
    pending = _unsign(request.cookies.get(LOGIN))
    test = bool(pending and pending.get("test"))
    back = ("/settings#sso", "Back to Settings") if test else ("/login", "Sign in")
    if not test and mode() != "oidc":
        return _refuse("Single sign-on isn't switched on.", 400)
    cfg = sso.get()
    if not cfg.complete():
        return _not_configured()
    if request.query_params.get("error"):
        why = request.query_params.get("error_description") or request.query_params.get("error")
        return _refuse(f"The sign-in provider said: {why}.", 400, back)
    if not pending or request.query_params.get("state") != pending["state"]:
        return _refuse("That sign-in link is stale or wasn't started here. Try again.", 400)
    try:
        d = _discover(cfg.oidc_issuer)
    except ProviderUnreachable as e:
        return _refuse(str(e), 502, back)
    try:
        with _http() as c:
            r = c.post(
                d["token_endpoint"],
                data={
                    "grant_type": "authorization_code",
                    "code": request.query_params.get("code", ""),
                    "redirect_uri": _redirect_uri(),
                    "code_verifier": pending["verifier"],
                },
                auth=(cfg.oidc_client_id, cfg.oidc_client_secret),
            )
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    except httpx.HTTPError as e:
        return _refuse(
            f"Couldn't reach the provider's token endpoint ({type(e).__name__}).", 502, back
        )
    if r.status_code != 200 or "id_token" not in body:
        why = body.get("error_description") or body.get("error") or f"HTTP {r.status_code}"
        return _refuse(
            f"The provider didn't accept the sign-in ({why}). Check the client id and secret.",
            400,
            back,
        )
    token = body["id_token"]
    try:
        key = _jwks(d["jwks_uri"]).get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256", "RS384", "RS512", "ES256", "ES384", "PS256"],
            audience=cfg.oidc_client_id,
            issuer=d["issuer"],
        )
    except jwt.PyJWTError as e:
        return _refuse(f"The sign-in couldn't be verified ({type(e).__name__}).", 400, back)
    if claims.get("nonce") != pending["nonce"]:
        return _refuse("The sign-in couldn't be verified (nonce).", 400, back)
    name = claims.get("preferred_username") or claims.get("email") or claims.get("sub")
    claim, group = cfg.oidc_groups_claim or "groups", cfg.oidc_group
    allowed = not group or sso.in_group(claims, claim, group)
    if test:
        return _test_result(name, claims, claim, group, allowed, cfg)
    if not allowed:
        log.info("Sign-in refused: %s isn't in group %r (claim %r)", name, group, claim)
        return _refuse(_group_refusal(name, claims, claim, group), 403)
    resp = RedirectResponse(pending["next"], status_code=302)
    _start_session(resp, name)
    resp.delete_cookie(LOGIN)
    return resp


def _group_refusal(name: str, claims: dict, claim: str, group: str) -> str:
    if claim not in claims:
        return (
            f"Signed in as {name}, but the provider sent no '{claim}' claim, so membership of "
            f"'{group}' can't be checked. The provider may need the 'groups' scope (oidc_scopes)."
        )
    return f"Signed in as {name}, who isn't in the group '{group}' (claim '{claim}')."


def _test_result(name, claims, claim, group, allowed, cfg) -> RedirectResponse:
    seen = claims.get(claim)
    shown = ", ".join(map(str, seen[:10])) if isinstance(seen, list) else (seen or "nothing")
    if allowed:
        sso.save({sso.TESTED: cfg.fingerprint()})
        note = f"The test sign-in worked: you're {name}" + (
            f", in '{group}'." if group else f". The '{claim}' claim held: {shown}."
        )
    else:
        note = "The test sign-in reached the provider, but: " + _group_refusal(
            name, claims, claim, group
        )
    resp = RedirectResponse("/settings?" + urlencode({"note": note}) + "#sso", status_code=302)
    resp.delete_cookie(LOGIN)
    return resp


def signed_out():
    return _refuse("Signed out.", 200, ("/login", "Sign in again"))


# ---- every request ----------------------------------------------------------------------


async def middleware(request: Request, call_next):
    """Board pages need a signed-in user in `local` and `oidc` modes. The check can read the
    database, so it runs in a worker thread: a slow query never holds up other requests (#105)."""
    if request.url.path.startswith(OPEN):  # before mode(), which can read the database (#70)
        return await call_next(request)
    refused = await run_in_threadpool(_gate, request)
    return refused if refused is not None else await call_next(request)


def _gate(request: Request):
    """None to let the request through (with `request.state.user` set when signed in), or the
    response that refuses it."""
    path = request.url.path
    m = mode()
    if m == "none":
        return None
    if m == "oidc" and not configured() and not passwords_allowed():
        return _not_configured()
    who = user(request)
    if who is None:
        if path.endswith(".json"):
            return JSONResponse({"error": "sign in first"}, status_code=401)
        if m == "local":
            with session() as db:
                if not users.count(db):
                    return RedirectResponse("/setup", status_code=302)
        target = path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse("/login?next=" + quote(target, safe=""), status_code=302)
    request.state.user = who
    return None
