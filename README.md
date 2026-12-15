# apportion

A queue for long coding work: one fresh agent per item, review by a model from another maker, a person holding the keys.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/memory-dark.svg">
  <img src="docs/memory.svg" width="640" alt="In the first illustrative run, the coordinator’s context grows and drops three times as state packs replace it. The related run shows one reset. At a successful turn end, a soft reset needs a matching checkpoint and no work in flight. After a previous reset, the configured number of turns must also have passed. Closed items can add lessons to the run folder. Those lessons survive context resets. When long-task-swarm or the bundled Omnigent coordinator finds a closely related prior run, it can select earlier lessons for the new run.">
</picture>

The curves illustrate a bound coordinator in the [full setup](docs/full-setup.md). At a successful turn end, a soft reset needs a matching checkpoint and no work in flight. After a previous reset, the configured number of turns must also have passed. When long-task-swarm or the bundled Omnigent coordinator finds a closely related prior run, it can select earlier lessons for the new run. [How it works](docs/memory.md)

The code in this repository was written by coding agents running under this system. I designed, directed and verified it.

It ships as two Claude Code skills ([quick start](#quick-start)) and an optional fuller setup on Omnigent.

## How it works

A task too long for one agent session becomes a queue of small items. Each item goes to a fresh worker, one
at a time, and every worker starts with the lessons the earlier ones wrote down. Coordinator and workers
hand off work and results through files in one run folder. An item is finished when its report files and an
empty `DONE` file are on disk, not when a model says so.

The coordinator reads each report and diff before accepting it. Designs and larger builds then go to a
reviewer from a different maker. Small items usually do not. An item that fails twice stops and waits for a
person. In my runs, pushes, logins, secrets and anything that costs money stay with me too, and a question
for me can go to one inbox as a card with options and a recommendation.

- **Budget.** A worker's provider meters are read when the worker starts and finishes, against one pace rule
  per week. Today the result is advice: it is logged and does not block a start. [When worker credit runs out](docs/usage.md).
- **Routing.** Every item has a role and a size. A registry sets the default model per role, the run's queue
  can override it, and a latch lists models that must never be dispatched. In my runs, small builds try a
  cheaper model first.
- **Lessons.** A worker writes down what surprised it and the next worker reads it. Between projects, 31
  lessons are shared. They were last published on Nov 23, and publishing has been paused since Nov 25.

## An example: it built its own restart tool

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/restart-story-dark.svg">
  <img src="docs/restart-story.svg" alt="Ten steps. Fable designs a restart tool, Gemini reviews the design and builds it. Codex rejects the build, Gemini fixes it, Codex rejects it again. The person gives the next fix to the designer. Fable fixes it and Codex accepts it.">
</picture>

That is how this system built the tool that restarts its own server. The builder's tests were green both
times Codex said no. The second time, the reported trim was mostly lines packed together. After two failed
checks the system stopped and asked me. I gave the fix to the designer: the code went from 797 to 746
statements, and the third check passed. The cleaned trace of that run is in
[`examples/run-trace/`](examples/run-trace/).

## Quick start

The two skills run in Claude Code alone. No Omnigent, no patch.
Needs: git, Python 3.9 or later and a signed-in Claude Code (tested on macOS).

```sh
git clone \
  https://github.com/e553y/apportion
apportion/install.sh
```

Then open Claude Code in the repository you want to work on and type `/swarm-loop <your goal>`. It writes
a queue, shows it to you, and waits for your yes before the first worker starts. In this mode the
workers are Claude Code subagents on Claude models, and the coordinator reviews their work itself. Reviews
by another maker and the decision inbox need the full setup: [`docs/full-setup.md`](docs/full-setup.md).

## What is real today

As of Dec 15, 2026, on one Mac:

- The loop, with an Omnigent coordinator and workers on Claude Code, Codex and Antigravity. The ledger
  holds more than 1,700 worker starts since Nov 13.
- `swarmctl`: the ledger, the registry and latch, lesson proposals, wake-ups for coordinators, and state
  packs built from the run folder without a model.
- `deskctl`, the decision inbox, as a background job.
- `restartctl`, the tool from the story above, run every two minutes by an external scheduler.
- Tests for these tools in `tests/`, run on every push.

Designed, not built: a shared lesson would need two reviewers from different makers to agree before it is
published. See [`docs/architecture.md`](docs/architecture.md).

Limits:

- One Mac, one person. The full setup is macOS only: its background jobs and restart tool use launchd.
- Most rules are written protocol that the coordinator model follows. Code enforces the model latch, the
  ledger's records and the patch hashes, not reviews, tests or judgment.
- Whether the lessons make later runs better is not measured.

## Omnigent

The full setup runs on [Omnigent](https://github.com/omnigent-ai/omnigent) 0.18.0 with the patches in
`patches/`, one file per change. Unpatched 0.18.0 and later releases are untested. Two of the changes fix
bugs in the Antigravity harness: Omnigent fixed the unsent-draft one in v0.23.0, and the idle-reader one is
open there as issue #14317. What is whose, and every change file by file:
[`docs/relation-to-omnigent.md`](docs/relation-to-omnigent.md). apportion is not affiliated with or
endorsed by Databricks or the Omnigent project.

## License and history

Apache-2.0, the same license as Omnigent. `NOTICE` carries Omnigent's own notice for the patched files.
The history starts with the public release. An earlier version of the two skills is at
[`e553y/long-horizon-task-skills`](https://github.com/e553y/long-horizon-task-skills) (MIT). It is no longer updated.
