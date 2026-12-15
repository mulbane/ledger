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
   - Wins: at most 3 lines, the biggest first.
   - Yesterday (or "Since ..." for a weekly standup): at most 3 lines, only what isn't a win.
   - Today: at most 3 lines.
   - Blockers: at most 2 lines, each with what it waits on (a role, not a name), or "None."
   - Details: short facts for questions, not spoken (pull request numbers, figures, what a
     reviewer asked and how it was answered).

   Every spoken line has two parts: the concrete action or result, in bold, then one short
   clause saying what it is or why it matters, so someone hearing it cold understands it. Not a
   bare label, not a paragraph. For example:
   - **Ship the ACME-42 fix for double charges.** Refreshing the checkout page billed people twice.
   - **Retry failed webhooks with a back-off.** So a partner's outage doesn't lose orders.
   - **Ask the data team about the old export.** Two reports still read it, and it's due to go.

   A ticket id goes in a spoken line only when that ticket is the thing being done, as in the
   first example. Say each thing once. No people's names, hostnames, account IDs or secrets.
4. Save with `save_standup` (client `{client}`, today's date), unless this is a PREVIEW.
5. Change nothing else, anywhere: no comments, posts, handoffs or edits.

Finish by printing the notes as saved (or as they would be).
