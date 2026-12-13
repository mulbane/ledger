# Scheduled sessions: standups, and checking time before it's entered

Some jobs need judgement: writing a standup you can say in 30 seconds, or deciding whether an
hour Ledger wasn't sure about was really work. Ledger itself never calls a model. A scheduled
session does: the coding assistant you already use, signed in the way you already sign in
(a Claude or ChatGPT subscription, or an API key), run on a schedule with Ledger's MCP server.
That's each vendor's own CLI with your own login, the supported way to use a subscription;
Ledger never sees or holds the login.

What's here, in [`examples/scheduled/`](../examples/scheduled/):

- [`run-session.sh`](../examples/scheduled/run-session.sh): runs a prompt with `claude -p` or
  `codex exec`, keeps the run out of your time (`LEDGER_NO_ACTIVITY=1`, no saved transcript),
  logs each run, and says so when the login has expired instead of failing quietly.
- [`prompts/standup.md`](../examples/scheduled/prompts/standup.md): writes and saves the morning's
  standup notes, short enough to say.
- [`prompts/check-days.md`](../examples/scheduled/prompts/check-days.md): checks the time Ledger
  wasn't sure about on days not yet entered against your session logs, and **proposes** what to
  keep. Nothing counts until you keep it on the Time page. It's the first step of entering a day
  (see [entering time](time-tracking.md#entering-time-into-your-tracker)), so it usually runs
  then, not on a schedule of its own; run it on demand when you want a look first.

## Set it up

1. **Sign in to the assistant on the machine that runs it:** run `claude` (or `codex`) once and
   sign in. The session logs that checking time reads are on that machine too.
2. **Connect it to Ledger** as in [connecting](connecting.md), so it has Ledger's MCP server.
3. **Copy the examples** somewhere of your own (prompts can be edited: your client's name, your
   rules for entries, extra things to check), and try one in preview mode, which changes nothing:
   ```sh
   LEDGER_PREVIEW=1 LEDGER_CLIENT="Acme Robotics" ./run-session.sh prompts/check-days.md
   ```
   Read the log it names (`~/.local/state/ledger-sessions/` by default).
4. **Schedule it.** Any scheduler works; use the full path to the script.

   cron (Linux or macOS), weekday standups at 9:30:
   ```cron
   30 9 * * 1-5  LEDGER_CLIENT="Acme Robotics" /home/you/ledger-sessions/run-session.sh /home/you/ledger-sessions/prompts/standup.md
   ```
   launchd (macOS), `~/Library/LaunchAgents/com.example.ledger-standup.plist`, loaded with
   `launchctl bootstrap gui/$(id -u) <that file>`; unlike cron it also runs a missed time once the
   Mac wakes:
   ```xml
   <?xml version="1.0" encoding="UTF-8"?>
   <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
   <plist version="1.0"><dict>
     <key>Label</key><string>com.example.ledger-standup</string>
     <key>ProgramArguments</key><array>
       <string>/bin/bash</string>
       <string>/Users/you/ledger-sessions/run-session.sh</string>
       <string>/Users/you/ledger-sessions/prompts/standup.md</string>
     </array>
     <key>EnvironmentVariables</key><dict>
       <key>LEDGER_CLIENT</key><string>Acme Robotics</string>
       <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/Users/you/.local/bin</string>
     </dict>
     <key>StartCalendarInterval</key><array>
       <dict><key>Weekday</key><integer>1</integer><key>Hour</key><integer>9</integer><key>Minute</key><integer>30</integer></dict>
       <dict><key>Weekday</key><integer>2</integer><key>Hour</key><integer>9</integer><key>Minute</key><integer>30</integer></dict>
       <dict><key>Weekday</key><integer>3</integer><key>Hour</key><integer>9</integer><key>Minute</key><integer>30</integer></dict>
       <dict><key>Weekday</key><integer>4</integer><key>Hour</key><integer>9</integer><key>Minute</key><integer>30</integer></dict>
       <dict><key>Weekday</key><integer>5</integer><key>Hour</key><integer>9</integer><key>Minute</key><integer>30</integer></dict>
     </array>
   </dict></plist>
   ```
   systemd (Linux), a user timer: `~/.config/systemd/user/ledger-standup.service`
   ```ini
   [Service]
   Type=oneshot
   Environment=LEDGER_CLIENT=Acme Robotics
   ExecStart=%h/ledger-sessions/run-session.sh %h/ledger-sessions/prompts/standup.md
   ```
   and `~/.config/systemd/user/ledger-standup.timer`, enabled with
   `systemctl --user enable --now ledger-standup.timer`:
   ```ini
   [Timer]
   OnCalendar=Mon..Fri 09:30
   Persistent=true

   [Install]
   WantedBy=timers.target
   ```

## Which assistant

`LEDGER_RUNNER=claude` (the default) runs `claude -p`; `LEDGER_RUNNER=codex` runs `codex exec`.
For Claude Code, the run may use only the tools in `LEDGER_ALLOWED_TOOLS` (Ledger's, and reading
files, by default), since nobody is there to approve one; add `"Bash(gh pr view:*)"` and the like
for a prompt that reads pull requests. Codex runs with a read-only sandbox.

## When the login expires

A subscription login lasts a long time, but not forever. When a run finds the assistant signed
out, it writes that to its log, runs `LEDGER_NOTIFY` if you set one (e.g.
`'notify-send Ledger "$1"'` on Linux, or an `osascript` notification on macOS), and exits with
status 2. Run `claude` (or `codex`) once and sign in again. With cron, a non-zero exit also
mails you if cron mail is set up.

## Good to know

- The run isn't counted as your time: `LEDGER_NO_ACTIVITY=1` switches Ledger's hooks off for it,
  and Claude Code runs keep no transcript (Codex runs are `--ephemeral`).
- Checking days only proposes (`record_time`). Proposals show on Today ("time entries to keep
  or drop") and on the Time page, with the run's reason in each note.
- A prompt is plain text: change it to fit how you work (entry length, meetings, what counts).

[Back to the README](../README.md)
