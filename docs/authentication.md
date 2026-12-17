# Sign-in and security

How people sign in to the board, how sessions authenticate, and what Ledger protects.

`auth_mode` decides who may use the **board**. MCP and the activity endpoints always need an
**API token** (`ledger token new`; `ledger token list`, `ledger token revoke <n>`), in every mode.
A token set with `LEDGER_API_TOKEN` works too; to manage it on the board instead, keep it as a
named token with `ledger token adopt --name <name>` (it reads the token from standard input) and
then remove the variable. The token itself doesn't change.

- **`local`** (default): usernames and passwords in Ledger's own database (argon2 hashes) and a
  signed session cookie (HttpOnly, SameSite=Lax, Secure when `board_url` is https), lasting
  `session_hours`. **First run:** while no user exists, the board asks for a one-time setup code
  that the server prints to its log at startup (`docker logs ledger`). More users:
  `ledger user create <name>` (in Docker: `docker exec -it ledger ledger user create <name>`, or
  pass the password on standard input with `--password-stdin`); change a password (and sign out its sessions): `ledger user passwd
  <name>`. Failed sign-ins are rate-limited per address.
- **`oidc`**: single sign-on with any OpenID Connect provider (authorization code flow with PKCE).
  See [single sign-on](#single-sign-on) below.
- **`none`**: no sign-in at all. Ledger refuses to start this way unless it listens on
  `127.0.0.1`, `::1` or `localhost`.

Every form on the board must come from the board's own pages (an Origin/Referer check), so other
sites can't post to it.

## Single sign-on

The easy way is **Settings → Sign-in** on the board:

1. In your identity provider, create an application (OAuth2/OpenID Connect, confidential client)
   with the redirect URI shown there: `<board_url>/auth/callback`.
2. Enter its issuer URL, client ID and secret on the board. To let in only one group, enter the
   group, and add `groups` to the scopes if your provider sends groups only when asked.
3. **Test sign-in.** It goes through the provider and reports who you are and which groups it saw,
   without changing anything.
4. **Switch single sign-on on.** You can keep password sign-in on beside it (say, for an account
   you keep in case the provider is down).

Or set it in the environment (`LEDGER_AUTH_MODE=oidc`, `LEDGER_OIDC_ISSUER`,
`LEDGER_OIDC_CLIENT_ID`, `LEDGER_OIDC_CLIENT_SECRET`, optionally `LEDGER_OIDC_GROUP` and
`LEDGER_OIDC_SCOPES`); values set there show read-only on the board.

Good to know:
- **Who signs in:** the username is the ID token's `preferred_username`, else `email`, else `sub`.
- **Without a group, anyone your provider signs in can use the board**, and there's no setup code
  in this mode. Set a group unless the provider only knows you.
- **Groups are matched exactly:** a list claim must contain the group; a string claim is split on
  commas and spaces. A refusal says which claim and group were checked.
- **Signing out** ends the session on the board, not at the provider.

## Behind a reverse proxy

Put Ledger behind your proxy (Caddy, nginx, Traefik) with TLS, and set `board_url` to its https
address. Set `trusted_proxies` to the proxy's address, so Ledger sees each visitor's own address:
sign-in rate limiting counts per address, and otherwise everyone shares the proxy's. Pages can't
be framed by other sites.

## Security notes

- **Tokens are hashed.** API tokens are shown once and stored as SHA-256 hashes; revoke them with
  `ledger token revoke`. Passwords are argon2 hashes. Session cookies are signed.
- **Sensitive-text check.** Everything stored is checked first, in plain code: anything that looks
  like an AWS key, a private key, an API token, a JWT, a 12-digit account number or an ARN is
  refused, and the error names the rule, never the text. Add your own patterns with
  `sensitive_patterns`.
- **References only.** By default a handoff can't carry prose at all, only the ticket, its state
  and a short next step. Standup notes, decisions and questions are the opt-in exceptions
  (`free_text_allowed`).
- **What sessions can't do.** There's no MCP tool to add projects or change a project's client,
  folders, priority, status or rules: those are yours, on the board or the CLI. What sessions
  write is capped per hour.
- **Sign-in.** Local accounts or single sign-on for the board (see above); bind to localhost or put
  it behind TLS. The served hook scripts contain no token.

[Back to the README](../README.md)
