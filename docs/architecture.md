# How apportion works

## The loop

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="loop-dark.svg">
  <img src="loop.svg" width="640" alt="The coordinator sends a fresh worker a briefing for the top ready item in todo.md. The worker reads LEARNINGS.md and the hints first, does the work and checks it. It writes followups.md for new work, synopsis.md for what changed and learnings.md for lessons, then signals DONE. The coordinator reviews the reports and change. With the full setup, designs and larger builds also go to a reviewer from another maker. The coordinator commits accepted work and updates its status in todo.md. Work needing another attempt returns to the queue. The next worker starts with the updated queue and selected lessons. Lessons about the system are also proposed for other runs.">
</picture>

DONE tells the coordinator the reports are ready. The coordinator checks the change and the validation evidence before accepting it. The coordinator adds follow-ups to the queue after either outcome, and useful lessons go into the run’s LEARNINGS.md.

The coordinator and the workers pass tasks and results through files in one run folder:

```
todo.md        the queue
LEARNINGS.md   lessons, read first
reports/<item>/
  briefing.md  what it was told
  synopsis.md  what it did
  followups.md what is left
  learnings.md what surprised it
  DONE         empty; its last act
```

An item is finished when its report files and `DONE` are on disk, not when a model says so. Workers never
commit. The coordinator reads the report and the change itself, then commits or puts the item back in the
queue.

## Who checks what

- Every result is read by the coordinator before it is accepted.
- Designs and larger builds also go to a reviewer from a different maker. The registry holds the rule: the
  reviewer's maker must differ from the producer's.
- Small items are usually accepted by the coordinator alone.
- An item that fails twice stops and waits for a person.
- In my runs, pushes, logins, secrets and anything that costs money also wait for a person. That is my run
  rule, not something the code enforces.

## Budget, routing, lessons

**Budget.** Each provider gets one pace rule per week. The real usage meter of a worker's provider is read
when the worker starts and when it finishes, and the result is logged: go, hold, or will not fit. Today that
result is advice. [Worker credit and fallback](usage.md) covers the full setup’s routing policy.

**Routing.** Every item has a role and a size. A registry sets the default model per role, the run's queue
can override it, and a latch lists models that must never be dispatched. In my runs, small build items try a
cheaper model first. A ledger records how each try ended.

**Lessons.** A worker writes down what surprised it, and the next worker reads it. Coordinators can only
propose lessons shared between projects. A separate reviewer decides what is published.
[What the run keeps](memory.md) covers context resets and how a later run can reuse lessons.

A question that belongs to a person can be written as a decision card. While `deskctl` runs, the card shows
up in the Omnigent inbox with its options and recommendation ([how](full-setup.md#the-decision-inbox-optional)).

## Where things are

- `skills/swarm-loop/`: the protocol (queue, briefing, reports, review, commit)
- `skills/long-task-swarm/`: the same loop for one long repetitive task, cut into chunks
- `skills/_shared/`: the tools (`swarmctl`, `deskctl`, `restartctl`, the usage check, the registry and latch)
- `skills/_governance/`: the lesson reviewer
- `coordinator/`: the Omnigent coordinator agent
- `patches/`: the Omnigent patches and `apply.sh`
- `tests/`: tests for the tools. Tests that need Omnigent are skipped in GitHub's run, where it is not
  installed, among them the 32 model-guard checks and the desk browser test.
- `examples/run-trace/`: the cleaned trace of the restart-tool run
- `install.sh`: copies the shipped files into `~/agent-skills`; `install-desk.py` adds one more file there,
  the launchd job under `~/agent-skills/_shared/desk/`

This repository is the one source for the shipped files. The copies under `~/agent-skills` are installed
from it and are not edited in place; `install.sh` refreshes them on every run. Your own configuration is
the exception: the registry and the latch are copied only when absent and are yours to edit (see
[`full-setup.md`](full-setup.md)).

## Designed, not built

- **A second reviewer for shared lessons.** Two reviewers from different makers must agree before a lesson
  is published. Designed and reviewed. Until it exists, publishing is paused.
- **A secure browser host** and **a secrets broker**, so that models never see a real secret. Both are
  separate projects in progress. Neither is in this repository.
