# Omnigent Dispatch Notes (gotchas & constraints)

The omnigent local server (default `http://127.0.0.1:6767`, no auth) is the universal
worker-dispatch lane: it can spawn child sessions on any installed harness
(claude-native-ui, codex-native-ui, antigravity-native-ui, cursor, opencode,
kiro, kimi, qwen, pi, …). `bin/spawn-worker.sh` / `bin/wait-worker.sh` wrap it.
Everything below is hard-won operational knowledge — read before debugging.

## API shape

- `GET /v1/agents` — list agents; route by `name` (e.g. `codex-native-ui`).
- `GET /v1/hosts` — `{"hosts":[{host_id, name, status, configured_harnesses}]}`.
  Note the top-level key is `hosts`, NOT `data` like `/v1/agents`.
- `POST /v1/sessions` — `{agent_id, host_id, parent_session_id, title, workspace}`.
  **`host_id` is effectively REQUIRED** — see the 2026-07-25 section below.
- `PATCH /v1/sessions/{id}` — `{"model_override": "..."}` — **must happen
  BEFORE the first message** or the default model is locked in.
- `POST /v1/sessions/{id}/events` —
  `{"type":"message","data":{"role":"user","content":[{"type":"input_text","text":"..."}]}}`
  → returns `{queued:true}`.
- `GET /v1/sessions/{id}?include_items=true` — poll status/transcript. Items
  come back with `role=None`; transcript parsing is unreliable, which is why
  the protocol uses a DONE file sentinel instead.
- `DELETE /v1/sessions/{id}` — remove a (failed) session. Out-of-tree sessions
  that won't delete can be hidden via `archived=1` in `~/.omnigent/chat.db`
  `conversations`.

## Parent session discovery

Coordinator sessions hosted by omnigent should pass their own conversation id
as `parent_session_id` so workers are true child sessions. Tmux launch args
can be STALE — the reliable source is the newest server log: the session id
currently POSTing `/v1/sessions/<id>/events` is you. Override with
`OMNIGENT_PARENT_SESSION=<id>` if auto-detection picks wrong.

Two traps in that sentence, both diagnosed 2026-07-25 — see the section below:
the log filename pattern changed, and session ids are not all `conv_`-prefixed.
Parent linkage is COSMETIC: it must never be able to block a dispatch, so
`spawn-worker.sh` validates the id with `GET /v1/sessions/<id>` and falls back
to a top-level spawn with a warning.

## 2026-07-25: five traps that make a dead dispatch look like a slow worker

Diagnosed live against the running server; all five are now handled in
`bin/spawn-worker.sh`, and a real end-to-end probe (worker wrote a file into a
throwaway workspace) confirms the lane works.

### 1. `host_id` is REQUIRED in the create POST — omitting it silently orphans the session

**This is the most important lesson in this file.** `POST /v1/sessions` without
`host_id` does not fail. It returns **HTTP 201** with a perfectly normal-looking
session body — and assigns **no runner**: `runner_id: null`, `host_id: null`.
The server log says exactly this, and it is the string to grep for:

```
Relay: skipping for session=<id> (runner_client=False, runner_id=None)
```

The session then dies with an `error` item, `code: runner_failed_to_start`
("The runner for this session is not available"). But the briefing POST to
`/v1/sessions/<id>/events` is **still accepted with HTTP 202** and simply never
executed. So: **a spawn that returns HTTP 201 with a null `runner_id` is
indistinguishable from a healthy slow worker, and a coordinator will wait out
its ENTIRE timeout — 30, 60 minutes — on a session where nothing was ever
running.** Every status check looks fine. There is no error to see unless you
look at `runner_id` or read the items array.

Fix, both halves of which matter:
- Resolve a host before creating: `GET /v1/hosts`, take one with
  `status == "online"`, preferring a host whose `configured_harnesses` has the
  harness the agent implies (`native-claude`/`claude-native`/`claude` for
  `claude*` agents, `codex-native`/`native-codex`/`codex` for `codex*`), and
  send its `host_id`. Override with `OMNIGENT_HOST_ID`. If NO host is online,
  fail loudly instead of creating a doomed session — a hostless create is worse
  than no create, because it burns the caller's whole timeout budget.
- **ASSERT `runner_id` is non-null in the create response**, and if it is null,
  `DELETE` the session and exit non-zero. Never hand a runnerless session back
  to a caller that is going to wait on it. `spawn-worker.sh` exits 5 here.

With `host_id` set, the same POST comes back with a populated
`runner_id` (`runner_token_<32hex>`) and the worker actually runs.

### 2. Session ids are NOT all `conv_`-prefixed, and a bogus parent kills creation

