# 074-2 Synopsis — restartctl Chunk 2

Implemented Chunk 2 of `restartctl` (`request`, `cancel`, `status`, `done`, plus a Chunk 3 placeholder `tick`) per `reports/074/PLAN.md` (Section 0 + Chunk 2), `reports/074/DESIGN.md` (§2, §4, §6, §11), and `074C` build note 3:

- Single `fcntl.flock` lock on `<SWARM_SHARED_ROOT>/restart/.lock` held across all five subcommands.
- Append-only `log.jsonl` state tracking (`waiting`, `stopping`, `starting`, `up` as open states; `refused`, `expired`, `cancelled`, `done`, `closed` as non-open states consistently across `request`, `status`, and `done`).
- Atomic request writes (`requests/<id>.json`, `<= 4096` bytes, `why <= 400` chars) with SHA-256 verification, per-line `| ` quoting of `why`/`live`/`after` and last-tick age in `status`, fail-closed session/manager-run fences (`OMNIGENT_SESSION_ID` + `coordinator.json` + `config.json`), and `done --id` wake acking via sibling `swarmctl wake ack` (under `-I`) for `up` (`done`) and `refused`/`expired` (`closed`).

## Files touched

- `<omnigent-repo>/examples/swarm-shared/_shared/bin/restartctl` (new, executable, 418 lines / 350 non-blank, Python 3.9 stdlib)
- `<skills-repo>/skills/_shared/bin/restartctl` (new, executable, byte-identical copy)
- `<omnigent-repo>/examples/swarm-shared/tests/restart/test_restart_chunk2.py` (new, executable, 15 tests)

Host copy (`~/agent-skills/_shared/bin/restartctl`) and live `~/agent-skills/_shared/restart/` were not touched.

## Validation

Full output recorded in `<run>/reports/074-2/scratch/validation.log` (`FINAL_RC=0`):

- `cmp -l` between the two repository copies: byte-identical.
- `/usr/bin/python3` (3.9.6) `-B` on canonical copy: **15/15 OK** (`T1`–`T4`, `D1`–`D9`, `C1` control shown failing on real script and passing on mutated copy, `--help` five-command check).
- `/usr/bin/python3 -I` on canonical copy: **15/15 OK**.
- `/usr/bin/python3 -I` on portable copy (`RESTARTCTL_TEST_BIN`): **15/15 OK**.
- Live-root guard check (`SWARM_SHARED_ROOT=~/agent-skills/_shared`): aborted with exit 1 before running any test.
- Absent-binary check (`RESTARTCTL_TEST_BIN=/tmp/nonexistent-restartctl-check`): 15 skipped, 0 errors, exit 0.
- Grep check confirmed zero hardcoded local paths, usernames, run slugs, or real session IDs.
