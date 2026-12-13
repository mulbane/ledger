# CLAUDE.md

Ledger: a work ledger for your AI coding sessions. A small self-hosted service that coding sessions
(Claude Code, Codex, anything speaking MCP) use to record where each ticket stands, decisions to post,
questions to take into conversations, daily standup notes and time per ticket, with a web board.

**Open work is GitHub issues** in this repo. Start a session with `gh issue list --state open`.

## Privacy: hard rules

People run Ledger on real client work, so nothing real may ever reach this repo.
- **Never** put a real client, project, ticket, title, folder, host, person or company name in code,
  tests, docs, examples, commit messages, issues or screenshots. Use made-up names only (Acme Robotics,
  Globex, `billing-api`, `ACME-42`).
- No dated personal notes in comments. Write comments neutrally.
- **Screenshots** come only from `ledger seed-demo` data.
- `scripts/check_leaks.py` must pass. CI runs it with the `LEDGER_DENYLIST` secret; locally, point
  `LEDGER_DENYLIST_FILE` at a deny-list kept outside the repo. Never print, copy or commit a deny-list.
- Anyone's own deployment (hostnames, cluster, sign-in provider, secrets) does **not** belong in this
  repo. Keep it in a private deployment repo.

## Working agreements

- **Branches and PRs:**
  - Never work on main; branch before the first edit. One PR at a time.
  - Every piece of work gets an issue, and the issue's status has to be true.
- **No attribution:** no `Co-Authored-By`, "Generated with", session links or any AI attribution in
  commits, PR bodies, comments or docs.
- **Run tooling in a container**, so nothing gets installed on your machine:
  `docker run --rm --platform linux/amd64 -v "$PWD":/src -w /src python:3.12-slim-bookworm sh -c "apt-get -qq update >/dev/null && apt-get -qq install -y git >/dev/null; pip install -q -e '.[dev]' && ruff check . && ruff format --check . && pytest -q"`
  (the leak-check test needs git, so install it as shown).
- **Before pushing:** lint (ruff, pinned in `pyproject.toml`) and the full test suite pass. Report full
  counts: passed, failed, skipped.
- **Docs in the same PR:** anything a user would notice updates the README's "What it does" and its
  docs page; a new command goes in `docs/cli.md` and a new setting in `ledger.example.toml` and
  `docs/configuration.md` (tests check both); every PR adds a line under "Unreleased" in
  `CHANGELOG.md`. At a release, the Unreleased lines become the version's notes, and the
  screenshots are retaken from `ledger seed-demo` (extend the demo data to show what's new).
- **Changing what the tool does:** settings and defaults are deliberate decisions. To change what Ledger
  does, add a setting with the current behaviour as the default, document it in `ledger.example.toml`
  and the README's table, and test it.

## Running it

```sh
ledger migrate && ledger seed-demo && ledger serve   # demo at http://localhost:8000, demo / demo
pytest -q                                            # SQLite; set LEDGER_TEST_DATABASE_URL for Postgres
```

Personal, uncommitted notes for a contributor's own setup go in `CLAUDE.local.md` (gitignored).
