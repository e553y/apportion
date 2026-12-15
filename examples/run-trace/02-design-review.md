# 074R — Cross-Family Review of 074 OpenClaw Restart + Babysit Design

Reviewer: Gemini 4 Neon (xhigh), 2026-11-27 (all probes read-only).
Reviewed: `reports/074/DESIGN.md`, `reports/074/PLAN.md`, `reports/074/decisions/D74.md` against the 074 spec, live host state, installed Omnigent 0.18.0, `swarmctl`, `deskctl`, `swarm_cards.py`, and installed OpenClaw source (`<openclaw-src>/`).

## Verdict: **ACCEPT WITH CHANGES**

The core architecture is strong and notably elegant: removing OpenClaw's model from the kill/restart path in favor of one ~300-line deterministic Python CLI (`restartctl`) invoked by an OpenClaw command-only cron job, reusing `com.swarm.wake` for durable recovery, and requiring no Omnigent patches or new launchd jobs is the right design. The changes below fix real state-machine, wake-truncation, OpenClaw-stderr, and gate bugs found by re-checking the live code.

---

## Re-checked Host & Code Facts (DESIGN §1)

All core facts in DESIGN §1 hold, with three operational details the design missed:

- **Omnigent host & server**: Verified `gui/<uid>/ai.omnigent.host` (pid 68209 since Nov 23 14:44:47, `KeepAlive: {SuccessfulExit: false}`, `ThrottleInterval: 10`, `exit timeout: 5`) and server pid 68249 (`ppid 68209`, `pgid 68249`, own process group). `~/.omnigent/local_server.pid` is a **two-line** file (`68249\n6767\n`). Confirmed `ensure_local_omnigent_server()` (`omnigent/host/local_server.py:590-650`) reuses a healthy pidfile server, so kickstarting the host alone keeps the old server and bundle.
- **Host behavior when the server dies**: Confirmed in `omnigent/cli.py:4781` and `omnigent/host/connect.py:468` that a running local host never respawns a dead server — it reconnect-flaps for ~5 min (`_LOOPBACK_REFUSED_FATAL_ATTEMPTS = 100`), then raises `HOST_FATAL_EXIT_CODE`, which `service_entry.py:38` converts to exit `0` (leaving it stopped under `SuccessfulExit: false`).
- **OpenClaw command-job announce (verified in source — no R2 guesswork needed)**: Confirmed in `<openclaw-src>/gateway/server-cron.ts:590-619`, `server-cron-completion.ts:69-72`, and `cron/completion-status.ts:39-44` that `openclaw cron add --every 2m --command ... --announce --channel discord --to ...` delivers non-empty output and marks empty output as `deliverySuppressionReason: "empty"` -> `completionStatus: "succeeded"` (silent, no error). **Caveat**: `command-runner.ts:164-169` merges **stderr** into the announced text, and `auto-disable.ts:15` auto-disables the job after 10 consecutive non-zero exits.
- **Wake, Desk, Sessions, Ledger**: `com.swarm.desk` (pid 45837) re-parks cards automatically after restart (`deskctl:165-185, 430-469`, 10 s retry, no counter bump). `com.swarm.wake` is loaded (`StartInterval: 60`, pid `-`). Manager session `<session-id>` has `host_id: <host-id>` (`GET /v1/hosts` reports `status: "online"`). `GET /v1/sessions?kind=any` currently returns 4,417 rows (5 pages at `limit=1000`, 0.70 s vs 23 pages at `limit=200`). `attempts-2026-11.jsonl` has 6 open attempts (5 >24 h old; 1 live).

---

## Findings

### BLOCKER

