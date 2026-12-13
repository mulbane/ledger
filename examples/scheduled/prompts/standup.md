Write today's standup notes for {client} and save them in Ledger. This runs on a schedule, before
the standup: save without waiting for approval (the user reads them on Ledger's Today page, and
can ask a session to change them).

The notes are spoken at the meeting, so what's said out loud must take 20 to 30 seconds.

1. Call `standup` with client `{client}`. It returns the span it covers (the last working day,
   or everything since the last meeting for a weekly one), what really moved and each change's
   one-line update, what's in progress, what's blocked, open questions, decisions not yet
   posted, the previous notes, and `todays_notes` (anything already saved today).
2. If you can read the issue tracker or the code host (pull requests and their reviews), check
   the tickets that moved, are in progress or blocked for anything the updates miss. Read only.
3. Write:
   - Wins: at most 2 lines, the biggest first.
   - Yesterday (or "Since ..." for a weekly standup): at most 2 lines, only what isn't a win.
   - Today: at most 2 lines.
   - Blockers: at most 2 lines, each with what it waits on (a role, not a name), or "None."
   - Details: short facts for questions, not spoken (ticket and pull request numbers, figures).
   Each spoken line is one plain sentence of at most 15 words. Say each thing once. No ticket
   ids or numbers in the spoken lines. No people's names, hostnames, account IDs or secrets.
4. Save with `save_standup` (client `{client}`, today's date), unless this is a PREVIEW.
5. Change nothing else, anywhere: no comments, posts, handoffs or edits.

Finish by printing the notes as saved (or as they would be).
