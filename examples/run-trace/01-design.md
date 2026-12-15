# 074 — The manager asks for an Omnigent restart; OpenClaw does it and watches the manager come back

Fable 5.2, 2026-11-27 (probes 8:51-8:58 AM PST, all read-only). Revised 9:15 AM PST after the cross-family review 074R (fold record: `reports/074F/FOLD.md`). Primary criterion: elegance, nothing unnecessary.

## Summary in plain words

1. The manager writes one small request file with one command (`restartctl request`), then starts nothing new and ends its turn.
2. OpenClaw runs one fixed command every 2 minutes (`restartctl tick`). It is a plain command job, not a model turn: no tokens, nothing for a model to misread.
3. That command restarts Omnigent only when your permission is on file and the whole server is quiet: no session of any swarm is in a turn, on two looks in a row.
4. It stops the old server, restarts the Omnigent launchd job, and checks that the new server answers, that this Mac is connected to it again, and that the wake and desk jobs are still loaded.
5. Then it leaves one small durable wake event for the manager. The existing wake job (launchd, every 60 s) wakes the manager and keeps trying until the manager confirms.
6. The manager runs `restartctl status`, which shows its own "after the restart" list (timers to re-arm, things to check), does it, reports to you, and closes the request with `restartctl done`.
7. If the server does not come back, or the manager does not resume, the command prints one alert line and OpenClaw delivers it to your chat. This is why OpenClaw is the right place: it is still up when Omnigent is not.
8. OpenClaw the model never runs restart steps, never reads the manager's free text, and keeps today's never-list.
9. New code: one script (about 750 statements as built), five commands, one log file. No Omnigent change, no new launchd job, no OpenClaw skill.
10. You decide one thing (card D74): a standing permission in your own sentence (recommended), or a yes for every restart.

## 1. Facts found (each checked on this host today; the last four rows by the reviewer)

| Fact | Evidence |
|---|---|
| Omnigent runs under launchd: job `ai.omnigent.host` (KeepAlive on unsuccessful exit, pid 68209 since Nov 23 2:44 PM PST) | `launchctl print gui/<uid>/ai.omnigent.host`; `~/Library/LaunchAgents/ai.omnigent.host.plist` |
| The server (pid 68249, port 6767) is a child of that job but in its **own process group**, and a starting host **reuses** a healthy server | `ps -o pgid` (68249 vs 68209); `omnigent/host/local_server.py` `ensure_local_omnigent_server` (reuse via `~/.omnigent/local_server.pid`) |
| So restarting only the launchd job would kill the runners and keep the old server: the bundle would NOT reload | same; the bundle path comes from the plist (`OMNIGENT_BUILTIN_AGENT_DIRS=<omnigent-repo>/examples/swarm`) and is read at server start (K-0011) |
| OpenClaw automations can run a command with no model (`openclaw cron add --every 2m --command-argv ... --announce`) | `openclaw cron add --help` |
| Today's babysit is a model turn every 30 min with all tools allowed (about 87 s each), plus a one-shot for the D60 watch | `openclaw cron list`, `openclaw cron get <cron-job-id>` |
| OpenClaw's gateway is its own launchd job (`ai.openclaw.gateway`); it survives an Omnigent restart | `launchctl list` |
| The wake job posts a hint to the bound coordinator while events minus acks is non-empty, retries with delays, and escalates after 3 unconfirmed hints; a hint to a session whose runner is gone starts a runner | `swarmctl` lines 4442-4776; LEARNINGS (<other-project> self-test; 006b) |
| Runner timers live in memory only; Omnigent's scheduled tasks are durable but always start a NEW session, so they are not a timer for the manager | `runner/app.py` 1036-1120; `server/scheduled/fire.py` |
| The shared attempt ledger shows open attempts of every swarm (6 open, 5 older than a day); the longest real worker of 672 closed attempts ran 3.5 h | `~/agent-skills/_shared/outcomes/attempts-2026-11.jsonl`; 074R |
| `local_server.pid` has two lines, pid and port; a host started while 6767 is busy picks another port | 074R; `local_server.py` `pick_local_port` |
| If the server dies under a running host, the host never starts a new one: it retries for about 5 min, exits 0, and launchd then leaves it stopped. A `kickstart` without `-k` does nothing while the host still runs | 074R: `cli.py:4781`, `host/connect.py:468`, `service_entry.py:38` |
| A command job's empty output is silent; printed text is delivered; **stderr is delivered too**, and the job is disabled after 10 non-zero exits in a row | 074R: OpenClaw source `server-cron.ts:590-619`, `command-runner.ts:164-169`, `auto-disable.ts:15` |
| `GET /v1/sessions/<id>` answers from the database before the host has reconnected; `GET /v1/hosts` shows `status: online` only when it has. The session list has 4,417 rows (5 pages of 1,000) | 074R |