1. **B1 — Stop/start/verify state machine has unverified PID kill, undefined >20 s timeout, an unrecoverable crash/retry gap, and premature `up` verification** *(DESIGN §5 steps 2–4, §7 rows 3 & 5; PLAN Chunk 3)*
   - **PID identity & 2-line pidfile**: `~/.omnigent/local_server.pid` holds `pid\nport\n`. Step 2 signals the PID without checking line 2 == configured port and verifying the process start time / command (or `:6767` listener) matches the Omnigent server recorded at `restarting`. A stale pidfile after a crash could SIGTERM an unrelated recycled PID.
   - **Undefined >20 s timeout**: Step 2 waits up to 20 s for SIGTERM exit, then leaves "still alive at 20 s" unspecified. Proceeding to `kickstart -k` causes the new host to reuse the old server; match Omnigent's own `stop_local_omnigent_server()` (`local_server.py:450-488`) by escalating to `SIGKILL` (only after verifying PID+lstart) or aborting with an alert — never kickstart over a live old server.
   - **Crash window & broken 5-min retry**: §7 row 5 only retries if the old server PID is still alive. If `tick` dies *after* step 2 stops the server and *before* step 3 (`kickstart -k`), the next tick sees the old server dead and skips `kickstart -k`, leaving the old host reconnect-flapping for ~5 min and then exiting `0` permanently. Worse, §7 row 3's 5-min fallback (`launchctl kickstart` *without* `-k`) is a **no-op** whenever `ai.omnigent.host` is still running (either in its 5-min flap or hung without a server).
   - **Premature `up`**: Step 4 checks `/health` 200 and `GET /v1/sessions/<manager>` 200 (SQLite read), neither of which proves `ai.omnigent.host` is connected. Emitting the wake event before `GET /v1/hosts` shows the manager's `host_id` as `status: "online"` risks an immediate 503. Also verify `local_server.pid` line 2 == configured port (since `pick_local_port()` falls back to a random port if `:6767` was busy).
   - **Fix**: Split `restarting` into two logged transitions (`stopping` with `old_server_pid`, `old_server_lstart`, `old_host_pid`; then `starting` after `kickstart -k`). Unify crash recovery + 5-min retry: if still in `stopping` with old server dead, run `kickstart -k`; at 5 min with server still down, use `kickstart -k` if the host is still running (or old PID), bare `kickstart` if stopped (cap total retries at 2). Add `/v1/hosts` online + port check to step 4.

2. **B2 — Wake event payload truncates `after` timers past 1,000 B and is not `| `-quoted** *(DESIGN §2, §6; PLAN Chunk 2, Chunk 3)*
   - DESIGN §2 allows request files up to 4 KB (PLAN Chunk 2 D8) and §6 puts the full request plus PIDs/times/checks into `swarmctl wake emit --data`, claiming the manager "reads the event, sees its own `after` list (shown as quoted `| ` lines)".
   - Verified in `swarmctl:4886-4895`: `swarmctl wake pending` prints raw JSON (not `| `-quoted lines) and **truncates `data` at 1,000 chars** (LEARNINGS line 32). A request with several `live`/`after` items will silently lose timers in the recovery path.
   - **Fix**: Keep the `restart` wake event payload under 900 B (metadata only: `id`, `outcome`, `old_pid`, `new_pid`, `restarted_at`, `checks` — no copy of `why`/`live`/`after`). Have `restartctl status` (or `show --id`) print `why`/`live`/`after` with per-line `| ` quoting, and have the manager protocol run `restartctl status` on a `restart` wake.

### MAJOR

3. **M1 — OpenClaw command-job stderr/exit contract missing, and rollout R4 collides with the active 30-min babysit** *(DESIGN §7, §8; PLAN Chunk 3, Chunk 4, R2, R4, R5)*
   - OpenClaw's `command-runner.ts:164-169` includes **stderr** in announced Discord messages, and `auto-disable.ts:15` disables the cron job after 10 consecutive non-zero exits. DESIGN §7 and PLAN Chunk 3 T2/T3 only require silent stdout. Specify that `restartctl tick` must emit **zero bytes on stderr** and **exit 0** on all normal/waiting/transient-error runs (capture subprocess stderr and log errors to `log.jsonl`; only print fixed alert lines to stdout). Prefer `--command-argv '["/usr/bin/python3","-I",".../restartctl","tick"]'` over `--command` (no `sh -lc` wrapper) and explicit binary paths (`/bin/launchctl`, `/usr/bin/git`) since `ai.openclaw.gateway` runs under launchd.
   - `openclaw cron get <cron-job-id>` shows the active 30-min babysit reads `<openclaw-dir>/workspace/memory/<run>-babysit-instructions.md` (which hardcodes baseline PID `68249` and sends its own restart relay), not only `OPENCLAW-BABYSIT.md`. Because PLAN runs R4 (first live restart) *before* R5 (updating OpenClaw), R4 will trigger a duplicate restart relay / spurious outage alert from the old 30-min job. Move R5 **before** R4 and name both files in `AUTOMATION.txt`.

