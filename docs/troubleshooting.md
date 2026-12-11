# Troubleshooting

**There's no setup code in the log.** It's printed only while no user exists, at startup:
`docker logs ledger 2>&1 | grep -i "setup code"`. If a user exists already, sign in instead; if
you've forgotten the password, `docker exec -it ledger ledger user passwd <name>`.

**Ledger won't start: it can't write its database.** The folder mounted at `/data` isn't writable
by the container's user. On Linux, add `--user "$(id -u):$(id -g)"` to `docker run`, or
`sudo chown 10001 <folder>`. The message in `docker logs ledger` says which folder.

**Connect warns that the command uses a different address.** The command uses `board_url`, which
must be the address the machine you code on can reach. Set `LEDGER_BOARD_URL` and restart Ledger.

**`claude mcp list` doesn't show ledger as connected.** Check Ledger is up (open the board), that
the address in `claude mcp list` is the board's address plus `/mcp`, and that the token hasn't
been revoked (Settings → API tokens shows when each was last used). Run Connect's command again
with a new token if in doubt.

**No time is being recorded.**
- Claude Code: the hook is in `~/.claude/settings.json` (or your `CLAUDE_CONFIG_DIR`). Connect
  adds it; run Connect again to repair it.
- Codex: hooks run only after you trust them. Open Codex and type `/hooks`.
- Time shows under **folders not matched**: add the folder to a project, and its time moves.
- Ledger was down: nothing is lost; see
  [when Ledger isn't running](time-tracking.md#when-ledger-isnt-running).

**A day looks short.** Quick prompts with long gaps count for little; look for **Possible time**
on the day's page, and add meetings and other work by hand. See
[time tracking](time-tracking.md#possible-time-and-time-without-a-ticket).

**Single sign-on refuses someone who's in the group.** The refusal says which claim and group were
checked. If it says the claim is missing, add `groups` to the scopes (Settings → Sign-in).

**`ledger` runs a different program.** The plain-text accounting tool
[Ledger](https://ledger-cli.org) uses the same command name. Use `python -m ledger`, or install
this one in its own virtualenv.

[Back to the README](../README.md)
