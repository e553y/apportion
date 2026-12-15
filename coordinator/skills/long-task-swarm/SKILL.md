---
name: long-task-swarm
description: Chunk a long repetitive task into sequential Omnigent worker sessions whose learnings compound across independently committable slices.
---

# Long-Task-Swarm

This skill is the chunking layer over the local
[swarm-protocol](../swarm-protocol/SKILL.md). Read that protocol for the run
directory, todo format, worker report contract, DONE sentinel, review cycle,
and invariants. Use its [WORKER.md](../swarm-protocol/WORKER.md) template.

## Phase 0 — prior-run learnings bootstrap

First read shared README, registry and generated knowledge once from
`$SWARM_SHARED_ROOT` (absolute) or `~/agent-skills/_shared/`. Seed todo Routing
from role defaults, give each item role and size, then `swarmctl kb status`
and `kb check --run RUN`. Tell the user if review is overdue. User model,
harness and effort statements edit the relevant todo lines immediately,
preserving their words. Never merge shared knowledge or inspect candidates.

Then, before seeding the queue, check `<repo>/.swarm-runs/` for a closely related
run. For plausible matches, read only the opening of `GOAL.md`; if related,
read its `LEARNINGS.md` and curate still-relevant tooling truths, environment
traps, fixture facts, and sizing decisions into the new run's `LEARNINGS.md`
under `## Inherited from <slug> (<date>)`. If none is related, record that in
one line. Keep this phase cheap: one directory listing and at most a couple of
short reads.

## Check provider budget

Before choosing worker models or harnesses, read
[usage-check.md](../swarm-protocol/references/usage-check.md) and check the live Claude
and Codex budgets. When weekly windows are roughly half spent, prefer the
registry's cheapest suitable role default (Luna family) and reserve
Sonnet/Sol for items that need them — a budget preference never overrides an
applicable todo Routing or item worker override. At dispatch use those
lines, run `swarmctl attempt start` and read its KB delta; title and briefing
include the attempt id, explicit model at creation, then `attempt link`.
Explain latched requests and use their successor, recording the attempt with
`--choice-basis latch --requested-by-user <model the user named>`. Recheck
after substantial usage or a quota failure; record percentages and resets,
never credentials.

## Phase 1 — choose a chunking strategy

Find the repeating unit of work (screen, route, module, endpoint, table, or
similar). A valid strategy satisfies all four conditions:

- **(a) Repeats** across many instances of the task.
- **(b) Transfers learnings** so one chunk makes later chunks cheaper.
- **(c) Fits one worker**, including its validation.
- **(d) Commits independently** so each reviewed slice leaves a sound tree.

Enumerate the actual chunk instances with a cheap scan and order them by
importance and unblocking value. Write `GOAL.md` with the task, done-definition,
the chosen unit, why it satisfies (a)-(d), and the enumeration source. Write
one standard swarm-protocol item per chunk in `todo.md`, including `spec:`,
`validate:`, `role:`, `size:`, `worker:`, and `hints:`. Confirm the strategy and chunk list with
the user before dispatching worker #1.

## Phase 2 — adaptive sizing checkpoint

Run the swarm-protocol coordinator loop: dispatch one item with ONE
`sys_session_create` call whose `message` points at the rendered briefing
(protocol step 3; any later `sys_session_send` needs `args.purpose`), wait for
Omnigent notifications via `sys_read_inbox`,
verify the on-disk `DONE` sentinel and reports, review the diff, commit only as
coordinator, record `swarmctl attempt close` with outcome/basis, fold follow-ups,
and curate learnings. Use `kb propose` for machinery lessons; never dedupe
independent proposals or publish unreviewed guidance. End each item close with
`swarmctl checkpoint --run RUN_DIR`; at each dispatch and poll pass run
`swarmctl panes reap --run RUN_DIR` (dry run unless the user enabled
`--apply`). Bind the run once at seed (`swarmctl run bind`), and after any
context rebuild follow the protocol's "After a context rebuild"; panes
follow its "Worker session lifecycle"; external wakes follow its "External
wakes" (run `swarmctl wake pending --run RUN_DIR` at the end of every turn).

After each review, before the next dispatch, assess chunk size. Split remaining
`[ ]` items when workers time out, leave validation incomplete, or repeatedly
report unfinished work. Merge adjacent remaining items when workers finish
very quickly with no useful learnings and coordinator overhead dominates.
Never resize `[x]` or `[~]` items. Record each decision and its evidence in
`LEARNINGS.md` under `## Sizing decisions`. Changing the chunking unit itself
requires reseeding and user confirmation.

## Exit

Stop when no `[ ]` or `[~]` items remain, only `[!]` items remain and require
escalation, or the iteration budget is reached. Summarize the final chunk-size
calibration so a future run can inherit it during Phase 0. Close attempts,
propose lessons and run `swarmctl run audit --run RUN`; no exit merge.

A latched request must change the executable model field in the affected
todo `worker:` or Routing line to its declared successor immediately. Keep
the retired requested name only in the trailing user quote/comment; never
leave a retired executable model with a comment saying to use another one.
