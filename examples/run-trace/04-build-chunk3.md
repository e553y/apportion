# 074-3 Synopsis — `restartctl` Chunk 3 (`tick`)

Implemented `restartctl tick` per `reports/074/PLAN.md` Chunk 3, `reports/074/DESIGN.md` §§3, 5, 6, 7, `reports/074C/CHECK.md` build notes (1)–(2), and `reports/074-1/RECIPE.md` §1:
- **State machine**: one function per state (`state_waiting`, `state_stopping`, `state_starting`, `state_up`) with config-only `stop_server` (verifies `state,lstart`, SIGTERM 20 s -> SIGKILL 5 s, never deletes `local_server.pid`, never signals recycled PIDs or zombies) and `kickstart_host` (always `launchctl kickstart -k` on the validated config label).
- **Safety gate**: hard checks (expiry, SHA256, bound session, allowed config label, `permission.txt`, 2 h cooldown ignoring `closed`/`refused`/`expired`) and fail-closed quiet checks (paged `/v1/sessions?kind=any&limit=1000` with stuck-cursor detection across `running`/`waiting`/`launching` on two consecutive ticks; two-month split attempt ledger <= 4 h; clean `git status --porcelain` with `GIT_OPTIONAL_LOCKS=0` + Omnigent venv Python import check; `com.swarm.wake` + `com.swarm.desk` loaded, fresh wake heartbeat, `restart` wake source).
- **Recovery, wake, notices & output contract**: verifies pidfile/port/listener, `/health` 200, manager session's `host_id` online in `/v1/hosts`, and wake/desk jobs loaded before logging `up` and emitting the metadata-only `<900 B` wake event; second `kickstart -k` at 5 min (max 2), one-time alerts at 10 min / 20 min, one-time recovery and post-`done` notices (never on `closed`), one-time `"restart tick installed"`, and zero stderr + exit 0 in every state including unexpected internal exceptions.

## Files touched
- `<omnigent-repo>/examples/swarm-shared/_shared/bin/restartctl` (canonical)
- `<skills-repo>/skills/_shared/bin/restartctl` (byte-identical via `cmp`; host copy untouched)
- `<omnigent-repo>/examples/swarm-shared/tests/restart/test_restart_chunk3.py` (30 stub/control tests + 1 real scratch-host E2E test; zero local paths/ids; skips E2E cleanly if Omnigent is absent)
- `<omnigent-repo>/examples/swarm-shared/tests/restart/scratch_host.sh` (sanitized copy of 074-1 harness, zero local paths/ids)

## Validation (all outputs read and verified)
- Copies byte-identical (`cmp` exit 0); zero local paths/ids in repo files.
- Chunk 2 suite (Python 3.9): `15/15 OK` under `-B` (`reports/074-3/chunk2-py39-B.txt`), `-I` (`reports/074-3/chunk2-py39-I.txt`), and against the `<skills-repo>` copy (`reports/074-3/chunk2-skills-repo-py39-B.txt`).
- Chunk 3 suite incl. T1–T5, D1–D15, F1–F6, C1–C3, and real scratch-host E2E (Python 3.9): `31/31 OK` under `-B` (`reports/074-3/chunk3-py39-B.txt`) and `-I` (`reports/074-3/chunk3-py39-I.txt`); E2E absent-omnigent skip verified (`reports/074-3/chunk3-skip-check.txt`, `OK (skipped=1)`).
- Live integrity: `reports/074-3/live-after.txt` matches `reports/074-3/live-before.txt` identically (host PID `68209`, server PID `68249` on `:6767`), `ZERO_SCRATCH_PROCS`, host copy absent.
