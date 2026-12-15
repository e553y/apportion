# How apportion relates to Omnigent

[Omnigent](https://github.com/omnigent-ai/omnigent) is an open-source agent server by Databricks, licensed
Apache-2.0. apportion is not affiliated with or endorsed by Databricks or the Omnigent project.

## What is whose

**Omnigent's:** the server, the runner, the harnesses for the agent CLIs and the web UI. You install it
from its own release. None of it is copied into this repository.

**Here:** the two skills, the tools under `skills/_shared/`, the lesson reviewer, the coordinator agent in
`coordinator/`, the tests and the patches. All of it is my work except the context and removed lines inside
the patch files, which are Omnigent source.

There is no git relation between the two repositories, and no upstream remote.

## The tested version

Tested on Omnigent 0.18.0 with the patches applied. That is the only combination that has run.

- Not tested on an unpatched 0.18.0. The coordinator agent relies on the managed context reset and on the
  session id in its tool shell, and both come from the patches.
- Not tested on any later release. Upstream was at 0.26 development builds on Dec 13, 2026.

## The patches

`patches/` holds five patch files against the released 0.18.0 package, one per change. Together they
change 13 files: 12 edited and 1 new. Each header names the base release, says the files were modified,
and carries the hash of every file before and after.

`patches/apply.sh` has three modes: `--check`, `--apply` and `--revert`. It refuses any Omnigent version
other than 0.18.0, and it refuses a file that is neither the released one nor the patched one. It checks
every hash before it writes anything.

Paths below are under `omnigent/`.

### Managed context reset

When a coordinator session that runs for days fills up, the runner replaces its conversation with a state
pack built from the run folder, instead of a summary written by a model.

| File | Lines | What it does |
|---|---|---|
| `runner/state_reset.py` | new, 1,447 | The reset. |
| `runner/app.py` | +96 | Wires it into the runner and remembers pending timers, so the state pack can list them. Also passes on the start-up setting of the third change. |
| `runner/tool_dispatch.py` | +58 | Records each timer a session sets. |
| `runtime/harnesses/process_manager.py` | +24 | Lets the runner ask whether a session's process is still alive. |
| `entities/conversation.py` | +3 | One optional field that marks a stored item as a reset record. |

### Session id in tool shells

| File | Lines | What it does |
|---|---|---|
| `inner/os_env.py` | +19 −1 | A shell command can be given extra environment variables. |
| `runner/tool_dispatch.py` | +3 | Sets `OMNIGENT_SESSION_ID` in `sys_os_shell`, so `swarmctl` and `restartctl` know which session called them. |

### Shorter Claude start-up, and turn telemetry

| File | Lines | What it does |
|---|---|---|
| `inner/claude_sdk_executor.py` | +55 −1 | A coordinator can start with only Omnigent's own tool servers loaded. Each turn reports its API calls, the cache reads of its first call, and whether history was replayed. |
| `runtime/harnesses/_scaffold.py` | +3 | Passes those three values on. |
| `server/schemas.py` | +9 | Declares the three fields. |

### Antigravity: a typed draft that was never sent

| File | Lines | What it does |
|---|---|---|
| `harnesses/antigravity_native/bridge.py` | +14 −2 | The bridge recognises a typed draft when the terminal wraps it across lines or scrolls it. Before, delivery failed and Enter was never pressed. |

### Antigravity: idle readers that kept the runner busy

| File | Lines | What it does |
|---|---|---|
| `harnesses/antigravity_native/reader.py` | +112 −51 | Connection retries back off, and polling slows down while a session is idle. |
| `inner/terminal.py` | +28 | A terminal cancels its reader when it closes. |
| `runner/native/orchestration.py` | +14 | Does not attach a reader to a terminal that was removed during start-up. |

The patches do not touch Omnigent's web UI.

## What happens to these changes

The two Antigravity changes are plain bug fixes. Upstream has fixed the draft bug, in `d6c6994e6` (#12829),
first released in v0.23.0, so patch 0004 is needed only before that version. It does not cover a
background-task panel under the input box: with the patch, 0.18.0 still does not send such a message. The bug
behind patch 0005, the idle readers, is open upstream as #14317. I plan to offer the other three changes as well,
against upstream's current code. Each patch is dropped once the version I run includes it.

An older set of changes, made in July against a much earlier Omnigent, is not carried here. Tested against
upstream's code of Nov 23, it no longer applied on 28 of its 33 files.

## License

This repository is Apache-2.0, the same license as Omnigent. Because the patch files contain lines of
Omnigent source, `NOTICE` quotes Omnigent's own notice, unchanged, for those files.