4. **M2 — Safety gate & concurrency gaps: missing lock, Q1 busy set, Q2 month rollover, Q3 `GIT_OPTIONAL_LOCKS=0`** *(DESIGN §3; PLAN Chunk 3)*
   - **No lock**: Neither DESIGN nor PLAN specifies an `fcntl.flock` lock (`restart/.lock`) across `tick`, `request`, `cancel`, and `done`. `cancel` or `done` can race with `tick` (especially during the 20 s stop wait), restarting a cancelled request or corrupting state.
   - **Q1 busy statuses & pagination**: Check `status in ("running", "waiting", "launching")` (matching `swarmctl` `WAKE_BUSY` and `omnigent/server/schemas.py:1964, 3143`), not only `"running"`. Paginate with `limit=1000` and `after=last_id` plus a stuck-cursor guard (`deskctl:138-140`).
   - **Q2 month-boundary rollover (Dec 1 is 4 days away)**: Shared ledger files are monthly (`attempts-YYYY-MM.jsonl`). An attempt opened late on the last day of a month and closed early on the 1st spans two files. Q2 must merge `start`/`close` across the current and previous month's files and fail closed if the outcomes directory is unreadable.
   - **Q3 read-only git**: Pass `GIT_OPTIONAL_LOCKS=0` to `git status --porcelain` so 2-min ticks never race with worker commits (LEARNINGS `005d`), and fail closed on non-zero git exit.

5. **M3 — Overstated notification of other swarms today** *(DESIGN §3, §6, §9; decisions/D74.md)*
   - DESIGN §3/§6/§9 and card D74 (lines 22) state "the manager tells the swarms it has adopted" without noting that today **0 runs are adopted** (`fleetctl` is not yet installed; chunks 6/R/7 remain) while 5 other swarms (`<other-run-1>`, `<other-run-2>`, `<other-run-3>`, `<other-run-4>`, `<other-run-5>`) were active in the last 72 h. Their coordinators lose idle in-memory timers silently on a restart until fleet adoption is live. Disclose this honestly in DESIGN §3 and D74 ("once runs are adopted, the manager notifies them; unadopted runs are not notified").

6. **M4 — Option `b` (`RST-<id>`) ID chicken-and-egg and missing replay protection (conditional on D74 = b)** *(DESIGN §4; PLAN Chunk 3b)*
   - `restartctl request` generates `r-<UTC time>` when invoked, so a pre-answered card cannot already be named `RST-<request id>` unless the request derives its id from the card (or binds `card_id` + `fingerprint` from the answer file).
   - Nothing prevents replaying an old yes-answer file for a second restart. If option `b` is chosen, require `log.jsonl` replay check rejecting any previously used `(card_id, fingerprint)`, with a must-DENY replay test in Chunk 3b.

### MINOR

7. **m1 — Testability & copy-path precision in PLAN** *(PLAN §0, Chunk 1, Chunk 3, R3)*
   - Chunk 1's keep-alive harness simulates `kickstart -k` as bare `SIGKILL` + unconditional restart; send `SIGTERM` first (escalating to `SIGKILL` after 5 s) and honor `SuccessfulExit: false` (exit 0 does not restart) to match `ai.omnigent.host.plist` and `service_entry.py`.
   - Name all three `restartctl` copy locations explicitly in §0/R3 (`<omnigent-repo>/examples/swarm-shared/_shared/bin/`, `<skills-repo>/skills/_shared/bin/`, `~/agent-skills/_shared/bin/`).
   - Add Chunk 3 must-DENY tests for: mismatched PID/port in `local_server.pid`, non-empty stderr / non-zero exit on waiting ticks, month-split ledger, `/v1/hosts` offline, and locked `cancel` vs `tick`.

