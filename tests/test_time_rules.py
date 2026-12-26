"""Time per ticket: the fixed rules, without a database."""

import json
import runpy
from datetime import UTC, datetime, timedelta
from itertools import pairwise

from ledger.rules import (
    Block,
    snap,
    subtract,
    ticket_in_branch,
    tidy,
    time_blocks,
    to_quarters,
    unattended,
)

T0 = datetime(2026, 3, 9, 14, 0, tzinfo=UTC)
DAY = (datetime(2026, 3, 9, 4, 0, tzinfo=UTC), datetime(2026, 3, 10, 4, 0, tzinfo=UTC))
A, B = (1, "ABC-1"), (2, None)


def m(n):
    return T0 + timedelta(minutes=n)


def test_the_ticket_comes_from_the_branch_in_any_case():
    assert ticket_in_branch("feature/acme-42-migrate-billing-to-the-new-api") == "ACME-42"
    assert ticket_in_branch("ABC-77") == "ABC-77"
    assert ticket_in_branch("fix/12-tidy-old-sessions") is None, (
        "a bare issue number isn't a ticket"
    )
    assert ticket_in_branch("main") is None and ticket_in_branch(None) is None


def test_a_reply_extends_the_block_and_a_long_gap_ends_it():
    blocks = time_blocks(
        [
            (m(0), "prompt", A),
            (m(5), "stop", A),
            (m(19), "prompt", A),
            (m(30), "stop", A),
            (m(51), "prompt", A),
            (m(55), "stop", A),
        ],
        *DAY,
    )
    assert [(b.start, b.end) for b in blocks] == [(m(0), m(30)), (m(51), m(55))], "21 min idle"


def test_the_idle_gap_is_a_parameter():
    events = [(m(0), "prompt", A), (m(5), "stop", A), (m(15), "prompt", A), (m(20), "stop", A)]
    assert len(time_blocks(events, *DAY, idle=timedelta(minutes=5))) == 2
    assert len(time_blocks(events, *DAY, idle=timedelta(minutes=20))) == 1


def test_switching_projects_hands_the_time_over_at_the_prompt():
    blocks = time_blocks(
        [(m(0), "prompt", A), (m(10), "stop", A), (m(15), "prompt", B), (m(25), "stop", B)], *DAY
    )
    assert [(b.key, b.start, b.end) for b in blocks] == [(A, m(0), m(15)), (B, m(15), m(25))]


def test_a_reply_alone_counts_for_nothing_and_blocks_are_clipped_to_the_day():
    assert time_blocks([(m(0), "stop", A)], *DAY) == []
    late = DAY[1] - timedelta(minutes=10)
    blocks = time_blocks([(late, "prompt", A), (late + timedelta(minutes=15), "stop", A)], *DAY)
    assert [b.minutes for b in blocks] == [10]


def test_hand_entered_time_wins_where_it_overlaps():
    blocks = time_blocks([(m(i), "prompt", A) for i in range(0, 61, 10)], *DAY)
    left = subtract(blocks, [(m(20), m(40))])
    assert [(b.start, b.end) for b in left] == [(m(0), m(20)), (m(40), m(60))]


def test_a_long_reply_is_work_not_idle_time():
    blocks = time_blocks(
        [(m(0), "prompt", A), (m(30), "stop", A), (m(70), "prompt", A), (m(72), "stop", A)], *DAY
    )
    assert [(b.start, b.end) for b in blocks] == [(m(0), m(30)), (m(70), m(72))]


