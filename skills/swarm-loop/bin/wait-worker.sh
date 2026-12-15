#!/usr/bin/env bash
# wait-worker.sh — wait for a swarm-loop worker to finish.
#
# Usage: wait-worker.sh <session-id> <done-file> [timeout-seconds]
#
# Success (exit 0): the DONE sentinel file exists.
# Exit 2: session status is "failed" — an unanswered startup gate killed it, or a
#         real crash. See omnigent-notes.md; delete the session and respawn.
# Exit 3: timeout (default 3600s) with no DONE and no failure.
#
# NOTE on long waits: many host harnesses cap a single foreground/background
# command at ~10 min, which will kill a long poll of this script. For waits that
# may exceed that, prefer a Monitor-style watcher on the DONE file plus the
# session status instead of blocking on this script (see SKILL.md).
#
# Startup gates: this script does NOT answer them itself. spawn-worker.sh starts
# bin/answer-startup-gates.sh at spawn time (the correct layer — a startup gate
# must be answered whether or not anyone later runs this waiter). As insurance
# for a standalone/resumed wait, we kick off one more short answerer sweep here.
#
# Env: OMNIGENT_URL (default http://127.0.0.1:6767)
set -euo pipefail

SESSION_ID="${1:?session-id required}"
DONE_FILE="${2:?done-file path required}"
TIMEOUT="${3:-3600}"
BASE="${OMNIGENT_URL:-http://127.0.0.1:6767}"
POLL=15
HERE="$(cd "$(dirname "$0")" && pwd)"

# Insurance sweep for startup gates on a standalone/resumed wait (harmless if the
# spawn-time answerer already handled them). Detached; self-limits to 90s.
[ -x "$HERE/answer-startup-gates.sh" ] && \
  nohup "$HERE/answer-startup-gates.sh" "$SESSION_ID" 90 >/dev/null 2>&1 &

start=$(date +%s)
while :; do
  if [ -f "$DONE_FILE" ]; then
    echo "done: $DONE_FILE"
    exit 0
  fi

  STATUS=$(curl -sf --max-time 10 "$BASE/v1/sessions/$SESSION_ID" | \
    python3 -c 'import json,sys; print(json.load(sys.stdin).get("status",""))' 2>/dev/null || echo "")
  if [ "$STATUS" = "failed" ]; then
    echo "worker session $SESSION_ID FAILED (status=failed)." >&2
    echo "Usually an unanswered codex startup gate (the app-server never started a" >&2
    echo "thread). answer-startup-gates.sh handles the known ones; if it recurs," >&2
    echo "check the worker's TUI pane for an unexpected gate. Delete + respawn." >&2
    exit 2
  fi

  now=$(date +%s)
  if [ $((now - start)) -ge "$TIMEOUT" ]; then
    echo "timeout after ${TIMEOUT}s waiting for $DONE_FILE (session $SESSION_ID, status: ${STATUS:-unknown})" >&2
    exit 3
  fi
  sleep "$POLL"
done
