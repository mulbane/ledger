# Connecting Claude Code or Codex

Ledger's MCP server is part of the same container as the board. Its address is always your
board's address followed by `/mcp`:

| How you run Ledger | Board | MCP |
| --- | --- | --- |
| `docker run` or `docker compose` on the machine you code on | `http://localhost:8000` | `http://localhost:8000/mcp` |
| `ledger serve` (pip) on the machine you code on | `http://localhost:8000` | `http://localhost:8000/mcp` |
| On another machine or server, behind your own hostname | `https://ledger.example.com` | `https://ledger.example.com/mcp` |
| Kubernetes, behind an Ingress | your Ingress host | your Ingress host + `/mcp` |

## Running it somewhere other than your own machine

Two things change:

1. **Set `LEDGER_BOARD_URL`** to the address you'll open the board at, e.g.
   `-e LEDGER_BOARD_URL=https://ledger.example.com` on `docker run`, or in `compose.yaml`. Sign-in
   redirects, the Connect command and the time hook all use it. If it's wrong, Connect warns
   you.
2. **Make the port reachable.** The README's `docker run` publishes port 8000 on `127.0.0.1` only,
   so only that machine can reach it. Put Ledger behind a reverse proxy with TLS (Caddy, nginx,
   Traefik, an Ingress) rather than publishing 8000 to your network. Tokens travel in a header,
   so use https for anything that leaves the machine. Set `LEDGER_TRUSTED_PROXIES` to the proxy's
   address so Ledger sees each visitor's own (sign-in rate limits count per address).

   Caddy, which gets the certificate for you:
   ```
   ledger.example.com {
       reverse_proxy 127.0.0.1:8000
   }
   ```
   nginx:
   ```nginx
   location / {
       proxy_pass http://127.0.0.1:8000;
       proxy_set_header Host $host;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_set_header X-Forwarded-Proto $scheme;
       proxy_buffering off;   # MCP streams its answers
   }
   ```

## The easy way: Connect

On the board, open **Settings → Connect**, pick Claude Code or Codex and run the command it shows, on each
machine you code on. It registers the MCP server at the address above, stores a token for that
machine in a file only you can read, and installs the time hook. Codex runs the hook only once you
trust it: open Codex and type `/hooks`. Running it again is safe.

The command carries the token, so it lands in your shell history. Clear that line, or revoke the
token under Settings → API tokens if the command was ever shared.

## By hand

Make a token: **Settings → API tokens** on the board, or
`docker exec ledger ledger token new --name laptop`. It's shown once. Then, with your MCP address
in place of `http://localhost:8000/mcp`:

**Claude Code**

```sh
claude mcp add --scope user --transport http ledger http://localhost:8000/mcp \
  --header "Authorization: Bearer <token>"
```

For time tracking, also install the hook: see [time tracking](time-tracking.md).

**Codex**, in `~/.codex/config.toml`:

```toml
[mcp_servers.ledger]
url = "http://localhost:8000/mcp"
bearer_token_env_var = "LEDGER_TOKEN"
```

and `export LEDGER_TOKEN=<token>` in the shell you start Codex from. For time tracking, also
install the hook: see [time tracking](time-tracking.md#codex).

**Anything else that speaks MCP** over streamable HTTP: the address above, with the header
`Authorization: Bearer <token>`.

## Telling your sessions to use it

Paste the snippet into your instructions file, so each session starts with the brief and hands off
before it ends: your board serves it at `/connect/CLAUDE.md.snippet` for Claude Code and
`/connect/AGENTS.md.snippet` for Codex, and Connect shows it too. It's filled in from your settings:
the ticket states (`task_states`), and the blocker details to pass if `free_text_allowed` includes
`blockers`. After changing either setting, or upgrading Ledger, paste it again. The templates are
[`CLAUDE.md.snippet`](../src/ledger/snippets/CLAUDE.md.snippet) and
[`AGENTS.md.snippet`](../src/ledger/snippets/AGENTS.md.snippet).

## Checking it works

- Claude Code: `claude mcp list` shows `ledger` as connected.
- Codex: `codex mcp list` shows `ledger`.
- In a session, ask for the brief of one of your projects.

[Back to the README](../README.md)
