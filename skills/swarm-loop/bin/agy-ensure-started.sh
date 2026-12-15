#!/usr/bin/env bash
# agy-ensure-started.sh <session-id> [timeout-s=120]
#
# Safety net for antigravity-native-ui dispatch (swarm item 019, 2026-11-16).
# The real fix is patch-omnigent-agy-wrap.sh; this covers the case where that
# patch was silently reverted (omnigent upgrade) or agy's composer changes again.
#
# It acts ONLY after omnigent itself gave up delivering the turn, i.e. the
# session's last task error says "Could not deliver the turn to the agy TUI"
# (the bridge typed the message but never pressed Enter). Then, if the agy
# composer still holds a draft and agy is idle, it presses Enter ONCE and checks
# that a turn started ("esc to cancel" footer). The agy transcript forwarder
# mirrors the turn into the session as usual, so the worker runs normally;
# the session's earlier "failed" status is cosmetic.
#
# Exit: 0 = turn started (by omnigent, or rescued); 2 = rescued Enter sent but
# no running turn seen; 3 = never started within timeout; 4 = bridge dir/tmux
# not found. Logs to stderr.
set -uo pipefail
S="${1:?session id}"; TIMEOUT="${2:-120}"
BASE="${OMNIGENT_URL:-http://127.0.0.1:6767}"
log() { echo "[agy-ensure-started $S] $*" >&2; }

pane() { tmux -S "$SOCK" capture-pane -p -t "$TARGET" 2>/dev/null; }
# composer region = rows between the last two horizontal rules
composer() {
  pane | python3 -c '
import sys
lines=sys.stdin.read().splitlines()
seps=[i for i,l in enumerate(lines) if l.strip().count("─")>=8 and set(l.strip())<=set("─━╭╮╰╯┌┐└┘│ ")]
if len(seps)>=2: print("\n".join(lines[seps[-2]+1:seps[-1]]))'
}
draft_present() { composer | sed -E 's/^[[:space:]]*>?[[:space:]]*//' | grep -q '[^[:space:]]'; }
running() { pane | grep -q 'esc to cancel'; }
delivery_failed() {
  curl -s --max-time 10 "$BASE/v1/sessions/$S?include_items=true" | python3 -c '
import json,sys
d=json.load(sys.stdin)
blob=json.dumps(d.get("items",[])[-5:])+json.dumps(d.get("last_task_error") or "")
sys.exit(0 if "Could not deliver the turn to the agy TUI" in blob else 1)' 2>/dev/null
}

DEADLINE=$(( $(date +%s) + TIMEOUT ))
D=""; while [ -z "$D" ] && [ "$(date +%s)" -lt "$DEADLINE" ]; do
  D=$(grep -l "\"$S\"" "$HOME"/.omnigent/antigravity-native/*/state.json 2>/dev/null | head -1 || true)
  [ -n "$D" ] && [ -f "$(dirname "$D")/tmux.json" ] && break; D=""; sleep 2
done
[ -n "$D" ] || { log "bridge dir with tmux.json not found"; exit 4; }
D=$(dirname "$D")
SOCK=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["socket_path"])' "$D/tmux.json")
TARGET=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["tmux_target"])' "$D/tmux.json")

RESCUED=0
while [ "$(date +%s)" -lt "$DEADLINE" ]; do
  if running; then log "turn running"; exit 0; fi
  # a finished quick turn leaves an empty idle composer and a transcript
  if [ "$RESCUED" = 0 ] && ! draft_present && pane | grep -q '^● '; then log "turn already ran"; exit 0; fi
  if [ "$RESCUED" = 0 ] && delivery_failed && draft_present; then
    log "omnigent gave up delivering (draft typed, no Enter) — pressing Enter once"
    tmux -S "$SOCK" send-keys -t "$TARGET" Enter
    RESCUED=1
  fi
  sleep 2
done
[ "$RESCUED" = 1 ] && { log "Enter sent but no running turn seen"; exit 2; }
log "turn never started within ${TIMEOUT}s"; exit 3