8. **m2 — Acking `refused`/`expired` wake events** *(DESIGN §6; PLAN Chunk 2 D6, Chunk 4)*
   - Chunk 2 D6 denies `restartctl done` for non-`up` requests, while DESIGN §6 emits a wake event for `refused` and `expired`. Chunk 4's protocol paragraph must explicitly tell the manager to ack `refused`/`expired` events via `swarmctl wake ack` (otherwise `com.swarm.wake` keeps retrying forever).

9. **m3 — Generic pre-restart import check for installed-runner patches** *(DESIGN §3 Q3)*
   - See question (c) below.

---

## Direct Answers to Designer's Questions (074 F6)

- **(a) Is "quiet twice" + 4 h open-attempt window the right gate for OTHER swarms on the same server?**
  **Yes**, with M2 and M3 applied. Live data across 672 closed attempts in `attempts-2026-11.jsonl` shows the longest genuine continuous worker took **207.9 min (~3.5 h)**; the only 3 entries >240 min were multi-day (4–5 day) abandoned/unfolded records, and 5 of 6 currently open attempts are >24 h old. A 4 h window covers real long workers, K-0044/K-0045 background-wait workers, *and* finished-but-unfolded workers awaiting a sleeping coordinator's timer, while avoiding permanent deadlocks inside the 6 h expiry. Two consecutive quiet looks 2 min apart catch active coordinator cycles and user chats. Accept the residual gap (idle coordinators with no open attempt lose timers) and disclose it accurately on D74.

- **(b) Standing permission (D74 option a) vs a yes per restart (option b)?**
  **Agree with option `a` (standing permission).** Restarting a mechanically verified quiet server is routine (sessions persist in SQLite, desk auto-re-parks, wake retries, no secret/login/money/privilege boundary), and safety is enforced by `restartctl`'s fixed gate, cooldown, and Discord notice rather than model judgement. Option `b` defeats "whenever you need it" (especially overnight quiet windows) and adds Chunk 3b complexity for low risk. Keeping `a`/`b`/`c` on D74 is right; fix M4 if the user picks `b`.

- **(c) Should Q3 also cover the installed-runner patch of 069-2, which no git check sees?**
  **Do not hardcode 069-2 paths or file hashes in `restartctl`** — that couples a permanent tool to a temporary patch that breaks on `uv tool upgrade omnigent` and chunk 7. Instead, add one small, generic read-only pre-flight check to Q3: run the host venv python (`<omnigent-venv>/bin/python -c "import omnigent.host.service_entry, omnigent.runner.app, omnigent.runner.state_reset"`) and fail closed on error. That catches syntax/import breakage in `069-2` *and* any future installed patch in <1 s with zero hardcoded hashes, while semantic verification remains 069-2's own verifier gate before the manager calls `restartctl request`.

---

## Elegance Check (Primary Criterion)

- **Keep**: Command-only OpenClaw cron (zero tokens, zero prompt-injection surface in the restart path), file-based request, reusing `com.swarm.wake` instead of building durable timers, zero Omnigent patches, zero new launchd jobs, `A3` cooldown, `Q2` open-attempt window, one-time `installed` confirmation line at R2.
- **Simplify while fixing**: Dropping `why`/`live`/`after` from the wake payload fixes B2 and shrinks the payload; replacing the ad-hoc row 3 / row 5 recovery rules with a clean `stopping` -> `starting` -> `up` progression simplifies §5 and §7 while fixing B1; removing the R2 `openclaw message send` fallback note (since OpenClaw's `--command-argv` + `--announce` + silent-empty behavior is now verified in source) keeps the spec crisp.
