#!/usr/bin/env bash
# answer-startup-gates.sh — auto-answer a worker's benign STARTUP gates.
#
# Usage: answer-startup-gates.sh <session-id> [watch-seconds]
#
# Codex sessions block on interactive startup gates. Unanswered, the app-server
# never starts a thread and the session dies with:
#   "Codex app-server never started a thread (startup timed out: TimeoutError)"
# This is a STARTUP concern, so it must run right after spawn — independent of
# how the caller later waits for DONE (wait-worker.sh, a Monitor, or nothing).
# Learned the hard way: the logic lived only in wait-worker.sh, a
# dispatch waited with Monitor instead, and the worker died on an unanswered gate.
#
# Gates handled:
#   "Hooks need review"  -> Trust all IFF every hook in the user's default
#                           ~/.codex/config.toml already has a [hooks.state]
#                           trust entry there (i.e. replay the user's own prior
#                           decision). Otherwise decline — never trust on their
#                           behalf something they haven't.
#   "Update now (runs..." -> skip until next version.
#
# Only these two. This must NEVER answer a tool-permission prompt: approving
# unseen tool calls on a human's behalf is not ours to do.
#
# Env: OMNIGENT_URL (default http://127.0.0.1:6767); WORKER_AUTO_ANSWER=0 disables.
set -euo pipefail

SESSION_ID="${1:?session-id required}"
WATCH="${2:-120}"
BASE="${OMNIGENT_URL:-http://127.0.0.1:6767}"

[ "${WORKER_AUTO_ANSWER:-1}" = "0" ] && exit 0

worker_sock() {
  curl -sf --max-time 10 "$BASE/v1/sessions/$SESSION_ID?include_items=true" | python3 -c '
import json,sys
d=json.load(sys.stdin)
for it in d.get("items",[]):
    r=it.get("data",{}).get("resource",{})
    if r.get("type")=="terminal":
        print(r["metadata"]["tmux_socket"]); break
' 2>/dev/null || true
}

hooks_verdict() {
  python3 <<'PYEOF'
import tomllib, os, re
p = os.path.expanduser("~/.codex/config.toml")
try:
    with open(p, "rb") as f:
        cfg = tomllib.load(f)
except OSError:
    print("decline"); raise SystemExit
hooks = cfg.get("hooks", {})
state = hooks.get("state", {})
have, ok = False, True
for event, groups in hooks.items():
    if event == "state" or not isinstance(groups, list):
        continue
    snake = re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()
    for i, g in enumerate(groups):
        for j, _ in enumerate(g.get("hooks", [])):
            have = True
            if f"{p}:{snake}:{i}:{j}" not in state:
                ok = False
print("trust" if have and ok else "decline")
PYEOF
}

deadline=$(( $(date +%s) + WATCH ))
while [ "$(date +%s)" -lt "$deadline" ]; do
  sock=$(worker_sock)
  if [ -n "$sock" ]; then
    pane=$(tmux -S "$sock" capture-pane -t main -p 2>/dev/null || true)
    if printf '%s' "$pane" | grep -q "Hooks need review"; then
      if [ "$(hooks_verdict)" = "trust" ]; then
        echo "startup gate: hooks -> Trust all (inheriting trust from default CODEX_HOME)" >&2
        tmux -S "$sock" send-keys -t main 2 Enter
      else
        echo "startup gate: hooks -> continue without trusting (untrusted hook in default home)" >&2
        tmux -S "$sock" send-keys -t main 3 Enter
      fi
      sleep 3; continue
    fi
    if printf '%s' "$pane" | grep -q "Update now (runs"; then
      echo "startup gate: updater -> skip until next version" >&2
      tmux -S "$sock" send-keys -t main 3 Enter
      sleep 3; continue
    fi
  fi
  sleep 3
done
exit 0
