#!/usr/bin/env bash
# spawn-worker.sh — dispatch a swarm-loop worker as an omnigent child session.
#
# Usage: spawn-worker.sh <agent-name> <model> <briefing-file> [title]
#   agent-name     omnigent agent, e.g. claude-native-ui, codex-native-ui,
#                  antigravity-native-ui (model e.g. gemini-4-hydrogen-high, an id from `agy models`; see omnigent-notes.md "Antigravity")
#   model          explicit model_override (e.g. gpt-6-luna); null/default refused
#   briefing-file  rendered WORKER.md briefing to send as the first message
#   title          optional session title (default: swarm-loop worker)
#
# Env: OMNIGENT_URL (default http://127.0.0.1:6767)
#      OMNIGENT_PARENT_SESSION (session id; else auto-detected from server log)
#      OMNIGENT_HOST_ID (override the auto-picked runner host)
#      WORKSPACE (default $PWD)
#      WORKER_PERMISSION_MODE (claude harness only; default acceptEdits.
#        acceptEdits = auto-accept file edits, Bash still prompts;
#        bypassPermissions = no prompts at all; "-" = harness default.
#        Project-settings allowlists do NOT reach omnigent claude workers —
#        this launch arg is the reliable lever; see omnigent-notes.md.)
#
# Prints the new session id on stdout (bare 32-hex OR conv_-prefixed — both
# forms are real; do not assume a prefix). Exits non-zero on failure, and only
# ever prints a session that has an assigned runner. Exit 5 = created without a
# runner (see the host_id trap in omnigent-notes.md); exit 4 = codex model mismatch.
set -euo pipefail

AGENT_NAME="${1:?agent-name required}"
MODEL="${2:?explicit model required}"
BRIEFING_FILE="${3:?briefing-file required}"
TITLE="${4:-swarm-loop worker}"
BASE="${OMNIGENT_URL:-http://127.0.0.1:6767}"
WORKSPACE="${WORKSPACE:-$PWD}"