def test_the_importer_reads_only_when_prompts_and_replies_happened(tmp_path):
    """The served importer: real prompts only (not tool results, notifications or meta), the last
    reply of each turn as the stop, and nothing that was said."""
    from ledger.sources import claude_code

    lines = [
        {
            "type": "user",
            "timestamp": "2026-03-08T14:00:00Z",
            "cwd": str(tmp_path),
            "gitBranch": "feature/abc-5-x",
            "sessionId": "s",
            "message": {"content": "private plans"},
        },
        {
            "type": "assistant",
            "timestamp": "2026-03-08T14:01:00Z",
            "message": {"content": [{"type": "text", "text": "x"}]},
        },
        {
            "type": "user",
            "timestamp": "2026-03-08T14:02:00Z",
            "toolUseResult": {},
            "message": {"content": [{"type": "tool_result"}]},
        },
        {
            "type": "assistant",
            "timestamp": "2026-03-08T14:09:00Z",
            "message": {"content": [{"type": "text", "text": "y"}]},
        },
        {
            "type": "user",
            "timestamp": "2026-03-08T14:10:00Z",
            "message": {"content": "<task-notification>done</task-notification>"},
        },
        {
            "type": "user",
            "timestamp": "2026-03-08T14:11:00Z",
            "isMeta": True,
            "message": {"content": "meta"},
        },
    ]
    f = tmp_path / "s.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in lines))
    script = tmp_path / "ledger-import.py"
    script.write_text(claude_code.IMPORT.replace("__URL__", "https://example.invalid"))
    mod = runpy.run_path(str(script))
    evs = mod["events"](str(f), "")
    assert [(e["event"], e["at"]) for e in evs] == [
        ("prompt", "2026-03-08T14:00:00Z"),
        ("stop", "2026-03-08T14:09:00Z"),
    ]
    assert all("private" not in json.dumps(e) for e in evs)
    assert evs[0]["branch"] == "feature/abc-5-x" and evs[0]["session_id"] == "s"


def test_the_served_scripts_find_the_token_file_in_order(tmp_path, monkeypatch):
    from ledger.sources import claude_code

    script = tmp_path / "ledger-import.py"
    script.write_text(claude_code.IMPORT.replace("__TOKEN_FILE__", ""))
    mod = runpy.run_path(str(script))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("LEDGER_TOKEN_FILE", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    (home / ".ledger-token").write_text("from-home\n")
    assert mod["ledger_token"]() == "from-home"
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "ledger-token").write_text("from-config-dir")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    assert mod["ledger_token"]() == "from-config-dir"
    own = tmp_path / "own"
    own.write_text("from-env")
    monkeypatch.setenv("LEDGER_TOKEN_FILE", str(own))
    assert mod["ledger_token"]() == "from-env"


def test_tidying_drops_slivers_and_folds_short_switches():
    C = (1, "ABC-2")
    blocks = [
        Block(A, m(0), m(30)),
        Block(C, m(30), m(33)),
        Block(A, m(33), m(60)),
        Block(C, m(60), m(60.5)),
        Block(C, m(70), m(90)),
    ]
    out = tidy(blocks)
    assert [(b.key, b.start, b.end) for b in out] == [(A, m(0), m(60)), (C, m(70), m(90))]
    long_switch = [Block(A, m(0), m(30)), Block(C, m(30), m(40)), Block(A, m(40), m(60))]
    assert len(tidy(long_switch)) == 3, "ten minutes on another ticket stays its own"


def _row(a, b, tid="ABC-1", note=None):
    return {
        "start": m(a),
        "end": m(b),
        "project": "p",
        "tracker_id": tid,
        "note": note,
        "minutes": b - a,
    }


def test_billable_time_is_in_quarter_hours():
    assert (
        snap(m(7)) == m(0) and snap(m(8)) == m(15) and snap(m(52)) == m(45) and snap(m(53)) == m(60)
    )
    out = to_quarters([_row(18, 20), _row(57, 68), _row(75, 81, "ABC-2"), _row(84, 200)])
    assert [(r["start"], r["end"], r["tracker_id"]) for r in out] == [
        (m(60), m(75), "ABC-1"),  # 11 minutes worked -> a quarter hour; 18-20 (2 min) dropped
        (m(90), m(210), "ABC-1"),  # 116 minutes -> 2 hours, from 90
    ], "the 6-minute ABC-2 stretch is under half a quarter hour: dropped"
    joined = to_quarters([_row(0, 20), _row(22, 44)])
    assert [(r["start"], r["end"]) for r in joined] == [(m(0), m(45))], "20 + 22 minutes, 2 apart"
    assert all(r["minutes"] % 15 == 0 for r in out + joined)


