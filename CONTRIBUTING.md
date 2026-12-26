# Contributing

Thanks for helping. Ledger is small on purpose; please open an issue before a large change.

## Setup

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest -q                      # SQLite
LEDGER_TEST_DATABASE_URL=postgresql+psycopg://user:pw@localhost:5432/ledger_test pytest -q
LEDGER_TEST_DATABASE_URL=mysql+pymysql://user:pw@localhost:3306/ledger_test pytest -q   # MariaDB
ruff check . && ruff format --check .
```

The database name must contain `test`: every table is emptied before each test. The
`ledger db move` round trip also runs when `LEDGER_TEST_POSTGRES_URL` and `LEDGER_TEST_MARIADB_URL`
name two more `test` databases (it wipes them; on MariaDB the user must be able to create the
database). CI runs it.

## Guidelines

- Judgement that can be a pure function goes in `src/ledger/rules.py`, with a test.
- Schema changes need a new Alembic migration in `src/ledger/migrations/versions/`
  (`render_as_batch` is on, so it must also work on SQLite). `tests/test_cli.py` checks that the
  migrations match the models.
- Every new setting goes in `config.py`, `ledger.example.toml` and the table in `docs/configuration.md`.
- Docs change in the same PR as the code: the README's "What it does" for anything a user would
  notice, the docs page it belongs on, and `docs/cli.md` for every command (tests check settings
  and commands). Add a line under "Unreleased" in `CHANGELOG.md`.
- Use made-up names in examples, tests and docs (`Acme Robotics`, `billing-api`, `ACME-42`).
- Screenshots come only from `ledger seed-demo` data. At a release, extend the demo to show
  what's new and run `sh scripts/screenshots.sh` (Docker only: a demo server and a headless
  browser in containers, removed afterwards); it rewrites `docs/screenshots/`.
- By contributing you agree your contribution is licensed under the Apache License 2.0.