# The live latch is evaluated before any network call or session creation.
SHARED="${SWARM_SHARED_ROOT:-$HOME/agent-skills/_shared}"
case "$SHARED" in /*) ;; *) echo 'SWARM_SHARED_ROOT must be absolute' >&2; exit 3 ;; esac
[ "$MODEL" != "-" ] || { echo 'DENY null model: pass an explicit model' >&2; exit 3; }
python3 "$SHARED/bin/swarmctl" guard check "$MODEL" >&2 || exit 3

[ -s "$BRIEFING_FILE" ] || { echo "briefing file missing/empty: $BRIEFING_FILE" >&2; exit 1; }

# --- helper: curl a JSON endpoint, surface HTTP code + response body on
# --- failure instead of letting a silent `curl -sf` empty-string flow into
# --- `python3 -c json.load(...)` and die as an unreadable JSONDecodeError.
# --- Prints the response body to stdout on 2xx; prints "HTTP <code>" plus
# --- the body to stderr and returns 1 otherwise. Network-level curl failures
# --- (connection refused, timeout) are reported too.
http_json() {
  local out status body rc
  out=$(curl -s --max-time 15 -w '\n%{http_code}' "$@" 2>&1) && rc=0 || rc=$?
  status="${out##*$'\n'}"
  body="${out%$'\n'"$status"}"
  if [ "$rc" != 0 ] || [ "$status" = "000" ]; then
    echo "curl could not reach the server (exit $rc, HTTP $status)." >&2
    echo "  request: $*" >&2
    echo "  is omnigent running at $BASE ? (curl $BASE/v1/hosts)" >&2
    [ -n "$body" ] && echo "  curl said: $body" >&2
    return 1
  fi
  case "$status" in
    2??) printf '%s' "$body" ;;
    *)
      echo "HTTP $status" >&2
      echo "$body" >&2
      return 1
      ;;
  esac
}

# NOTE: do NOT try to pre-validate the model id against
# `[tui.model_availability_nux]` in ~/.codex/config.toml. That table is a NUX
# badge COUNTER ("show the new-model chip N more times"), not an availability
# allowlist — gpt-5.4 is absent from it and works fine. A check built on it
# rejects valid models. (Tried and reverted 2026-07-14.)

# --- resolve agent id by name ---
AGENTS_JSON=$(http_json --max-time 10 "$BASE/v1/agents") || exit 1
AGENT_ID=$(printf '%s' "$AGENTS_JSON" | python3 -c '
import json,sys
name=sys.argv[1]
for a in json.load(sys.stdin)["data"]:
    if a["name"]==name:
        print(a["id"]); break
else:
    sys.exit(f"no omnigent agent named {name!r}")
' "$AGENT_NAME")

# --- resolve parent session (own conversation) ---
# NOTE: session ids are NOT always `conv_`-prefixed — real ids observed from
# GET /v1/sessions are also bare 32-char hex with no prefix. Match on the URL
# path segment itself rather than assuming a `conv_` prefix (see
# omnigent-notes.md, 2026-07-25).
PARENT="${OMNIGENT_PARENT_SESSION:-}"
if [ -z "$PARENT" ]; then
  # The server has used TWO log filename schemes: the older
  # `local-server-<slug>.log` and the current `server-<YYYYMMDD>-<HHMMSS>-<pid>.log`.
  # Globbing only the old one reads a long-dead log (on this machine the newest
  # local-server-*.log ended with "Shutting down" days before the live server
  # started), which can only ever yield a STALE parent id — which then feeds the
  # bogus-parent trap below. Glob both and take the most recently modified.
  LOG=$(ls -t "$HOME"/.omnigent/logs/server/local-server-*.log \
                "$HOME"/.omnigent/logs/server/server-*.log 2>/dev/null | head -1 || true)
  if [ -n "$LOG" ]; then
    # Scan only the tail: the live log grows to hundreds of MB and we only ever
    # want the most recent match anyway.
    PARENT=$(tail -c 4000000 "$LOG" | grep -oE 'POST /v1/sessions/[A-Za-z0-9_]+/events' | tail -1 | \
      sed -E 's#^POST /v1/sessions/##; s#/events$##' || true)
  fi
fi
# Validate the detected/supplied parent before using it: a bogus id (whether
# from a stale log line or an operator-supplied OMNIGENT_PARENT_SESSION) makes
# session creation fail with a 4xx that surfaces only as a confusing
# JSONDecodeError three steps downstream (see omnigent-notes.md, 2026-07-25).
# Parent linkage is cosmetic — it must never be able to block a dispatch.
if [ -n "$PARENT" ]; then
  PARENT_HTTP=$(curl -s --max-time 10 -o /dev/null -w '%{http_code}' "$BASE/v1/sessions/$PARENT" || echo 000)
  if [ "$PARENT_HTTP" != "200" ]; then
    echo "warn: parent session '$PARENT' not found (HTTP $PARENT_HTTP); spawning top-level" >&2
    PARENT=""
  fi
fi
if [ -z "$PARENT" ]; then
  echo "warn: no parent session found (set OMNIGENT_PARENT_SESSION); spawning top-level" >&2
fi

# --- resolve the runner host (MANDATORY) ---
# `host_id` is NOT optional even though omitting it looks harmless: the server
# happily returns HTTP 201 for a hostless create, but assigns NO RUNNER
# (runner_id null, host_id null, log line "Relay: skipping for session=<id>
# (runner_client=False, runner_id=None)"). The session then dies with an error
# item `code: runner_failed_to_start`, and because the briefing POST is still
# accepted with HTTP 202 the whole failure is INDISTINGUISHABLE from a healthy
# slow worker — you find out 30 minutes later. See omnigent-notes.md 2026-07-25.
HOST_ID="${OMNIGENT_HOST_ID:-}"
if [ -z "$HOST_ID" ]; then
  HOSTS_JSON=$(http_json --max-time 10 "$BASE/v1/hosts") || {
    echo "could not list omnigent hosts; cannot pick a runner host" >&2
    exit 1
  }
  HOST_ID=$(printf '%s' "$HOSTS_JSON" | python3 -c '
import json,sys
agent=sys.argv[1]
# harness names this server exposes in configured_harnesses, per agent family
if agent.startswith("codex"):
    want=["codex-native","native-codex","codex"]
elif agent.startswith("claude"):
    want=["native-claude","claude-native","claude"]
elif agent.startswith("antigravity"):
    want=["antigravity-native","native-antigravity","agy-native","agy"]
else:
    want=[]
doc=json.load(sys.stdin)
hosts=doc.get("hosts") or doc.get("data") or []
online=[h for h in hosts if h.get("status")=="online"]
if not online:
    sys.exit("no ONLINE omnigent host: a session created without host_id gets no "
             "runner and dies with runner_failed_to_start. Start the host runner "
             "(or set OMNIGENT_HOST_ID) and retry.")
for h in online:
    hs=h.get("configured_harnesses") or {}
    if any(hs.get(w) for w in want):
        print(h["host_id"]); break
else:
    print(online[0]["host_id"])
' "$AGENT_NAME") || exit 1
fi
[ -n "$HOST_ID" ] || { echo "no usable omnigent host_id resolved" >&2; exit 1; }

# --- create session (launch args must be present AT creation: the runner
# --- auto-launches the terminal immediately, before any PATCH can land) ---
PERM_MODE="${WORKER_PERMISSION_MODE:-acceptEdits}"
CREATE_BODY=$(python3 - "$AGENT_ID" "$PARENT" "$TITLE" "$WORKSPACE" "$AGENT_NAME" "$PERM_MODE" "$MODEL" "$HOST_ID" <<'EOF'
import json,sys
agent_id,parent,title,ws,agent_name,perm,model,host_id=sys.argv[1:9]
# host_id is required for a runner to be assigned — see the comment above.
body={"agent_id":agent_id,"title":title,"workspace":ws,"host_id":host_id}
if parent: body["parent_session_id"]=parent
# model_override MUST be set at CREATION, not PATCHed after: the runner fetches
# launch config immediately and (for codex) pins the model into the per-session
# config.toml at app-server start. A later PATCH only rewrites the mirrored
# field, so the API reports a model the worker is not running.
if model!="-": body["model_override"]=model
# NOTE: a `reasoning_effort` POST field only sets the API MIRROR for codex (same
# lying-mirror trap as model_override) — it does NOT change what codex runs. Codex
# effort comes from `model_reasoning_effort` in the session's pinned config.toml,
# copied from the user's ~/.codex/config.toml. To actually change it, change that
# (verify via the TUI footer, the ground truth — the API field and the mirror lie).
if agent_name.startswith("claude") and perm!="-":
    body["terminal_launch_args"]=["--permission-mode",perm]
# (codex: startup gates like "Hooks need review" cannot be suppressed via
# launch args — hook trust is keyed to the per-session CODEX_HOME config
# path. wait-worker.sh auto-answers them instead; see omnigent-notes.md.)
print(json.dumps(body))
EOF
)
CREATE_RESP=$(http_json -X POST "$BASE/v1/sessions" -H 'Content-Type: application/json' -d "$CREATE_BODY") || {
  echo "session creation failed" >&2
  exit 1
}
SESSION_ID=$(printf '%s' "$CREATE_RESP" | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
[ -n "$SESSION_ID" ] || { echo "session creation failed (no id in response): $CREATE_RESP" >&2; exit 1; }

# --- ASSERT a runner was actually assigned ---
# A session with runner_id null is worthless: nothing will ever execute the
# briefing, yet every HTTP call keeps returning success. Never hand such a
# session back to a caller that will then wait 30 minutes on it.
RUNNER_ID=$(printf '%s' "$CREATE_RESP" | python3 -c '
import json,sys
d=json.load(sys.stdin)
print(d.get("runner_id") or "")')
if [ -z "$RUNNER_ID" ]; then
  echo "FATAL: session $SESSION_ID was created with NO RUNNER (runner_id null)." >&2
  echo "This is the hostless-create trap: the create POST returned 2xx but the" >&2
  echo "server assigned no runner, so the briefing would be accepted (HTTP 202)" >&2
  echo "and never executed — looking exactly like a slow worker. host_id sent" >&2
  echo "was '$HOST_ID'. Check GET $BASE/v1/hosts for an online host." >&2
  echo "Deleting the doomed session rather than returning it." >&2
  curl -s --max-time 10 -X DELETE "$BASE/v1/sessions/$SESSION_ID" >/dev/null 2>&1 || true
  exit 5
fi

# --- verify the model the worker is ACTUALLY running (codex) ---
# Do NOT trust GET /v1/sessions' model_override: it is a MIRROR of the per-session
# config.toml, and a PATCH overwrites the mirror, so the API will happily report a
# model the worker never ran (2026-07-14: asked for luna, API said luna, codex ran
# gpt-5.4 from the user's config default — caught only by a human reading the TUI
# footer). Ground truth is the `model =` line omnigent pins into the session's
# private CODEX_HOME, which is what codex boots with.
if [ "$MODEL" != "-" ] && [ "${WORKER_VERIFY_MODEL:-1}" != "0" ] && \
   printf '%s' "$AGENT_NAME" | grep -q '^codex'; then
  # bridge dir is deterministic: sha256(session_id)[:32] (verified 2026-07-14)
  BRIDGE=$(python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest()[:32])' "$SESSION_ID")
  CFG="$HOME/.omnigent/codex-native/$BRIDGE/codex-home/config.toml"
  PINNED=""
  for _ in $(seq 1 15); do
    sleep 2
    [ -f "$CFG" ] && PINNED=$(grep -m1 '^model = ' "$CFG" | cut -d'"' -f2)
    [ -n "$PINNED" ] && break
  done
  if [ -n "$PINNED" ] && [ "$PINNED" != "$MODEL" ]; then
    echo "MODEL MISMATCH: asked for '$MODEL' but codex boots with '$PINNED'." >&2
    echo "The model id is probably unavailable on this account. Check" >&2
    echo "[tui.model_availability_nux] in ~/.codex/config.toml. Deleting session" >&2
    echo "$SESSION_ID rather than silently running a slice on the wrong model." >&2
    curl -sf --max-time 10 -X DELETE "$BASE/v1/sessions/$SESSION_ID" >/dev/null 2>&1 || true
    exit 4
  fi
  [ -z "$PINNED" ] && echo "warn: could not confirm codex model; check the TUI footer." >&2
fi

# --- answer benign STARTUP gates in the background ---
# Must happen at spawn time, not in the waiter: an unanswered codex gate kills the
# session ("app-server never started a thread"), and the caller may wait with
# something other than wait-worker.sh. Detached so spawn still returns promptly.
if printf '%s' "$AGENT_NAME" | grep -q '^codex'; then
  nohup "$(dirname "$0")/answer-startup-gates.sh" "$SESSION_ID" 150 \
    >/dev/null 2>&1 &
fi

# --- send the briefing as the first turn ---
# NOTE: the event payload MUST use the nested `data` shape below —
# {"type":"message","data":{"role":"user","content":[{"type":"input_text","text":...}]}} —
# a flat {"type":"message","role":...,"content":...} is REJECTED with HTTP 400
# (pydantic validation error; see omnigent-notes.md, 2026-07-25).
BRIEFING_BODY=$(python3 - "$BRIEFING_FILE" <<'EOF'
import json,sys
text=open(sys.argv[1]).read()
print(json.dumps({"type":"message","data":{"role":"user","content":[{"type":"input_text","text":text}]}}))
EOF
)
http_json -X POST "$BASE/v1/sessions/$SESSION_ID/events" \
  -H 'Content-Type: application/json' -d "$BRIEFING_BODY" >/dev/null || {
  echo "briefing send failed for session $SESSION_ID" >&2
  exit 1
}

# --- antigravity: make sure the first turn actually starts (no lost Enter) ---
# omnigent 0.18.0's agy bridge typed the message but never pressed Enter when the
# message soft-wrapped in agy's composer (item 019, 2026-11-16). Root fix =
# patch-omnigent-agy-wrap.sh (reverted by any omnigent upgrade, so check it);
# agy-ensure-started.sh is the safety net that presses Enter once ONLY after
# omnigent reported "Could not deliver the turn to the agy TUI".
if printf '%s' "$AGENT_NAME" | grep -q '^antigravity'; then
  "$(dirname "$0")/patch-omnigent-agy-wrap.sh" --check >/dev/null 2>&1 || \
    echo "warn: omnigent agy wrap patch missing — with the apportion checkout use patches/apply.sh (--revert bin/patch-omnigent-agy-wrap.sh first if it was applied on its own), else run that script; relying on agy-ensure-started.sh" >&2
  nohup "$(dirname "$0")/agy-ensure-started.sh" "$SESSION_ID" 180 \
    >>"${TMPDIR:-/tmp}/agy-ensure-started.log" 2>&1 &
fi

echo "$SESSION_ID"
