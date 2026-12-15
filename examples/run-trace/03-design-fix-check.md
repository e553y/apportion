# 074C — Fix-Check of 074F Fold (074 OpenClaw Restart + Babysit Design)

Checker: Gemini 4 Neon (xhigh), same reviewer session as `074R`, 2026-11-27 (read-only).
Blind ordering observed: formed the full assessment from updated `reports/074/{DESIGN.md, PLAN.md, decisions/D74.md}`, `man launchctl`, and `deskctl check` **before** reading `reports/074F/FOLD.md`.

## Verdict: **READY** (for build and for installing card `D74`)

9/9 findings from `074R` are **FIXED**, no new BLOCKER or MAJOR defects were introduced, and both places where the designer improved on the reviewer's phrasing are cleaner than the original suggestions.

---

## Finding-by-Finding Status (9/9 FIXED)

| 074R Finding | Status | Verification against updated `reports/074/` |
|---|---|---|
| **B1** State machine (PID/port identity, >20 s timeout, crash gap, no-op retry, premature `up`) | **FIXED** | `DESIGN §5` rewritten as a single-line progression (`waiting -> stopping -> starting -> up -> done`) with one rule per state: verifies 2-line pidfile port + listener (`lsof`) before logging `stopping` (`refused` on mismatch), verifies PID + start time before signalling, SIGTERM 20 s -> SIGKILL 5 s (never kickstarts over a live old server), `stopping`->`starting` closes the post-stop crash hole, always `kickstart -k` (max 2), and `starting` verifies `/health`, port, new PID, `/v1/hosts` online, and wake/desk loaded. Covered by `PLAN` Chunk 1 T1/C2 and Chunk 3 D13–D15, F1–F5. |
| **B2** Wake payload truncated at 1,000 B & not `\| `-quoted | **FIXED** | `DESIGN §2, §6`: wake payload is metadata only (<900 B: `id`, `outcome`, `old_pid`, `new_pid`, `restarted_at`, `checks`); `why`/`live`/`after` appear only in `restartctl status` with per-line `\| ` quoting. Covered by `PLAN` Chunk 2 T1, Chunk 3 T1/T5, E2E. |
| **M1** OpenClaw stderr/exit contract & R4/R5 babysit collision | **FIXED** | `DESIGN §7` output contract mandates zero stderr and exit 0 in every state (subprocess output captured to `log.jsonl`, unexpected exceptions caught). `PLAN §0, R2` use `--command-argv` and full paths, dropping the unneeded `openclaw message send` fallback. `DESIGN §8`, `PLAN` Chunk 4 and Rollout reorder babysit update to **R4** (before first live restart **R5**) and name both `OPENCLAW-BABYSIT.md` and `<openclaw-dir>/workspace/memory/<run>-babysit-instructions.md`. Covered by Chunk 3 T3–T4. |
| **M2** Missing `flock`, Q1 busy set, Q2 month rollover, Q3 `GIT_OPTIONAL_LOCKS=0` | **FIXED** | `DESIGN §2` adds `restart/.lock` across all 5 commands (`PLAN` Chunk 2 T3, D9). `DESIGN §3` Q1 checks `running`/`waiting`/`launching` with `limit=1000`, `after` cursor, and stuck-cursor stop; Q2 merges current + previous month ledger files; Q3 runs git with `GIT_OPTIONAL_LOCKS=0`; unreadable evidence fails closed. Covered by Chunk 3 D2b–D2d, D4b–D4c, D5b, D12, C3. |
| **M3** Overstated notification of other swarms today | **FIXED** | `DESIGN §3, §6, §9` and `D74.md` Background (line 22) explicitly state 0 runs are adopted today so no other swarm is notified until fleet adoption is live, and idle coordinators waiting on timers are not woken. |
| **M4** Option `b` ID chicken-and-egg & replay protection | **FIXED** | `DESIGN §4` b & `PLAN` Chunk 3b drop `RST-<request id>` pre-naming, bind `(card id, fingerprint)` from the answer file, reject any pair previously used in `log.jsonl`, and add a must-DENY replay test. |
| **m1** Harness realism, 3 copy paths, extra tests | **FIXED** | `PLAN` Chunk 1 harness uses SIGTERM -> 5 s -> SIGKILL and `SuccessfulExit: false`; `PLAN §0` names all three copy paths (`omnigent`, `<skills-repo>`, `~/agent-skills`); all five requested tests are in Chunk 2 T3 and Chunk 3 D13, T3, D4b, F3. |
| **m2** Acking `refused`/`expired` wake events | **FIXED** | `DESIGN §6` & `PLAN` Chunk 2 T2/D6, Chunk 4: unified under `restartctl done --id` (see judgement below). |
| **m3** Generic pre-restart import check for 069-2 & future patches | **FIXED** | `DESIGN §3` Q3 runs `<omnigent venv>/bin/python -c "import omnigent.host.service_entry, omnigent.runner.app, omnigent.runner.state_reset"`; `PLAN` Chunk 3 D5c & Chunk 4 `config.json`. |

