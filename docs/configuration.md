# Configuration

Every setting, its default, and where settings come from.

Instance settings come from `ledger.toml` (in the working directory, or the path in
`LEDGER_CONFIG`) or from environment variables `LEDGER_<NAME>`; the environment wins.
[`ledger.example.toml`](../ledger.example.toml) lists every option with its default. The board's
**Settings** page shows each effective value and where it came from (secrets masked).
Per-project values (client, folders, priority, status, next step, rules) are edited on the
project's page or with `ledger configure <project> --client ... --dirs ... --priority ...`.

| Setting | Default | What it does |
| --- | --- | --- |
| `title` | `Ledger` | Name on the board |
| `board_url` | `http://localhost:8000` | The board's public URL: sign-in redirects, the served hook scripts, CSRF checks |
| `history_url` | (none) | A link from each project's time spent to its history elsewhere; `{project}` becomes the project's name |
| `host` | `127.0.0.1` | Address `ledger serve` listens on (the Docker image uses `0.0.0.0`) |
| `port` | `8000` | Port for `ledger serve` |
| `trusted_proxies` | `127.0.0.1` | Addresses of your reverse proxy, comma-separated (or `*` when only the proxy can reach Ledger). Ledger then sees each visitor's own address, which sign-in rate limiting relies on |
| `serve_mcp` | `true` | Serve MCP at `/mcp` from `ledger serve` |
| `timezone` | `UTC` | Days, standups and times on the board; set it to yours, e.g. `Europe/Berlin` |
| `database_url` | `sqlite:///./ledger.db` | SQLite file, `postgresql+psycopg://user:password@host:5432/ledger` or `mysql+pymysql://user:password@host:3306/ledger` (MariaDB) |
| `auto_migrate` | `true` | Apply migrations when `ledger serve` starts |
| `auth_mode` | `local` | `local`, `oidc` or `none` (localhost only) |
| `session_hours` | `12` | How long a board sign-in lasts |
| `session_secret` | *(generated)* | Signs session cookies; empty: generated once and kept in the database |
| `login_attempts` | `5` | Failed sign-ins per address before it has to wait |
| `api_token` | *(empty)* | A bootstrap API token from the environment; prefer `ledger token new` |
| `oidc_issuer` | *(empty)* | OIDC issuer URL |
| `oidc_client_id` | *(empty)* | OIDC client id |
| `oidc_client_secret` | *(empty)* | OIDC client secret |
| `oidc_scopes` | `openid profile email` | Scopes asked for at sign-in; add `groups` if your provider sends groups only when asked (Dex, Okta) |
| `oidc_group` | *(empty)* | Only members of this group may sign in; empty: anyone the provider signs in |
| `oidc_groups_claim` | `groups` | ID-token claim that lists the user's groups |
| `writes_per_hour` | `30` | Cap on what sessions write per hour (handoffs, decisions, questions, standups). Your own clicks on the board and commands never count |
| `events_per_hour` | `2000` | Cap on live activity events per hour |
| `tracker_id_pattern` | `^[A-Z][A-Z0-9]{1,9}-\d{1,6}$` | What a ticket id looks like |
| `task_states` | `todo, started, in progress, blocked, in review, needs re-approval, waiting on PR, approved, merged into parent, done` | Ticket states. `needs re-approval`: approved, changed since. `waiting on PR`: goes up once another PR merges. `approved`: Today suggests merging. `merged into parent`: merged into another ticket's branch, done when that one is |
| `next_step_max` | `140` | Characters in a next step |
| `update_max` | `200` | Characters in a handoff's update: one plain sentence saying what changed |
| `decision_max` | `140` | Characters in a decision |
| `question_max` | `300` | Characters in a question |
| `title_max` | `80` | Characters in a ticket title |
| `standup_part_max` | `2000` | Characters in each part of a standup |
| `references_only` | `true` | Handoffs carry a ticket, a state and a next step, nothing else |
| `free_text_allowed` | `standup_notes, decisions, questions, updates` | Free text allowed while `references_only` is on. `updates` is the one-sentence update on each handoff that standups are written from, and the changes sessions record; `standup_notes` covers end-of-session updates too; add `handoff_notes` to allow done/remaining on handoffs, and `blockers` to keep what unblocks a blocked ticket, what's happening meanwhile and the ask (who it waits on and since when are always kept) |
| `sensitive_patterns` | *(none)* | Extra `label = regex` patterns refused in any stored text |
| `backfill_days` | `60` | How far back handoffs and imported activity may go |
| `round_carry` | `false` | Carry each day's rounding leftover to the next day of the week, so a week stays within one step. Per client on its tracker settings |
| `round_mode` | `nearest` | How a day rounds to `round_minutes`: `nearest` (its total to the nearest step, shared out by largest remainder), `up`, `down`, or `each` (every entry on its own). Per client on its tracker settings |
| `idle_minutes` | `20` | A gap longer than this after a reply ends a block of time |
| `max_reply_minutes` | `90` | The longest one reply counts, from its prompt (a turn left waiting overnight isn't work) |
| `round_minutes` | `15` | Billable time is in steps of this many minutes |
| `drop_under_half` | `true` | Under half a step is dropped (`false`: billed as one step) |
| `join_gap_minutes` | `15` | Stretches of the same ticket closer than this are joined |
| `possible_gap_minutes` | `60` | Quick prompts no further apart than this, whose time wasn't counted, show as possible time to keep or drop; `0` turns it off |
| `unattended_minutes` | `0` | Replies that keep finishing this long after the latest prompt, with no new one, are left out and shown with possible time to keep or drop (a long task or a loop nobody was watching); `0` turns it off and counts them as before |
| `ticket_from_prompts` | `false` | Counted time takes the ticket the session's prompts named (one of the client's ticket families), falling back to the branch's; `false` keeps the branch's and only flags rows whose prompts named other tickets |
| `unentered_days` | `0` | Days with time not yet entered in a client's time tracker (or changed since they were entered), this many days back from yesterday, are listed under **Needs you** on Today (and in the count beside it) and in `time_week`'s `not_entered`, so a day missed in an earlier week isn't lost; `0` turns it off (the Week page still shows its own week's). At most 92 |
| `time_tracker` | *(empty)* | Your time tracker's name (Toggl, Harvest, Jira Tempo…), for clients that don't set their own (**⚙ time tracker** on the Time page) and for projects with no client; empty: time isn't entered anywhere |
| `client_token_file` | *(empty)* | Where Claude Code's hook reads its token (Codex uses `$CODEX_HOME/ledger-token`); empty: `$CLAUDE_CONFIG_DIR/ledger-token`, else `~/.ledger-token` |
| `standup_cutoff` | `10:30` | The draft is saved as the day's notes at this time, for clients without a meeting time of their own (set on the Standup card's ⚙) |
| `standup_weekdays` | `mon … fri` | Days with a standup, unless a client has its own (`ledger client standup`) |
| `standup_wins` | `3` | Lines of Wins in the draft |
| `standup_yesterday` | `3` | Lines of Yesterday |
| `standup_today` | `3` | Lines of Today |
| `title_words` | `7` | Titles are shortened to this many words when spoken |

[Back to the README](../README.md)
