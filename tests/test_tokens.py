"""Tokens per client, project and ticket: read by the importers, priced, split by subscription."""

from __future__ import annotations

import io
import json
import urllib.request
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from ledger import service, timetrack, tokens, tokenuse
from ledger.db import session
from ledger.models import TokenUse

TEXT = ("SECRET-PROMPT", "SECRET-REPLY")


@pytest.fixture
def token():
    with session() as db:
        _, t = tokens.new(db, "tokens")
    return t


@pytest.fixture
def via_board(anonymous, monkeypatch):
    sent = []

    def urlopen(req, timeout=None):
        path = req.full_url.split("localhost:8000", 1)[1]
        sent.append(req.data.decode())
        r = anonymous.post(path, content=req.data, headers=dict(req.header_items()))
        assert r.status_code == 200, r.text
        return io.BytesIO(r.content)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return sent


def _script(anonymous, path: str) -> dict:
    ns: dict = {"__name__": "ledger_import"}
    exec(compile(anonymous.get(path).text, "ledger-import.py", "exec"), ns)
    return ns


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _reply(mid, at, *, model="claude-opus-5-5", out=100, cwd="/w/billing-api", side=False):
    usage = {
        "input_tokens": 3,
        "cache_creation_input_tokens": 1000,
        "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 1000},
        "cache_read_input_tokens": 20000,
        "output_tokens": out,
        "speed": "standard",
    }
    return json.dumps(
        {
            "type": "assistant",
            "timestamp": at,
            "sessionId": "s1",
            "cwd": cwd,
            "gitBranch": "feature/ACME-42-retries",
            "isSidechain": side,
            "message": {
                "id": mid,
                "model": model,
                "role": "assistant",
                "content": [{"type": "text", "text": "SECRET-REPLY"}],
                "usage": usage,
            },
        }
    )


# ---- the Claude Code importer ------------------------------------------------------------------


def test_each_reply_counts_once_and_subagents_count_too(
    anonymous, tmp_path, token, monkeypatch, via_board
):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
    t = datetime.now(UTC) - timedelta(hours=2)
    a, b = _iso(t), _iso(t + timedelta(minutes=1))
    home = tmp_path / ".claude" / "projects" / "p"
    (home / "s1" / "subagents").mkdir(parents=True)
    prompt = json.dumps(
        {
            "type": "user",
            "timestamp": a,
            "sessionId": "s1",
            "cwd": "/w/billing-api",
            "gitBranch": "feature/ACME-42-retries",
            "message": {"role": "user", "content": "SECRET-PROMPT"},
        }
    )
    (home / "s1.jsonl").write_text(
        "\n".join(
            [
                prompt,
                _reply("msg_1", a, out=40),  # the same reply, written three times as it streams
                _reply("msg_1", a, out=100),
                _reply("msg_1", a, out=100),
                _reply("msg_2", b, model="<synthetic>"),  # Claude Code's own placeholder: no model
            ]
        )
        + "\n"
    )
    (home / "s1" / "subagents" / "agent-1.jsonl").write_text(
        _reply("msg_3", b, model="claude-sonnet-5-5", side=True) + "\n"
    )
    (tmp_path / ".ledger-token").write_text(token)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("LEDGER_TOKEN_FILE", raising=False)
    monkeypatch.setattr("sys.argv", ["ledger-import.py"])
    imp = _script(anonymous, "/api/time/import.py")
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    imp["main"]()
    assert "2 replies' token counts: 2 added" in out.getvalue()
    assert not any(x in "".join(via_board) for x in TEXT), "never anything said"
    with session() as db:
        rows = {r.key: r for r in db.scalars(select(TokenUse))}
        assert set(rows) == {"claude:msg_1", "claude:msg_3"}
        r = rows["claude:msg_1"]
        assert (r.input, r.cache_write_1h, r.cache_read, r.output) == (3, 1000, 20000, 100)
        assert r.tracker_id == "ACME-42" and r.project_id is not None, "matched like time"
        assert rows["claude:msg_3"].project_id == r.project_id, "a subagent's go to its project"
    imp["main"]()  # again: the hook does this after every reply
    assert "2 replies' token counts: 0 added" in out.getvalue()
    with session() as db:
        assert len(list(db.scalars(select(TokenUse)))) == 2


