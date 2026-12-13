#!/bin/bash
# Run a scheduled session (a standup, a check of uncertain time) with the coding assistant you're
# signed in to: Claude Code (`claude -p`) or Codex (`codex exec`). It uses that CLI's own login,
# a subscription or an API key, and Ledger's MCP server as you've already set it up for it.
#
#   run-session.sh PROMPT_FILE [WORKDIR]
#
# Settings (environment):
#   LEDGER_RUNNER    claude (default) or codex
#   LEDGER_CLIENT    the client the prompt is about (filled in for {client})
#   LEDGER_LOG_DIR   where each run's output goes (default ~/.local/state/ledger-sessions)
#   LEDGER_NOTIFY    a command run with a one-line message when a run fails, e.g.
#                    'osascript -e "display notification \"$1\" with title \"Ledger\""'
#                    or 'notify-send Ledger "$1"'
#   LEDGER_PREVIEW=1 tell the session to change nothing and only show what it would do
#   LEDGER_RUNNER_ARGS  extra options for the CLI, e.g. "--mcp-config ledger.json" for Claude
#                    Code or "-c model=..." for Codex
#   LEDGER_ALLOWED_TOOLS  Claude Code: the tools it may use without asking (default: Ledger's
#                    tools and reading files); add e.g. "Bash(gh pr view:*)" to read pull requests
set -u
prompt_file=${1:?usage: run-session.sh PROMPT_FILE [WORKDIR]}
workdir=${2:-$HOME}
runner=${LEDGER_RUNNER:-claude}
log_dir=${LEDGER_LOG_DIR:-$HOME/.local/state/ledger-sessions}
mkdir -p "$log_dir"
log="$log_dir/$(basename "$prompt_file" .md)-$(date +%Y%m%d-%H%M).log"

# A scheduled session isn't your work time: Ledger's activity hook records nothing for it.
export LEDGER_NO_ACTIVITY=1

today=$(date +%F)
preview=""
[ -n "${LEDGER_PREVIEW:-}" ] && preview=" This is a PREVIEW: change nothing in Ledger, only show what you would do."
prompt="Today is $today.$preview

$(sed "s/{client}/${LEDGER_CLIENT:-}/g" "$prompt_file")"

notify() {
  echo "$1" >>"$log"
  [ -n "${LEDGER_NOTIFY:-}" ] && bash -c "$LEDGER_NOTIFY" _ "$1" >/dev/null 2>&1
}

cd "$workdir" || { notify "Ledger session: no folder $workdir"; exit 1; }
case "$runner" in
  claude)
    # --no-session-persistence: no transcript, so Ledger's history importer never counts it.
    # Nobody is there to approve a tool, so name the ones it may use (an MCP server's name
    # allows all its tools, e.g. "mcp__ledger").
    read -r -a allowed <<<"${LEDGER_ALLOWED_TOOLS:-mcp__ledger Read Grep Glob}"
    read -r -a extra <<<"${LEDGER_RUNNER_ARGS:-}"
    claude -p --no-session-persistence --max-turns 80 --allowedTools "${allowed[@]}" \
      ${extra[@]+"${extra[@]}"} -- "$prompt" </dev/null >"$log" 2>&1 ;;
  codex)
    read -r -a extra <<<"${LEDGER_RUNNER_ARGS:-}"
    codex exec --ephemeral --skip-git-repo-check --sandbox read-only ${extra[@]+"${extra[@]}"} \
      "$prompt" </dev/null >"$log" 2>&1 ;;
  *)
    notify "Ledger session: LEDGER_RUNNER must be claude or codex"; exit 1 ;;
esac
status=$?
# A login that has expired or been signed out: say so, rather than fail quietly.
if grep -qiE "please run /login|not logged in|log ?in again|oauth token (has )?expired|invalid api key|unauthori[sz]ed|401" "$log"; then
  notify "Ledger session $(basename "$prompt_file"): $runner isn't signed in. Run '$runner' and sign in again."
  exit 2
fi
[ $status -ne 0 ] && notify "Ledger session $(basename "$prompt_file") failed (exit $status). See $log"
exit $status
