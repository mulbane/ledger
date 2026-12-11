# Security

## Reporting a vulnerability

Please report security problems privately, through GitHub's
[private vulnerability reporting](../../security/advisories/new) for this repository, not in a
public issue. Say what's affected, how to reproduce it, and what someone could do with it. You'll
get an answer within a week.

## Supported versions

Fixes go into the latest release only. Upgrading is described in the README.

## What Ledger does to protect you

See [sign-in and security](docs/authentication.md#security-notes): hashed tokens and passwords,
a one-time setup code instead of a default password, refusal to run without sign-in except on
localhost, and a check that refuses anything that looks like a key or token before it's stored.
