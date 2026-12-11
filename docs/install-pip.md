# Installing with pip

Running Ledger without Docker, with Python 3.11 or newer and `git` (pip fetches Ledger with it).

```sh
pip install "git+https://github.com/mulbane/ledger"
ledger serve        # the board and MCP at http://localhost:8000, data in ./ledger.db
```

The setup code is in the `ledger serve` output. Everything else is the same as with Docker:
create your account, then use **Settings → Connect** on the board.

> **Name clash:** the `ledger` command shares its name with the plain-text accounting tool
> [Ledger](https://ledger-cli.org). If you have that installed, run this one as
> `python -m ledger`, or install it in its own virtualenv.

## Connecting

**Settings → Connect** works the same as with Docker. To do it by hand, see
[connecting](connecting.md).

[Back to the README](../README.md)