def test_rounding_step_join_gap_and_short_stretches_are_settings():
    assert [r["minutes"] for r in to_quarters([_row(0, 4)], drop_under_half=False)] == [15]
    assert [r["minutes"] for r in to_quarters([_row(0, 4)])] == []
    six = to_quarters([_row(0, 7)], step=6)
    assert [(r["start"], r["minutes"]) for r in six] == [(m(0), 6)]
    apart = to_quarters([_row(0, 20), _row(30, 50)], join_gap=5)
    assert len(apart) == 2, "10 minutes apart is more than a 5-minute join gap"


def test_work_just_before_midnight_stays_in_the_day():
    midnight = DAY[1]
    late = [
        {
            "start": midnight - timedelta(minutes=10),
            "end": midnight,
            "project": "p",
            "tracker_id": "ABC-1",
            "note": None,
            "minutes": 10,
        }
    ]
    out = to_quarters(late, until=midnight)
    assert [(r["start"], r["end"]) for r in out] == [(midnight - timedelta(minutes=15), midnight)]


def test_stretches_crowded_at_midnight_slide_earlier_not_past_it():
    midnight = DAY[1]

    def row(before_a, before_b, tid):
        return {
            "start": midnight - timedelta(minutes=before_a),
            "end": midnight - timedelta(minutes=before_b),
            "project": "p",
            "tracker_id": tid,
            "note": None,
            "minutes": before_a - before_b,
        }

    # ABC-1 23:40-23:52 (12 min) and ABC-2 23:52-24:00 (8 min) both bill a quarter hour and both
    # snap to 23:45; ABC-2 is bumped to 24:00-24:15, then the backward pass slides both back.
    out = to_quarters([row(20, 8, "ABC-1"), row(8, 0, "ABC-2")], until=midnight)
    q = timedelta(minutes=15)
    assert [(r["tracker_id"], r["start"], r["end"]) for r in out] == [
        ("ABC-1", midnight - 2 * q, midnight - q),
        ("ABC-2", midnight - q, midnight),
    ]
    assert all(r["end"] <= midnight for r in out)
    assert all(a["end"] <= b["start"] for a, b in pairwise(out))


def test_titles_are_said_short_and_once():
    from ledger.rules import short_title
    from ledger.work import say

    assert short_title("Migrate billing to the new API and retire the old client") == (
        "Migrate billing to the new API"
    )
    assert short_title("Deploy the export job into production at data.example.com") == (
        "Deploy the export job into production"
    )
    assert (
        short_title("Cache the order list offline (sync later)") == "Cache the order list offline"
    )
    assert short_title("Fix it") == "Fix it" and short_title(None) is None
    assert short_title("Attach the attachments to the attestation form") == (
        "Attach the attachments to the attestation form"
    ), "no break inside a word"
    assert (
        short_title("One two three four five six seven eight nine", 5) == "One two three four five"
    )
    said: set = set()
    t = {"tracker_id": "ABC-1", "title": "Migrate billing to the new API and retire it"}
    assert say(t, {}, said) == "ABC-1, Migrate billing to the new API"
    assert say(t, {}, said) == "ABC-1"


def test_possible_time_finds_quick_prompts_with_long_gaps():
    """Monday morning: nine quick exchanges between 10:38 and 12:14, each answered within a
    minute or two, nothing counted. That stretch is possible time, 10:30-12:15."""
    from datetime import timedelta

    from ledger.rules import possible_time

    day = datetime(2026, 3, 9, 0, 0, tzinfo=UTC)
    k = (1, "ACME-7")

    def at(h, m):
        return day.replace(hour=h, minute=m)

    events = []
    for h, m in [(10, 38), (11, 5), (11, 48), (12, 10), (12, 11), (12, 13), (12, 14)]:
        events += [(at(h, m), "prompt", k), (at(h, m) + timedelta(seconds=50), "stop", k)]
    end = day + timedelta(days=1)
    got = possible_time(events, [], day, end, max_gap=timedelta(minutes=60))
    assert [(g["start"], g["end"], g["prompts"]) for g in got] == [(at(10, 30), at(12, 15), 7)]

    # Whatever is already counted isn't possible time again.
    got = possible_time(events, [(at(11, 0), at(11, 30))], day, end, max_gap=timedelta(minutes=60))
    assert [(g["start"], g["end"]) for g in got] == [
        (at(10, 30), at(11, 0)),
        (at(11, 30), at(12, 15)),
    ]

    # A gap longer than max_gap splits the stretch; a lone quick question isn't a stretch.
    got = possible_time(events, [], day, end, max_gap=timedelta(minutes=30))
    assert [(g["start"], g["end"]) for g in got] == [
        (at(10, 30), at(11, 15)),
        (at(11, 45), at(12, 15)),
    ]
    lone = [(at(15, 0), "prompt", k), (at(15, 1), "stop", k)]
    assert possible_time(lone, [], day, end, max_gap=timedelta(minutes=60)) == []


