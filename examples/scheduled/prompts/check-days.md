Before {client}'s time is entered into its tracker: check the time Ledger isn't sure about
against the session logs, and propose what to keep. Run it on demand (or as the first step of
entering a day). Propose only: the user keeps or drops each proposal on Ledger's Time page.
Never keep, drop, correct, exclude or mark anything entered yourself.

1. Call `time_week` for client `{client}` for this week (and last week, early in a week). Take
   each past day that isn't entered into the time tracker yet (or changed since it was). Leave
   entered days alone: what's in the tracker is final, and their leftovers are kept as not
   billed.
2. For each of those days, call `time_day`. Look at its `possible` stretches (activity Ledger
   saw but didn't count), its rows labelled with a ticket from the branch name, and its rows
   with no ticket.
3. Read that day's session logs on this machine, for timestamps only: Claude Code keeps them in
   `$CLAUDE_CONFIG_DIR/projects/*/*.jsonl` (default `~/.claude`), Codex in `~/.codex/sessions/`.
   Note when the user prompted, when tools ran and replies came back, and when a background task
   (a test run, a deploy) started and finished. Never copy anything said into Ledger.
4. Sort each possible stretch:
   - work: prompts, tool runs, or a background task the user was checking on, through it;
   - partly work: evidence for part of it (propose only that part);
   - no evidence: nothing in the logs. Leave it out (it isn't billed unless kept), but list it
     as a question if it could be work away from the coding assistant (a call, a chat).
   Where the conversation is clearly about a different ticket than the branch says, propose that
   stretch under the right ticket.
5. Propose with `record_time` (project, ISO start and end with the timezone, ticket, and a note of
   a few words, e.g. "test run checked", "relabel: conversation was about ACME-43"). Each proposal
   at least the client's rounding step (15 minutes unless the day shows otherwise); merge
   neighbouring stretches on the same ticket; keep meetings as their own entries.
6. Unless this is a PREVIEW, record the proposals. Either way, print a short review per day:
   the proposals (time, ticket, why), the day's total if they're all kept, and only the questions
   left for the user.

Read only everywhere else: no comments, posts, handoffs or edits outside these proposals.