Both forms exist on this server simultaneously: bare 32-hex
(`<32-hex-id>`) and prefixed
(`conv_<32-hex-id>`). Log-scraping with a
`conv_[a-f0-9]+` pattern therefore misses real ids; match the id as a URL path
segment (`POST /v1/sessions/<seg>/events`) instead of assuming a prefix.

Worse, a stale or foreign id POSTed as `parent_session_id` makes session
creation fail 4xx. Parent linkage is cosmetic and must NEVER block a dispatch,
so validate it with `GET /v1/sessions/<id>` first and use it only on HTTP 200;
otherwise warn to stderr and spawn top-level.

### 3. The server log filename pattern changed — old globs read a dead log

The server used to write `local-server-<slug>.log`; it now writes
`server-<YYYYMMDD>-<HHMMSS>-<pid>.log`. A glob of only the old pattern picks a
log that **ended with "Shutting down" days ago** (on one machine the newest
`local-server-*.log` was 3 days stale while the live log was a newer
`server-*.log`). Parent auto-detection then *can only ever*
produce a stale id — which feeds trap 2. Glob BOTH patterns and take the most
recently modified. Also `tail -c` the scan: the live log reaches hundreds of MB.

### 4. `curl -sf | python3 -c json.load(...)` destroys every error message

`curl -sf` prints nothing on an HTTP error, so the empty string flows into
`json.load` and you get an opaque
`json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)` —
no status code, no server body. This is pure self-harm, because **the server's
error bodies are genuinely good**: a malformed event payload returns HTTP 400
with a precise pydantic validation message naming the missing field. Capture
status + body for every request (`-w '\n%{http_code}'`) and print `HTTP <code>`
plus the body to stderr on failure. Distinguish HTTP 000 / non-zero curl exit
(server not running) from a real HTTP error — they need different fixes.

### 5. The events payload must be the NESTED `data` shape

Confirmed by rejection today. Correct:

```json
{"type":"message","data":{"role":"user","content":[{"type":"input_text","text":"..."}]}}
```

The flat form `{"type":"message","role":"user","content":"..."}` is rejected
HTTP 400 with pydantic "Field required" errors on `role` and `content` — the
fields are required *inside* `data`, and at top level they are ignored.

### Also 2026-07-25: `acceptEdits` blocks on EVERY Bash call