def test_the_hooks_run_brings_in_its_own_subagents(anonymous, tmp_path):
    imp = _script(anonymous, "/api/time/import.py")
    t = _iso(datetime.now(UTC))
    f = tmp_path / "s1.jsonl"
    f.write_text(_reply("msg_1", t) + "\n")
    assert [r["key"] for r in imp["usage"](str(f), "")] == ["claude:msg_1"]
    assert imp["usage"](str(f), "2999-01-01") == [], "--since"


# ---- the Codex importer ------------------------------------------------------------------------


def test_codex_counts_the_change_between_readings(anonymous, tmp_path):
    imp = _script(anonymous, "/api/time/codex-import.py")

    def reading(ts, inp, cached, out):
        tot = {
            "input_tokens": inp,
            "cached_input_tokens": cached,
            "cache_write_input_tokens": 0,
            "output_tokens": out,
            "reasoning_output_tokens": 0,
            "total_tokens": inp + out,
        }
        return json.dumps(
            {
                "timestamp": ts,
                "type": "event_msg",
                "payload": {"type": "token_count", "info": {"total_token_usage": tot}},
            }
        )

    lines = [
        json.dumps(
            {
                "timestamp": "2026-12-11T03:00:00Z",
                "type": "session_meta",
                "payload": {
                    "id": "c1",
                    "cwd": "/w/billing-api",
                    "git": {"branch": "feature/ACME-42-x"},
                },
            }
        ),
        json.dumps(
            {
                "timestamp": "2026-12-11T03:00:01Z",
                "type": "turn_context",
                "payload": {"model": "some-codex-model"},
            }
        ),
        reading("2026-12-11T03:00:02Z", 1000, 600, 50),
        reading("2026-12-11T03:00:03Z", 1000, 600, 50),  # the same reading again: nothing new
        reading("2026-12-11T03:00:04Z", 3000, 2400, 80),
        json.dumps(
            {
                "timestamp": "2026-12-11T03:00:05Z",
                "type": "event_msg",
                "payload": {"type": "token_count"},
            }
        ),  # no info: skipped
    ]
    f = tmp_path / "rollout.jsonl"
    f.write_text("\n".join(lines) + "\n")
    got = imp["usage"](str(f), "")
    assert [(r["input"], r["cache_read"], r["output"]) for r in got] == [
        (400, 600, 50),
        (200, 1800, 30),
    ]
    assert {r["model"] for r in got} == {"some-codex-model"}
    assert {r["dir"] for r in got} == {"billing-api"} and got[0]["key"] != got[1]["key"]


# ---- the API -----------------------------------------------------------------------------------


def _rec(key, at, folder="billing-api", **counts):
    return {
        "key": key,
        "tool": "claude",
        "at": at,
        "session_id": "s",
        "model": "claude-opus-5-5",
        "dir": folder,
        "branch": "feature/acme-9-x",
        **{
            "input": 0,
            "cache_write_5m": 0,
            "cache_write_1h": 0,
            "cache_read": 0,
            "output": 1000,
            **counts,
        },
    }


def test_the_api_takes_counts_once_and_refuses_without_a_token(board, token):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
    now = _iso(datetime.now(UTC) - timedelta(minutes=5))
    body = {
        "records": [
            _rec("k1", now),
            _rec("k2", "not a time"),
            _rec("k3", _iso(datetime.now(UTC) + timedelta(days=1))),
            _rec("k4", now, output=-1),
            _rec("k5", now, output=0),  # nothing used
            {**_rec("k6", now), "tool": "other"},
        ]
    }
    auth = {"authorization": f"Bearer {token}"}
    assert board.post("/api/usage/batch", json=body).status_code == 401
    assert board.post("/api/usage/batch", json=body, headers=auth).json() == {
        "added": 1,
        "skipped": 5,
    }
    assert board.post("/api/usage/batch", json=body, headers=auth).json() == {
        "added": 0,
        "skipped": 6,
    }
    assert board.post("/api/usage/batch", json={"records": "x"}, headers=auth).status_code == 400