Not provable read-only (first chunk of the plan proves it on a scratch copy): the exact stop-and-start sequence, and that a session takes a turn again after it.

## 2. The request (channel and format)

Channel: a file. `restartctl request --run RUN --why-file F --live-file G --after-file H` writes `~/agent-skills/_shared/restart/requests/<id>.json` (id `r-<UTC time>`) and appends a `requested` line (with the file's sha256) to `~/agent-skills/_shared/restart/log.jsonl`.

```json
{"schema": 1, "id": "r-20261128T051200Z",
 "run": "<run>",
 "session": "<session-id>",
 "requested": "2026-11-28T05:12:00Z", "expires": "2026-11-28T11:12:00Z",
 "why":   "one batched restart for 069-2 + 067 + 063",
 "live":  ["069-2 runner turn-start patch", "067 lean start", "063 worker sentence"],
 "after": ["re-arm the D60 watch timer: Sat Nov 28 9:00 PM PST", "check the desk re-parked its cards", "check the three changes are live"]}
```

- `why` and `live` are for you; `after` is the manager's note to itself. They are shown only by `restartctl status`, every line prefixed `| `. No program and no model ever executes or obeys these three fields, and they never travel in a wake event or an alert.
- Who can ask: only the session bound to the manager run. `request` refuses unless `OMNIGENT_SESSION_ID` is set, equals `RUN/coordinator.json`, and RUN is the `manager_run` in `restart/config.json` (written at install). It also refuses a second open request and a missing `--after-file` (it may say `none`).
- Honest limit: every program of this Mac account can already run `launchctl`. The fence stops accidents and other coordinators, not an attacker with a shell.
- `restartctl cancel` withdraws a request that is still `waiting`. After a request the manager dispatches nothing and arms an ordinary check timer; if it is still alive when the timer fires it reads `restartctl status`.
- One lock: all five commands take `restart/.lock` (flock) for their whole run, so a `cancel` or `done` can never interleave with a tick that is stopping the server.

## 3. Safety gate (checked by the tick, never by the requester)

Hard conditions; failing one ends the request as `refused` (the manager gets a wake event):

- A1 the request file's sha matches the log line; its session still equals `RUN/coordinator.json`; not expired (6 h).
- A2 authorization is on file (section 4).
- A3 the last restart ended at least 2 hours ago (one line in `config.json`; stops loops).

Quiet conditions; while one fails the request just waits for the next tick. Evidence that cannot be read counts as "not quiet", never as quiet:

- Q1 no session on the server is busy: status `running`, `waiting` or `launching` (the same set the wake job uses), read over all pages (`limit=1000`, `after=<last id>`, stop if the cursor does not move), on this tick **and** the previous one. This covers the manager itself, its workers, and every other swarm's coordinator and workers.
- Q2 no attempt opened in the last 4 hours is still open in the shared ledger, read from this month's and last month's file together (a worker that ended its turn to wait on a background job reads `idle`; K-0044, K-0045).
- Q3 what would go live is sound: `git status --porcelain` of the bundle folder is empty (run with `GIT_OPTIONAL_LOCKS=0`; a git error counts as not quiet), and Omnigent's own Python can import the host and runner, run isolated from the caller's folder and environment (`<omnigent venv>/bin/python -I -c "import omnigent.host.service_entry, omnigent.runner.app, omnigent.runner.state_reset"`). The import check catches a broken patch to the installed runner without naming any patch.
- Q4 the resume path exists: `com.swarm.wake` and `com.swarm.desk` are loaded, the wake heartbeat is fresh, and the manager run has the `restart` wake source.

Known gaps, accepted and stated on the card:
- A session can start a turn in the few seconds between the last look and the stop.
- Other coordinators lose their in-memory timers like the manager does. Because the server was quiet, no worker of theirs was running, but an idle coordinator waiting on a timer is not told. Today no run is adopted by the manager (the fleet commands are not installed yet), so today **nobody else is told**; once runs are adopted, the manager tells those and only those (section 6).

## 4. Authorization

The user's request for this design grants nothing. Card `D74` asks once:

- a (recommended; the reviewer agrees): a standing permission in the user's own sentence, stored word for word in `restart/permission.txt` (as `D5-permission.txt` is). The tick refuses when the file is missing or empty. Every restart is announced in the user's OpenClaw chat and in the manager's report, with the `live` list.
- b: a yes for every restart. The manager raises an ordinary card listing what goes live; `request --approval <answer file>` records that answer's card id and card fingerprint in the request. The tick checks, before anything else, that the answer names that card, the fingerprint equals the card on disk, the chosen option is yes, and that this pair (card id, fingerprint) was never used by an earlier request in `log.jsonl`. The answer text is logged word for word. Built only if b is chosen.
- c: keep restarting by hand.

In both a and b: OpenClaw relay messages are never an approval; an inbox answer is `verified_human: no` and a restart is a routine decision (not secrets, logins, account rights, usage resets or money), so the inbox may carry it.

## 5. Restart and verify (fixed steps, no judgement)

`restartctl tick` moves the one open request along one line: `waiting` -> `stopping` -> `starting` -> `up` -> `done`. Each arrow is one appended log line, and each state has exactly one rule, so a tick that dies anywhere is simply continued by the next one.

| State | Rule for a tick |
|---|---|
| `waiting` | Run the gate (section 3). Quiet twice in a row: read `~/.omnigent/local_server.pid`, require line 2 = the configured port and line 1 = the process listening on that port; log `stopping` with the server pid, its start time and the host pid. Nothing has been touched yet. If the pid file and the listener disagree: `refused`. |
| `stopping` | If the logged server (same pid **and** same start time) is alive: SIGTERM, wait up to 20 s, then SIGKILL, wait 5 s. Still alive: one alert, stay here, try again next tick (3 tries, then stop trying and keep the alert). A pid whose start time differs is never signalled. Once the logged server is gone and the port is free: `launchctl kickstart -k gui/<uid>/ai.omnigent.host`, log `starting`. If instead a verified new server already holds the port (the pid file names a different pid with our port, and that pid is the only listener), an earlier tick died right after its kickstart: log `starting` without a second kickstart. Any other listener counts as unknown: no signal, no kickstart, alert. Never kickstart while the old server lives (the new host would reuse it). |
| `starting` | Verify: `/health` is 200; the pid file's port is the configured port and its pid differs from the old one; `GET /v1/hosts` shows the manager session's host `online`; `com.swarm.wake` and `com.swarm.desk` are loaded. All true: log `up` and emit the wake event (section 6). Not true 5 min after the kickstart: one more `kickstart -k` (at most 2 kickstarts per request), allowed only when the old server is proven dead and the port is free or held by a verified new server. Not true at 10 min: alert (section 7) and keep verifying. |
| `up` | Wait for the manager's `restartctl done`. None after 20 min: one alert. |

The label and the pid file path come from `config.json`; the code accepts no other label. `kickstart -k` is used for every start because it works whether the old host is still running, hung, or already stopped; a plain `kickstart` does nothing while the old host runs.

Never part of the recipe: `omnigent stop` (a global off switch; after a clean exit launchd would not start the host again), `bootout`, plist edits, upgrades, deleting files, touching `com.swarm.*` or OpenClaw's gateway.

## 6. Babysit, recovery, timers

- On `up` the tick runs `swarmctl wake emit --run RUN --source restart --key <id> --data <file>`. The data is metadata only, under 900 bytes: `id`, `outcome`, `old_pid`, `new_pid`, `restarted_at`, `checks`. (The wake list cuts data at 1,000 characters, so the manager's lists are never put there.) From here the existing wake job does the waking, the retrying and its own escalation.
- The manager, woken by the count-only hint, sees the `restart` event and runs `restartctl status`, which prints `why`, `live` and its own `after` list as quoted `| ` lines. It re-arms the timers, checks in-flight items and the `live` list, tells the runs it has adopted (if any) through the fleet message command that runner timers were lost, reports to the user, then runs `restartctl done --id <id>`.
- `done` is the one closing command for every outcome: it acks the wake event, and logs `done` for an `up` request or `closed` for a `refused` or `expired` one. `done` after `up` is the proof of recovery; a status change alone is not.
- Durable timers: none are built. The `after` list is written from the manager's live timer list at request time, so nothing depends on memory surviving. (A general durable timer needs no code either: an OpenClaw one-shot `--at` running `swarmctl wake emit`, as a later option for item 026.)
- Every request ends with exactly one wake event for the manager: `up`, `refused` or `expired`.

## 7. Failure handling

| What happens | Response |
|---|---|
| OpenClaw is down or the automation is missing or disabled | Nothing is restarted. `restartctl status` shows the age of the last tick; the manager's own check timer sees it, cancels, tells the user in Omnigent. |
| The server is never quiet for 6 h | `expired`; wake event; the manager asks the user for a time. |
| The old server will not die, or the pid file does not match the listener | No kickstart. Alert line (or `refused` if nothing was touched yet). |
| Server or host not back 10 min after the kickstart (one automatic second kickstart at 5 min) | One alert line: "Omnigent did not come back after restart <id> at <PST time>. Logs: <two paths>." The tick keeps verifying and announces recovery once. |
| Server back, no `done` from the manager after 20 min | One alert line: "Omnigent is back but the manager has not resumed; open its chat and write: resume." No replacement session, ever. |
| The tick died anywhere | The next tick applies the rule of the logged state (section 5). |
| The tick itself hits an unexpected error | Caught: one log line, one alert line the first time, exit 0. |
| Mac reboot | launchd starts everything; no request is involved. |

Output contract (OpenClaw delivers everything a command job writes, including stderr, and disables a job after 10 failing exits): a tick writes **nothing to stderr** and **exits 0** in every state; output of the programs it calls is captured into `log.jsonl`. It prints to stdout only fixed lines: an alert, the one-line success notice ("Omnigent restarted <PST time> for the swarm manager, <id>; manager resumed <PST time>"), or the one-time "restart tick installed". Lines are fixed templates with ids, times and paths only. Each alert is printed once. Every successful tick ends with one `tick_ok` log row; the error alert is printed again only after a `tick_ok` has ended the previous run of failures.

## 8. What OpenClaw must never do

Unchanged from `OPENCLAW-BABYSIT.md`: never answer decision cards or approve anything for the user (secrets, browser logins, phone takeover, account rights, usage resets, spending money); never edit files under `.swarm-runs/`, never git commit, never run `swarmctl kb review-*`, never start, stop or archive sessions, never start a coordinator; messages to the manager start with `[openclaw relay, not typed by the user]`; if unclear or broken, tell the user and do not improvise fixes.

Added: the automation runs only the fixed `restartctl tick` command; OpenClaw the model never runs restart steps itself, never writes or edits anything under `restart/`, and never files a request. The 30-minute model babysit keeps its nudges and drops its restart detection and restart relay **before** the first live restart. Its instructions are in two files, both to be changed: `OPENCLAW-BABYSIT.md` in the run folder and OpenClaw's own `<openclaw-dir>/workspace/memory/<run>-babysit-instructions.md` (which holds the old server pid 68249 as its baseline).

## 9. Fit

- Wake design: one more source (`restart`) on the manager run; hints stay count-only; payload under 900 bytes; no dispatcher change.
- Decision desk (064/065): D74 and, under option b, the per-restart cards are ordinary cards read through the shared card reader; the desk re-parks its prompts after a restart by itself.
- Fleet (004/011): the batched restart (069-2 + 067 + 063) and the later chunk 7 restart are plain requests. Telling other swarms uses the fleet message command and the D5 permission and reaches adopted runs only; until the fleet rollout adopts runs, that is nobody.
- Item 026 (forgotten timers): its watcher can later become a second check in the same tick, replacing the 30-minute model turn. Not part of this build.

## 10. Rejected alternatives

| Alternative | Why not |
|---|---|
| OpenClaw model follows a runbook (today, pasted each time) | A model in the kill path; the manager's text becomes instructions for an agent with wide powers; tokens every 30 min. |
| The manager messages OpenClaw (`openclaw agent --message-file`) | Same injection path, and one agent commanding another. A file plus a fixed command needs no message. |
| The manager restarts the server from its own shell | Its runner dies in the middle; nobody verifies or wakes it (K-0011). |
| A new launchd job runs the tick, no OpenClaw | Works, but has no voice when Omnigent is down; OpenClaw already has the schedule and the user's chat. |
| OpenClaw skill or plugin | More surface than one command line. |
| Omnigent-native restart route, or durable runner timers | Needs a patch to the installed 0.18.0 release; the wake event gives the same durability. |
| Omnigent scheduled task | Starts a new session instead of waking the manager; lives inside the server being restarted. |
| `omnigent stop` then start | Global off switch, cannot be tested beside the live server, launchd will not restart after a clean exit. |
| `launchctl kickstart` alone | Leaves the old server (and old bundle) running. |
| Hashes of the 069-2 runner patch in the gate | Ties a permanent tool to one temporary patch; the generic import check (Q3) covers every installed patch. |
| The request's lists inside the wake event | Cut at 1,000 characters by the wake list; `restartctl status` shows them whole. |

## 11. Complexity budget

- 1 script `restartctl` (Python 3.9, stdlib; as built after 074-6: about 750 statements in 940 lines, so the first estimate of 350 lines was wrong by more than half), 5 commands: `request`, `cancel`, `tick`, `status`, `done`.
- 5 state items under `~/agent-skills/_shared/restart/`: `config.json`, `permission.txt`, `requests/`, `log.jsonl` (state, history and rate limit in one append-only file), `.lock`.
- 5 states on one line (`waiting`, `stopping`, `starting`, `up`, `done`) plus 4 endings (`refused`, `expired`, `cancelled`, `closed`).
- 1 OpenClaw automation (command job), 1 wake source, 1 decision card, 1 short paragraph in the manager's protocol text.
- 0 Omnigent patches, 0 new launchd jobs, 0 model turns, 0 new message formats.
- Could be removed later: Q2 (if the busy statuses prove reliable for all harnesses) and A3 (if no loop is ever seen).