def test_branch_labels_keep_only_safe_names():
    from ledger.rules import branch_label

    assert branch_label("dev") == "dev" and branch_label("main") == "main"
    assert branch_label("feature/abc-12-thing") is None, "a ticket: the ticket is kept instead"
    assert branch_label("spike/try-the-internal-cluster") == "another branch"
    assert branch_label("") is None


def _rows(*minutes, gap=60):
    from datetime import UTC, datetime, timedelta

    t = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)
    out = []
    for i, m in enumerate(minutes):
        out.append(
            {
                "project": "api",
                "tracker_id": f"ACME-{i}",
                "note": None,
                "kind": "computed",
                "start": t,
                "end": t + timedelta(minutes=m),
                "minutes": m,
            }
        )
        t += timedelta(minutes=m + gap)
    return out


def test_fair_rounding_keeps_the_day_within_one_step():
    from ledger.rules import round_day

    # Seven 9-minute stretches: each alone would round up to 15 (105 min) or drop.
    # Fairly, 63 exact minutes become 60: four stretches get a quarter, three none.
    rows = round_day(_rows(*[9] * 7), 15, "nearest")
    assert sum(r["minutes"] for r in rows) == 60 and len(rows) == 4
    assert all(r["minutes"] == 15 for r in rows)
    # 70 exact minutes -> 75. Whole steps 1 + 2 + 0; the two left go to the biggest leftovers
    # (25 has 0.67 of a step left, 8 has 0.53, 37 only 0.47).
    rows = round_day(_rows(25, 37, 8), 15, "nearest")
    assert sum(r["minutes"] for r in rows) == 75
    assert [r["minutes"] for r in rows] == [30, 30, 15]
    assert sum(r["minutes"] for r in round_day(_rows(25, 37, 8), 15, "down")) == 60
    assert sum(r["minutes"] for r in round_day(_rows(25, 37, 8), 15, "up")) == 75
    assert sum(r["minutes"] for r in round_day(_rows(25, 37, 8), 6, "nearest")) == 72
    # The old rule, kept as "each".
    assert sum(r["minutes"] for r in round_day(_rows(*[9] * 7), 15, "each")) == 105


def test_exact_rows_keep_their_minutes():
    from ledger.rules import round_day

    rows = _rows(25, 47)
    rows[1]["exact"] = True
    out = round_day(rows, 15, "nearest")
    assert [r["minutes"] for r in out] == [30, 47]


def test_carry_moves_leftovers_into_the_day():
    from ledger.rules import round_day

    # 67 exact minutes alone round to 60; with 8 minutes owed from earlier, 75.
    assert sum(r["minutes"] for r in round_day(_rows(67), 15, "nearest")) == 60
    assert sum(r["minutes"] for r in round_day(_rows(67), 15, "nearest", carry=8)) == 75
    # Earlier days billed 10 minutes too many: 68 + (-10) = 58 -> 60.
    assert sum(r["minutes"] for r in round_day(_rows(40, 28), 15, "nearest", carry=-10)) == 60


