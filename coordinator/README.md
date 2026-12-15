# swarm

A native omnigent port of the swarm-loop / long-task-swarm task-orchestration
pattern. `swarm` is a **coordinator**, modeled on `examples/polly/` (a folder of
Omnigent's repository, not of this one): it writes
no code and does no investigation itself. It breaks a goal into a prioritized
todo queue, then dispatches **sequential** worker child-sessions — one at a
time, on any harness — each of which implements, validates, and reports back
through files on disk. The coordinator reviews every worker's diff, commits
it, and folds follow-ups and learnings back into the run before dispatching
the next worker.

This replaces the earlier curl/tmux `spawn-worker.sh` lane with omnigent's
native session tools (`sys_session_create`, `sys_session_send`,
`sys_read_inbox`) as the dispatch mechanism. The on-disk contract — run
directory, `todo.md`, `LEARNINGS.md`, three-file reports plus a `DONE`
sentinel — is unchanged, so a run seeded by one coordinator can be resumed by
a different one, even under a different harness.

New here? Read [the full setup](../docs/full-setup.md) first (prerequisites, install, first
run). The short version:

```sh
# from the apportion checkout, one time
./install.sh
# then from your own project
omnigent run /path/to/apportion/coordinator
```

## Layout

```
coordinator/
  config.yaml                       # the coordinator agent
  README.md                         # this file
  skills/
    swarm-protocol/
      SKILL.md                      # run dir, todo.md, dispatch/review/commit loop
      WORKER.md                     # briefing template sent verbatim to each worker
      references/
        usage-check.md              # how to read live provider budgets before routing
    long-task-swarm/
      SKILL.md                      # chunking layer for long/repetitive goals
  workers/
    deepseek-flash/
      config.yaml                   # optional fallback worker (pi harness, OpenRouter)

install.sh                          # at the repository root; installs into ${SWARM_HOME:-~/agent-skills}
skills/                             # the shared authority and the two Claude Code skills
  _shared/                          # swarmctl, procedure README, model registry and latch
  _governance/                      # optional knowledge reviewer
```

The coordinator reads `swarmctl`, the shared README and the registry from the
installed location (`$SWARM_SHARED_ROOT`, default `~/agent-skills/_shared`), not
from the repository. Run the installer before the first run; see
[the full setup](../docs/full-setup.md).

## How it works

1. **Seed.** On the first turn, `swarm` expands the user's goal into
   `GOAL.md` (the goal + an agreed done-definition) and a prioritized
   `todo.md`, inside a fresh run directory such as `.swarm-runs/<slug>/`. It
   confirms the seeded plan with the user before dispatching anything.
2. **Dispatch one worker.** For the top `[ ]` item, `swarm` renders
   `skills/swarm-protocol/WORKER.md` with the run dir and item into
   `reports/<id>/briefing.md`, then launches a worker child-session on
   whatever host/harness/model fits the item with ONE `sys_session_create`
   call whose `message` points the worker at that briefing. Any later
   `sys_session_send` must carry `args.purpose`
   (`implement|review|explore|search`) or the bundle guard denies it.
3. **Wait for `DONE`.** The worker works alone, validates for real, writes
   `synopsis.md` / `followups.md` / `learnings.md` incrementally, and creates
   an empty `reports/<id>/DONE` file as its last act. That sentinel — never a
   session status field or a "done" message — is the only proof of
   completion `swarm` trusts.
4. **Review and commit.** `swarm` reads the worker's synopsis and the actual
   diff, then commits it itself (it is the sole committer in the run) or
   re-queues the item with a sharper spec if the work is deficient.
5. **Fold learnings back.** Follow-ups become new todo items; learnings get
   curated into the run's `LEARNINGS.md` and copied into specific pending
   items' `hints:`, so later workers benefit from what earlier ones
   discovered.
6. **Repeat sequentially** until the queue is empty, only blocked items
   remain, or an iteration budget is hit — at which point `swarm` stops and
   summarizes or escalates to the user.

## Worker lanes

Worker models are not hard-coded here. Right before launch the coordinator
resolves each one from the shared registry
(`~/agent-skills/_shared/model-registry.json`, or `$SWARM_SHARED_ROOT` if you
installed elsewhere; the procedure is in that directory's `README.md`): an exact
model the user names wins verbatim, otherwise the registry's role default
applies. Cheap, mechanical items get the cheapest family member ("Luna"; the
nicknames Luna, Sol and Astra are defined in
that registry's `aliases`).

**The registry defaults are Codex-first.** Five of the seven roles default to a
`codex-native-ui` model. If you have no Codex login, edit the installed registry
(change each role's `primary` to one of its listed `alternates`, then bump
`revision`) or tell the coordinator at seed time to route to the providers you
have. The installer never overwrites your edited registry.

Ids differ per host. Resolve agent ids with `sys_agent_list`; take model ids from
the registry, `agy models` and your `claude` / `codex` CLIs, not from a document.
`sys_list_models` does not help here: this bundle sets `tools.agents: []`, so it
reports only the coordinator's own brain. For `antigravity-native-ui`, `model` is the agy model **id** from `agy models` (for
example `gemini-4-hydrogen-high`), not the display name; the server answers a
display name with a 400.

The same shared directory can carry a `swarm-knowledge.md`, the cross-run
lessons channel. It is generated by the optional reviewer and absent on a fresh
install, which the coordinator handles.

Editing these files does not change a server that is already running: it holds
a registered snapshot of this directory, refreshed only when the server starts.
Restart the server to pick up edits.

When the resolved model is unavailable, the coordinator does not switch
silently. If the user has authorized it, one fallback is the
`swarm-worker-deepseek-flash` pi worker:

```python
sys_session_create(
    config_path="coordinator/workers/deepseek-flash",  # the DIRECTORY
    # ... pass message="Read and follow <abs run dir>/reports/<id>/briefing.md"
)
```

It routes DeepSeek v4.1 Flash through OpenRouter's OpenAI-compatible API, so
`~/.omnigent/config.yaml` needs a `providers.openrouter` gateway entry
(`kind: gateway`, openai family, `base_url: https://openrouter.ai/api/v1`,
`api_key_ref: keychain:openrouter`, `models.default:
deepseek/deepseek-v4.1-flash`). The credential lives in omnigent's secret
store: store it once with `omnigent setup --no-internal-beta`, or from Python
via `from omnigent.onboarding import secrets;
secrets.store_secret("openrouter", KEY)`. Never put the key in a config file,
briefing, or report. Confirm the model actually used from the runner log line
`pi gateway routing: ... model=deepseek/deepseek-v4.1-flash`, not from
`sys_session_get_info`.

The spec sets `os_env.cwd` to `.`, the directory omnigent runs from. For a run
in another repository, copy the worker directory and point `cwd` at a directory
that contains that run dir. DeepSeek workers can end a turn before writing their
reports; if a session goes idle without `DONE`, send it a short
"continue: finish reports, then DONE" message.

## Why sequential, not parallel

Workers share the coordinator's working tree and its review/commit step;
running more than one at a time would corrupt commits and cross-contaminate
validation. `config.yaml`'s `spawn_bounds` guardrail caps dispatch tool calls
per turn accordingly. If this ever needs to parallelize, workers would need
isolated worktrees and the protocol in `skills/swarm-protocol/SKILL.md` would
need a revision — see that file's invariants section.

## Relationship to `examples/polly/`

`examples/polly/` is a folder of Omnigent's repository. `swarm` mirrors polly's shape (`spawn: true`, `claude-sdk` executor, no
sandbox, orchestration-only `os_env`) but has a different job: polly
fans out independent coding tasks to a fixed roster of CLI sub-agents and
cross-reviews each PR with a different vendor; `swarm` drives one long
todo queue through sequential, learning-compounding worker dispatches with
no fixed roster — workers are ad-hoc spawns chosen per item.

## Operations

### Shared authority

`swarmctl`, installed at `~/agent-skills/_shared/bin/swarmctl`, keeps the
attempt ledger, knowledge proposals and the model latch. Its procedures (routing,
attempts, proposals) are in the installed `_shared/README.md`. In short: seed
the registry's role defaults into the todo's `## Routing` block once; before each
launch `swarmctl attempt start` records an attempt, and the launch passes an
explicit model and an `[att:<id>]` session title. Run it with the system
`python3` (3.9 or later). Install and update it with
`./install.sh` from the repository root; use `SWARM_HOME=<abs path>` for another
location and `export SWARM_SHARED_ROOT=<abs path>/_shared` so the coordinator and
every `swarmctl` call find it.

Shared knowledge is generated by the optional reviewer after a stronger-model
meta-review; coordinators only *propose* lessons. Without a reviewer the swarm
works; `swarmctl kb status` reports `REVIEW OVERDUE` once a proposal is waiting; see
[`skills/_governance/INSTALL.md`](../skills/_governance/INSTALL.md). The reviewer calls the `claude`
CLI (`claude-opus-5-5`) and falls back to the `codex` CLI (`gpt-6-astra`); those
are its only two supported models, and `SWARM_REVIEW_MODELS` just selects or
reorders them.

### Starting the coordinator

`omnigent run /path/to/apportion/coordinator`, from your own project, is the default. To make `swarm` available in every
session of a long-lived server instead, start the server with
`OMNIGENT_BUILTIN_AGENT_DIRS=/abs/path/to/coordinator` in its environment
(several paths are separated by `:`). While registered that way,
`omnigent agent add` refuses to replace it, and bundle edits take effect only
after a server restart.

### Model latch (optional)

The bundle itself carries only the null-model guard (`swarm-null-guard:` in
`config.yaml`). The guard that refuses retired models is a server-wide policy,
named `swarm_model_latch_r<N>`, that you add yourself. Render it from your
installed latch with `python3 ~/agent-skills/_shared/bin/swarmctl guard render --allow-null`
and add it to the server config following
the server-wide policies section of `docs/POLICIES.md` in the Omnigent repository. Without
it, `swarmctl attempt start` still refuses a latched model before dispatch.

### Probe and test runs

Runs that are only a probe must not feed the live ledger and review inbox. Run
`python3 ~/agent-skills/_shared/bin/swarmctl run scratch --run <abs run dir>`
before the first `attempt start`.
That run's outcome rows and proposals then stay under `<run>/.swarm/scratch/`.
