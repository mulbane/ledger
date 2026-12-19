# AI usage: tokens and what they cost

Ledger counts the tokens your sessions use and puts them with the same client, project and ticket
as their time. **AI usage** in the sidebar (`/tokens`) shows any range of days, per project and per
model, two ways. The Week page shows it beside each client's and project's hours, and a day
or a week links to its own usage.

- **At API prices:** what it would cost on the API, from a table of per-million prices.
- **Your cost:** what you pay for your subscription each month, split across everything you did
  that month in proportion to its API-price cost. On a subscription, this is what a client or
  project actually costs you.

Download it as CSV from the same page, or ask a session ("what did the billing work cost me last
month?"): the `token_use` tool gives the same figures.

## Where the counts come from

Every reply in Claude Code and Codex records how many tokens it used. The importer that already
reads session transcripts for your time also reads those counts and sends Ledger, per reply:
the model, the counts (input, cache writes, cache reads, output), whether it ran in fast mode,
the folder and branch, and the reply's id. Never anything said.

- It runs after every reply (the time hook starts it), so counts arrive as you work.
- **Subagents count too**, with the session that started them.
- **Nothing counts twice.** A reply is recorded once by its id: Claude Code writes a reply's
  counts on several lines, and a resumed session repeats earlier replies; Codex keeps running
  totals, so Ledger records the change between readings.
- A folder that belongs to no project yet shows as "not matched". Assign it on the Time page (or
  add it to a project) and its tokens move with its time.
- [Automated sessions](time-tracking.md#automated-sessions), run as that page says, aren't counted either.

**Already connected before 0.3.8?** Run the Connect command again on each machine (Settings →
Connect), so the importer there knows to send counts. Then bring in past sessions:

```sh
python3 ~/.claude/hooks/ledger-import.py      # Claude Code
python3 ~/.codex/hooks/ledger-import.py       # Codex
```

Token counts from any time are taken (time is limited to `backfill_days`), so this reads every
transcript still on the machine. Claude Code deletes transcripts after 30 days unless you've
changed `cleanupPeriodDays`. With more than one Claude Code config, run it once per config with
`CLAUDE_CONFIG_DIR` set.

## Prices

**⚙ prices** on the AI usage page. Ledger starts with the published Claude API prices (as of
Dec 17, 2026), in USD per million tokens, one model per line:

```
claude-opus-5-5: 4, 5, 8, 0.2, 20 | fast x2
claude-haiku-5-5: 0.1, 0.125, 0.2, 0.01, 0.5 | over 100000: 0.5, 0.625, 1, 0.05, 2.5
```

The five prices are input, 5-minute cache write, 1-hour cache write, cache read and output.
`fast x2` is fast mode's multiplier, on every rate. `over 100000: …` are the rates for a request
whose prompt (all input, cached or not) is over that many tokens. A model id matches the longest
line it starts with, so `claude-opus-5-20260101` uses `claude-opus-5`.

Add a line for any model Ledger has no price for (a Codex model, for one): until you do, its
tokens are counted but left out of the dollar figures, and the page says which. Prices are
applied when you look, so a change applies to the past too. Saving the box empty goes back to
the published prices.

## Your subscription

**⚙ subscription** on the AI usage page. What you pay per month, in USD, from a month on:

```
2026-11: 200
2027-02: 100
```

Add a line when it changes; with more than one subscription, use their sum. Each month's amount is
split over everything that month (every client, and folders no project claims), so a client's
share is the same whichever range of days you look at. Usage over a plan's limits that you pay
for separately isn't included: add it to that month's amount.

[Back to the README](../README.md)