def test_a_reply_and_a_prompt_at_the_same_instant():
    """The next prompt sent the moment a reply finishes: the reply counts first, whatever order
    the events arrive in (a database needn't return equal times in any order)."""
    from datetime import UTC, datetime, timedelta

    from ledger import rules

    t = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)
    key = (1, None)
    hour = timedelta(hours=1)
    in_order = [
        (t, "prompt", key),
        (t + hour, "stop", key),
        (t + hour, "prompt", key),
        (t + 2 * hour, "stop", key),
    ]
    swapped = [in_order[0], in_order[2], in_order[1], in_order[3]]
    for events in (in_order, swapped):
        blocks = rules.time_blocks(events, t - hour, t + 5 * hour)
        assert sum(b.minutes for b in blocks) == 120, events


def test_unattended_is_what_runs_past_the_limit_after_each_prompt():
    t = datetime(2026, 3, 2, 14, 0, tzinfo=UTC)
    key = (1, "ACME-42")
    events = [(t, "prompt", key)] + [
        (t + timedelta(minutes=m), "stop", key) for m in range(8, 71, 8)
    ]  # replies until 15:04, no prompt after 14:00
    events += [(t + timedelta(minutes=70), "stop", key)]
    blocks = time_blocks(events, t - timedelta(hours=1), t + timedelta(hours=3))
    assert [(b.start, b.end) for b in blocks] == [(t, t + timedelta(minutes=70))]
    away = unattended(events, blocks, timedelta(minutes=30))
    assert [(b.start, b.end) for b in away] == [
        (t + timedelta(minutes=30), t + timedelta(minutes=70))
    ]
    # A new prompt starts the count again: nothing runs 30 minutes past either prompt.
    again = [*events, (t + timedelta(minutes=25), "prompt", key)]
    blocks = time_blocks(again, t - timedelta(hours=1), t + timedelta(hours=3))
    away = unattended(again, blocks, timedelta(minutes=30))
    assert [(b.start, b.end) for b in away] == [
        (t + timedelta(minutes=55), t + timedelta(minutes=70))
    ]
    # A block clipped at the start of the day still counts from its prompt the evening before.
    late = [(t, "prompt", key)] + [
        (t + timedelta(minutes=m), "stop", key) for m in range(10, 61, 10)
    ]
    blocks = time_blocks(late, t + timedelta(minutes=20), t + timedelta(hours=3))
    away = unattended(late, blocks, timedelta(minutes=30))
    assert [(b.start, b.end) for b in away] == [
        (t + timedelta(minutes=30), t + timedelta(minutes=60))
    ]


def test_parallel_sessions_dont_cut_each_others_long_replies():
    """#101: session A asks at 14:00 and its reply finishes at 15:00; session B does a quick
    turn at 14:02. A's hour still counts, B has its minute, and each minute counts once."""

    def spans(events):
        return [(b.key, b.start, b.end) for b in time_blocks(events, *DAY)]

    a = [(m(0), "prompt", A, "a"), (m(60), "stop", A, "a")]
    assert spans(a) == [(A, m(0), m(60))]
    b = [(m(2), "prompt", B, "b"), (m(3), "stop", B, "b")]
    assert spans(a + b) == [(A, m(0), m(2)), (B, m(2), m(3)), (A, m(3), m(60))]
    # The same ticket in both: one block, the hour once.
    same = [(m(2), "prompt", A, "b"), (m(3), "stop", A, "b")]
    assert spans(a + same) == [(A, m(0), m(60))]
    # One after the other, within idle_minutes: the gap counts, as a switch within one does.
    later = [(m(70), "prompt", B, "b"), (m(80), "stop", B, "b")]
    assert spans(a + later) == [(A, m(0), m(70)), (B, m(70), m(80))]
    # A prompt nothing answered, then another session's prompt within idle_minutes: the time
    # between counts, as it did before sessions were told apart.
    dropped = [(m(0), "prompt", A, "a"), (m(15), "prompt", B, "b"), (m(16), "stop", B, "b")]
    assert spans(dropped) == [(A, m(0), m(15)), (B, m(15), m(16))]
    # Without sessions (or with one) nothing changes: B's turn ends A's block, as before.
    plain = [e[:3] for e in a + b]
    assert spans(plain) == [(A, m(0), m(2)), (B, m(2), m(3))]
