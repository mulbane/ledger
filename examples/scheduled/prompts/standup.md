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
3. Write. First call `time_day` (client `{client}`) for each day the notes cover: where the time
   went (tickets, meetings, reviews, anything that wasn't a ticket) is what the summary is built
   from, with the moves and updates from `standup`.

   The spoken part says what the day was about **overall**, the way you'd explain it to the
   team: the one or two things that took the day, why, and where they ended up. Group tickets by
   what they were for; never walk through them one by one. Include what wasn't a ticket when it
   took real time (an incident, reviewing someone's pull request, a long meeting).
   - **Yesterday** (or "Since ..." for a weekly standup): 2 to 3 sentences. Lead with what most
     of the time went to, in bold, then what came of it. For example: "**Most of yesterday went
     to the checkout outage.** Refreshing the page charged some customers twice; the fix is live
     and refunds went out. The rest went to getting the webhook retries ready for review."
   - **Today**: 1 to 2 sentences, the main thing first, in bold.
   - **Blockers**: what you need from someone, one short sentence each (a role, not a name), or
     "None."
   - **Notes for questions**: not spoken; what to glance at if someone asks about the update. One
     entry per ticket or pull request that came up: its number and title, where it stands,
     what's left, what it waits on, and a one-line answer to the question most likely to come
     up (why this approach, the risk, when it lands, who's affected). Then the time split, what
     reviewers asked and how it was answered, and open questions with who they're for.
   The spoken part takes under a minute to say. No ticket ids in it unless that's the clearest
   way to say it. No people's names, hostnames, account IDs or secrets.
4. Save with `save_standup` (client `{client}`, today's date), unless this is a PREVIEW.
5. Change nothing else, anywhere: no comments, posts, handoffs or edits.

Finish by printing the notes as saved (or as they would be).