def test_a_folder_assigned_later_takes_its_tokens_along(board, token):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        tokenuse.record_batch(db, [_rec("k1", _iso(datetime.now(UTC)), folder="scratch")])
    with session() as db:
        assert db.scalar(select(TokenUse.project_id)) is None
        timetrack.assign(db, "scratch", "billing-api")
        db.commit()
    with session() as db:
        assert db.scalar(select(TokenUse.project_id)) is not None


# ---- prices ------------------------------------------------------------------------------------


def _row(model, *, fast=False, **counts):
    base = dict.fromkeys(tokenuse.COUNTS, 0)
    return SimpleNamespace(model=model, fast=fast, **{**base, **counts})


def test_prices_match_the_longest_model_id_and_know_tiers_and_fast_mode():
    p = tokenuse.DEFAULT_PRICES
    assert tokenuse.cost(_row("claude-opus-5-5", output=1_000_000), p) == 20
    assert tokenuse.cost(_row("claude-opus-5-20260101", output=1_000_000), p) == 25, "dated id"
    assert tokenuse.cost(_row("claude-opus-5-5", fast=True, output=1_000_000), p) == 40
    assert tokenuse.cost(_row("claude-sonnet-5-5", fast=True, output=1_000_000), p) == 10, (
        "no fast mode there"
    )
    small = _row("claude-haiku-5-5", input=50_000, output=1_000_000)
    big = _row("claude-haiku-5-5", input=50_000, cache_read=60_000, output=1_000_000)
    assert tokenuse.cost(small, p) == pytest.approx(0.505)
    assert tokenuse.cost(big, p) == pytest.approx(0.025 + 0.003 + 2.5), "over 100k: all rates"
    assert tokenuse.cost(_row("gpt-something", output=5), p) is None


def test_the_price_table_reads_back_what_it_writes_and_refuses_nonsense(board):
    text = tokenuse.prices_text(tokenuse.DEFAULT_PRICES)
    assert tokenuse.parse_prices(text) == {
        k: {**v, "rates": [float(x) for x in v["rates"]]}
        | (
            {
                "over": {
                    "tokens": v["over"]["tokens"],
                    "rates": [float(x) for x in v["over"]["rates"]],
                }
            }
            if "over" in v
            else {}
        )
        for k, v in tokenuse.DEFAULT_PRICES.items()
    }
    for bad in (
        "claude-x: 1, 2",
        "claude-x: 1,2,3,4,five",
        "claude-x 1,2,3,4,5",
        "claude-x: 1,2,3,4,5 | slow x2",
    ):
        with pytest.raises(service.WriteRefused):
            tokenuse.parse_prices(bad)
    page = board.get("/tokens").text
    board.post("/tokens/prices", data={"prices": "my-model: 1, 1, 1, 1, 2", "next": "/tokens"})
    with session() as db:
        assert tokenuse.prices(db) == {"my-model": {"rates": [1, 1, 1, 1, 2]}}
    board.post("/tokens/prices", data={"prices": "", "next": "/tokens"})
    with session() as db:
        assert tokenuse.prices(db) == tokenuse.DEFAULT_PRICES, "empty: back to published"
    assert "published Claude API prices" in page


# ---- the subscription split --------------------------------------------------------------------