`--permission-mode acceptEdits` auto-accepts file edits but **not shell
commands**: the worker raises an elicitation for every Bash call ("Claude wants
to call Bash", `policy_name: claude_native_permission`), visible in
`GET /v1/sessions/<id>` under `pending_elicitations`. A worker whose item
requires running tests therefore sits at 0 progress with no report files,
looking stalled when it is merely waiting for a human.

**The tell — memorize this triple:** `pending_elicitations` non-empty +
`active_response_id: null` + no `DONE` sentinel ⇒ blocked on approval, NOT slow.
Do not extend the timeout; either approve it or respawn.

For items that must run shell commands unattended, `bypassPermissions` is the
lever (`WORKER_PERMISSION_MODE=bypassPermissions`). Route items that only edit
files to `acceptEdits`, items that run tests/builds to `bypassPermissions` —
and note this is the same "silent stall" family as trap 1: the session is
healthy, nothing is running, and only a specific field tells you so.

## Known failure modes

- **Codex startup timeout / status `failed`: the "Hooks need review" gate**
  (`wait_for_thread_started TimeoutError` in
  `~/.omnigent/logs/host-runner/runner-*.log`). Root cause (traced 2026-07-13,
  supersedes the earlier "MCP trust prompt" diagnosis): omnigent runs each
  codex session in a **private per-session CODEX_HOME** with the user's
  `config.toml` copied in. Codex keys hook trust to the config file path, so
  any user-config hook (e.g. a SessionStart hook) shows as
  "new or changed" in EVERY session — omnigent auto-trusts only its own
  policy hook, on purpose. The gate cannot be suppressed via launch args
  (hook evaluation happens in the app-server, and TUI-side `-c` overrides
  don't reach it). Fix: **`bin/answer-startup-gates.sh`**, which
  `spawn-worker.sh` starts at SPAWN time (not in the waiter — the gate kills
  the session before any wait begins; a 2026-07-14 run that waited with a
  Monitor instead of `wait-worker.sh` lost a worker to exactly this). It reads
  the gate from the worker's tmux pane and **inherits the user's trust from
  the default CODEX_HOME**: if every hook in `~/.codex/config.toml` has a
  `[hooks.state]` trust entry there (state keys look like
  `"<config-path>:<snake_case_event>:<group>:<hook>"`), answer "Trust all" so
  the hooks run in the worker too; otherwise answer "continue without trusting"
  — never trust on the user's behalf what they haven't. The codex **updater
  gate** ("Update now") is answered "skip" the same way. `wait-worker.sh` also
  fires one insurance sweep for standalone/resumed waits. Disable with
  `WORKER_AUTO_ANSWER=0`. Verified: a codex worker boots hands-free in ~60s
  AND the user's SessionStart hook demonstrably ran (the worker quoted its
  output).
  - **Startup gates only.** A codex **"Additional safety checks"** gate can
    appear MID-RUN ("1. Keep waiting / 2. Learn more"); it is not a startup
    gate and `answer-startup-gates.sh` does not touch it. "Keep waiting"
    approves nothing, but do not generalize to auto-answering mid-run gates —
    and NEVER auto-answer a worker's tool-permission prompt on the user's
    behalf (the host may block it anyway).
## Model selection for codex workers — THREE separate traps (all hit 2026-07-14)

1. **`model_override` must be set at session CREATION, not PATCHed.** Same shape as
   `terminal_launch_args`: the runner fetches launch config immediately and pins the
   model into the session's private `CODEX_HOME/config.toml` when the app-server
   starts. A PATCH lands too late — codex boots on the `model = ` default from the
   user's `~/.codex/config.toml`. `spawn-worker.sh` now puts it in the POST body.
2. **`GET /v1/sessions` `model_override` is a LIAR — never verify with it.** It is a
   *mirror* of the per-session config.toml, and a PATCH overwrites the mirror. So a
   PATCH makes the API report the model you asked for while the worker runs a
   different one. Burned us: asked for `gpt-5.6-luna`, API said `luna` (then `sol`),
   codex actually ran `gpt-5.4` for an entire slice; only a human reading the TUI
   footer caught it. **Ground truth** is the pinned line in
   `~/.omnigent/codex-native/<sha256(session_id)[:32]>/codex-home/config.toml`
   (bridge dir derivation verified). `spawn-worker.sh` reads that and exits 4 on
   mismatch.
3. **Do NOT try to pre-validate model ids against `[tui.model_availability_nux]`.**
   That table is a NUX badge COUNTER ("show the new-model chip N more times"), not
   an availability allowlist — `gpt-5.4` is absent from it and works fine. A
   pre-flight built on it rejects valid models. Tried and reverted 2026-07-14.
   Known model facts, kept separate from that mistake:
   (Historical boot-mechanics facts only. All 5.6 models are now LATCHED — use
   gpt-6-luna / gpt-6.1-sol; routing comes from `_shared/model-registry.json` and
   `_shared/model-latch.json`, never from this list.)
   - `gpt-5.6-sol` — verified booting correctly via creation-time override.
   - `gpt-5.6-tera` — reported 400 "not supported when using Codex with a ChatGPT
     account" (from an earlier session; not re-verified here).
   - `gpt-5.6-luna` — a worker asked for it and ran `gpt-5.4`. That is fully
     explained by trap 1 (PATCH-too-late → boots on the config default); it is NOT
     evidence that luna is unavailable. Do not repeat that inference.

   An in-TUI `/model` switch rewrites the same pinned line, so a human override
   still wins — which is how the 5.4 slice got rescued.

**Reasoning effort has the SAME mirror trap.** A `reasoning_effort` field in the
POST body only sets the API mirror for codex — it does NOT change what codex runs
(verified 2026-07-14: POST said medium, API said medium, TUI footer said HIGH).
Codex effort comes from `model_reasoning_effort` in the session's pinned
`config.toml`, copied from `~/.codex/config.toml`. There is no clean per-session
override; to actually change it, change that global line (reversible) and **verify
via the TUI footer** — e.g. `<model> medium · ...` — never the API field.
(History: `sol` workers ran at `high` until the global flip to `medium` on
2026-07-14.)

**Codex session STARTUP failures are the trust-hook gate, not the model.** When a
codex session lands in `failed` with a startup timeout, the cause is the
"Hooks need review" prompt timing out (see the failure-modes section above) —
the startup-gate answerer (`answer-startup-gates.sh`, started by
`spawn-worker.sh`) handles it. Do not reach for a model explanation.
- **Workers stall on permission prompts for writes that RESOLVE outside the
  workspace — watch for symlinks.** Root-caused 2026-07-13 over 8 smoke tests:
  the run dir MUST be a real (non-symlinked) directory inside the session's
  `workspace`, because Claude checks the *resolved* path. A dir like
  `<repo>/.agent-workspace` that symlinks to somewhere under `$HOME` trips BOTH the
  edit-permission prompt (Write/Edit outside project) and the sandbox
  filesystem-access prompt for shell commands (`mkdir`/`touch` ask "allow
  access to X"), and neither project-settings allow rules nor
  `--permission-mode acceptEdits` will suppress them. With a real in-repo run
  dir + `acceptEdits`, a worker completes with zero prompts (~15s).
  Also learned along the way:
  - `spawn-worker.sh` passes `--permission-mode acceptEdits` (env
    `WORKER_PERMISSION_MODE`; `bypassPermissions` for fully unattended runs
    where Bash prompts are unacceptable) via the session's
    `terminal_launch_args`. These MUST be set in the `POST /v1/sessions` body
    — the runner launches the terminal immediately at creation, so a PATCH
    is always too late (verified: PATCHed args stored but
    `launch_args_count=0` at launch).
  - Workers should create the DONE sentinel with their file-write tool, not
    shell `touch` (sandboxed shell can prompt where a Write won't).
  - The coordinator CAN self-approve a stuck worker prompt: the session's
    terminal is a local tmux (socket in the session's terminal resource
    metadata); `tmux -S <sock> capture-pane -t main -p` shows the prompt and
    `send-keys -t main 1` answers it. Diagnostic of last resort, not a lane.
  - Omnigent's injected `evaluate-policy` hook is "no opinion" when no policy
    matches — it does not cause these prompts.
  - If a worker is silent but still `running`, suspect an unanswered prompt;
    capture its pane or tell the user to check the worker UI.
- **Sessions are resumable conversations, not live processes.** A nohup'd
  omnigent REPL dies with its shell's process group; "standby" workers mean
  you can resume the conversation, not that anything is running.

## Antigravity (agy) workers — "message typed, Enter never pressed" (fixed 2026-11-16)

Symptom: an `antigravity-native-ui` child shows the task text sitting in agy's
composer and never starts; session `last_task_error` /server log says
`Could not deliver the turn to the agy TUI: agy did not render the pasted
message in its input box before submit`. Grep the server log for
`did not render the pasted` to confirm.

Root cause (omnigent 0.18.0 `harnesses/antigravity_native/bridge.py`): the bridge
presses Enter only after it *sees* the draft, by finding the first 24 chars of
the message's first line in ONE composer row. Two shapes defeat that:
1. **Soft wrap** — agy wraps at ~78 cols, so `Read and follow /Users/<long path>`
   renders as `> Read and follow` / `/Users/...`; the needle spans the wrap.
   (Short messages that fit one row always worked — that is why it looked flaky.)
2. **Composer scroll** — a multi-line message under agy's 13-line placeholder
   threshold but taller than the composer scrolls; the first line hides behind
   `↑ N more lines`.

Fix + procedure (all in `bin/`):
- `patch-omnigent-agy-wrap.sh --apply` patches `_draft_in_input_region`
  (wrap-insensitive match + treat `↑ N more lines` like the `[Pasted text]`
  placeholder). Idempotent, backs up the original to `patches/backup/`,
  import-checks and auto-reverts on failure; `--check` exits 1 if missing,
  `--revert` restores. **Any `uv tool upgrade/reinstall omnigent` reverts it —
  re-run `--check` after upgrades.** Takes effect for the next agy session
  without restarting anything (verified in a runner that had already run agy
  sessions). Side effect: zygotes log `refusing to fork a mixed-version harness`
  and launches fall back to a fresh interpreter until the daemon restarts —
  harmless, slightly slower.
- `spawn-worker.sh antigravity-native-ui gemini-4-hydrogen-high <briefing> [title]`
  now picks an agy-capable host, warns if the patch is missing, and starts
  `agy-ensure-started.sh` in the background (log: `$TMPDIR/agy-ensure-started.log`).
- `agy-ensure-started.sh <session> [timeout]` is the safety net: it acts ONLY
  after omnigent reported the delivery error AND a draft is still in the
  composer, presses Enter once, and confirms `esc to cancel`. The session's
  earlier "failed" status is cosmetic; the forwarder mirrors the turn normally.
  Use it after a raw `sys_session_create` too:
  `bin/agy-ensure-started.sh <conversation_id> 180 &`.
- Model id: an agy id from `agy models` (column 1), e.g. `gemini-4-hydrogen-high`;
  display names fail with 400; an unknown id silently runs the account default
  (K-0041, K-0042).
- Validated 2026-11-16: 5/5 consecutive + 1 via `sys_session_create`, mixed
  long-path / 11-line briefing / 460-char inline messages, all wrote files and
  the DONE sentinel, 0 manual Enter (`.swarm-runs/<run>/reports/019/evidence/`).
- Unrelated agy noise seen in every pane: footer `AI: Out of credits` and a
  "Introducing Gemini 4 Hydrogen" banner. Neither blocks agent turns.
- Different cause, same error text (Oct 26): an agy modal (`/usage` quota panel,
  "esc Close") covering the composer. Read the pane tail before assuming wrap.

## Routing guidance for coordinators

- Default worker: same harness/family as the coordinator.
- Cheap/mechanical items → a cheaper harness/model lane: the registry's
  cheapest suitable role default (`_shared/model-registry.json`, resolved into
  todo Routing at seed), never a model id copied from this file — ids here go
  stale and some are latched.
- Record any newly discovered model/harness constraint here.