---

## Judgement on the Two Designer Variations & Launchd Proof

1. **(a) Always `launchctl kickstart -k` (for both running/hung and exited-0 stopped jobs): ACCEPT (better than branching).**
   Verified verbatim in macOS `man launchctl`:
   > `kickstart [-kp] service-target`: "Instructs launchd to run the specified service immediately, regardless of its configured launch conditions."
   > `-k`: "If the service is already running, kill the running instance before restarting the service."
   Because `-k` is conditional ("*If* the service is already running") and `kickstart` starts a stopped job regardless of `KeepAlive`, always running `launchctl kickstart -k` removes a state-check branch and its TOCTOU window.

2. **(b) `restartctl done --id` as the single closing command for `up`, `refused`, and `expired`: ACCEPT (better than a second command).**
   One closing command for the manager protocol (`up` -> logs `done`, `refused`/`expired` -> logs `closed`, acks the wake event in all three cases) is simpler and less error-prone than making the manager remember `swarmctl wake ack` separately, while keeping `done` vs `closed` distinct in `log.jsonl` so recovery proofs, the success notice, and the A3 2-hour cooldown stay accurate.

3. **Real-launchd proof before build (074F F3): NOT NEEDED before build.**
   `man launchctl` already documents `kickstart -k` starting a stopped LaunchAgent unconditionally, and a worker-bootstrapped throwaway job still wouldn't exercise the real `ai.openclaw.gateway` -> `launchctl` permission boundary. Rollout **R5** (first live restart with the user present, guarded by the 10-minute alert) is the right end-to-end proof without creating throwaway launchd state.

---

## New Defects & Non-Blocking Build Notes

- **New BLOCKER / MAJOR defects introduced by 074F**: **None.**
- **Card validation (`reports/074/decisions/D74.md`)**: `deskctl check` -> `sha <card-sha>, shown 3248 chars, OK` (exit 0, `scratch/card_check.txt`); must-fail control with `## Options` removed -> `INCOMPLETE`, exit 1 (`scratch/card_control.txt`). Ready to install (remember to refresh `asked:`/`checked:` with `date -u` at install).
- **Four tiny build-time notes (no design fold needed)**:
  1. *Chunk 3 (`starting` verify)*: Fetch `GET /v1/sessions/<manager>?include_items=false` (requiring HTTP 200 and non-null `host_id`) to discover which `host_id` must be `online` in `GET /v1/hosts` (so `host_id` isn't duplicated in `config.json`).
  2. *Chunk 3 (`done` vs `closed`)*: Log a one-time notice marker when `tick` prints the `"Omnigent restarted ...; manager resumed ..."` line after `done` so later ticks stay silent; ensure `closed` (from `refused`/`expired`) never triggers the restart notice or the A3 2-hour cooldown.
  3. *Chunk 2 (open-request check D4)*: Treat `refused`/`expired` as non-open (or require `done` before re-requesting) consistently across `request`, `status`, and `done`.
  4. *Chunk 3b (only if D74 = b)*: Exclude the current request's own `id` when checking `log.jsonl` for prior use of `(card id, fingerprint)` so a request cannot self-refuse on its own `requested` line.