def test_each_month_of_the_subscription_is_split_by_what_each_client_used(board, s):
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(s.timezone)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        service.add_project(db, "site", client="Initech", dirs=["site"])
        last = date.today().replace(day=1) - timedelta(days=1)
        noon = datetime.combine(last.replace(day=10), datetime.min.time(), tzinfo=tz).replace(
            hour=12
        )
        tokenuse.record_batch(
            db,
            [
                _rec("a", _iso(noon), output=3_000_000),  # $60 on Opus 5.5
                _rec("b", _iso(noon), folder="site", output=1_000_000),  # $20
                _rec("c", _iso(noon), folder="nowhere", output=1_000_000),  # $20, no project
            ],
        )
        month = last.strftime("%Y-%m")
        board.post("/tokens/subscription", data={"subscription": f"{month}: 200", "next": "/"})
    with session() as db:
        acme = tokenuse.summary(db, "Acme Robotics", last.replace(day=1), last)
        assert acme["total"]["api_usd"] == pytest.approx(60)
        assert acme["total"]["share_usd"] == pytest.approx(120), "60 of 100 of $200"
        one_day = tokenuse.summary(db, "Acme Robotics", noon.date(), noon.date())
        assert one_day["total"]["share_usd"] == pytest.approx(120), "same, whatever the range"
        every = tokenuse.summary(db, timetrack.ALL, last.replace(day=1), last)
        assert every["total"]["share_usd"] == pytest.approx(200)
        assert [x["project"] for x in every["projects"]] == [
            "billing-api",
            "site",
            "not matched: nowhere",
        ]
        with pytest.raises(service.WriteRefused):
            tokenuse.set_subscription(db, "2026-13: 5", source="board")
    page = board.get(f"/tokens?client=Acme%20Robotics&start={last.replace(day=1)}&end={last}").text
    assert "$120.00" in page and "$60.00" in page and "billing-api" in page
    assert "nowhere" not in page, "another client's folders aren't Acme's"
    csv = board.get(
        f"/export/tokens.csv?client=All%20clients&start={last.replace(day=1)}&end={last}"
    ).text
    assert csv.splitlines()[0].startswith("client,project,model,replies")
    assert "Acme Robotics,billing-api,claude-opus-5-5,1,0,0,0,0,3000000,60.00,120.00" in csv


def test_sessions_can_ask_what_a_client_used(board, token):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        tokenuse.record_batch(db, [_rec("a", _iso(datetime.now(UTC) - timedelta(minutes=1)))])
    headers = {
        "accept": "application/json, text/event-stream",
        "content-type": "application/json",
        "authorization": f"Bearer {token}",
    }
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "token_use", "arguments": {"client": "Acme Robotics"}},
    }
    r = board.post("/mcp", json=body, headers=headers).json()
    out = json.loads(r["result"]["content"][0]["text"])
    assert out["total"]["output"] == 1000 and out["total"]["api_usd"] == 0.02
    assert out["projects"][0]["project"] == "billing-api"
    assert out["total"]["subscription_share_usd"] is None, "none set"


def test_an_empty_range_says_where_tokens_come_from(board):
    page = board.get("/tokens").text
    assert "No token counts in these days" in page


def test_ai_usage_is_in_the_sidebar_of_every_page(board):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        service.add_project(db, "site", client="Initech", dirs=["site"])
    q = "?client=Acme+Robotics"
    nav = 'href="/tokens?client=Acme%20Robotics">'
    pages = ("/", "/projects", "/projects/billing-api", "/standups", "/people", "/time")
    for path in (*pages, "/time-week", "/tokens", "/settings"):
        page = board.get(path + q).text
        # Twice: the sidebar, and the menu on a phone.
        links = [x for x in page.split("<a ") if "AI usage</a>" in x and 'class="nav' in x]
        assert len(links) == 2, path
        assert all(("nav on" in x) == (path == "/tokens") for x in links), path
        if path != "/settings":
            assert all(nav in x for x in links), f"{path}: keeps the client"
    page = board.get("/tokens" + q).text
    assert "<h1>AI usage</h1>" in page
    assert "client=All%20clients" in page, "every client at once is still offered"


def test_a_day_and_a_week_link_to_their_own_usage(board):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
    q = "client=Acme%20Robotics"
    day = board.get(f"/time/2026-03-04?{q}").text
    assert f'href="/tokens?start=2026-03-04&end=2026-03-04&{q}">AI usage</a>' in day
    week = board.get(f"/time-week?of=2026-03-04&{q}").text
    assert f'href="/tokens?start=2026-03-02&end=2026-03-08&{q}">AI usage</a>' in week
