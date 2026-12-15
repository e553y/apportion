# The full setup

The [quick start](../README.md#quick-start) runs the two skills in Claude Code alone. The full setup adds
an Omnigent coordinator that can start workers on several agent CLIs. That is what gives you reviews by a
model from another maker, the decision inbox and coordinator sessions that run for days.

It has run on one Mac. Read [how this relates to Omnigent](relation-to-omnigent.md) first: the patches
change files of an installed package.

## Needs

- macOS
- Python 3.9 or later, and `uv`
- `tmux` 3.3 or later: Omnigent runs the worker CLIs in it
- Claude: the coordinator itself runs on it. Omnigent picks up a signed-in `claude` CLI, or you add a
  provider with `omnigent setup`
- for reviews by another maker, a second signed-in agent CLI: `codex`, or `agy` (Antigravity)
- Node.js 22.10 or later, if you install one of these CLIs through `npm`

### What it reads

To budget, the tools read how much of each plan is used: for Codex they send the access token in
`~/.codex/auth.json` to `https://chatgpt.com/backend-api/wham/usage`; for Claude and Antigravity they run
`claude -p "/usage"` and `agy -p /usage` (for Claude, the coordinator may instead open the Usage tab of a
worker session).

## Install

From the checkout:

```sh
uv tool install omnigent==0.18.0
patches/apply.sh
./install.sh
```

1. Installs the one Omnigent release this is tested on.
2. Applies the patches. It checks the version and every hash first, and refuses what it does not
   recognise. `patches/apply.sh --check` only reports; `--revert` puts the released files back.
3. Copies `skills/` into `~/agent-skills`. Run it again after every pull. Your registry and latch are
   copied only when absent, so your edits survive.

## Make it yours

The registry and the latch are templates. Before the first start, edit
`~/agent-skills/_shared/model-registry.json` so that each role points at a CLI and model you can run. Five
of its seven roles default to a Codex model: without Codex, give each of them one of its `alternates`. Add
a latch entry only for a model you never want dispatched.

## Start

Start the coordinator agent, `swarm`, from your own project, not from the checkout:

```sh
cd your-project
omnigent run \
  /path/to/apportion/coordinator
```

It works in the folder you start it from and keeps its run folder there. (Started from the checkout,
`omnigent run coordinator/` would work on apportion itself.) Give it a goal. It writes a queue, shows it to
you, and waits for your yes before the first worker starts.

## The decision inbox (optional)

From the checkout:

```sh
python3 install-desk.py --live
```

This stages the launchd job for `deskctl` under `~/agent-skills/_shared/desk/`. Load it when you want the
inbox running, and again after you restart the Mac:

```sh
f=~/agent-skills/_shared/desk
launchctl bootstrap gui/$(id -u) \
  $f/com.swarm.desk.plist
```

The inbox talks to the Omnigent server at `127.0.0.1:6767`. `omnigent run` starts that server, or reuses
it, and takes that port when it is free. If another program holds the port, Omnigent picks another one and
the inbox does not find it.

A card is a Markdown file named after its id, in the run folder's `decisions` folder, in the format that
`skills/_shared/bin/swarm_cards.py` defines. `deskctl` reads only run folders with a wake source named
`decisions` (`swarmctl wake source add`). The shipped coordinator does neither on its own, so ask it to.
Cards show up in the Omnigent inbox, and your answer is saved in the `answers`
folder inside `decisions`.

## Undo

If you loaded the inbox, unload it first:

```sh
launchctl bootout \
  gui/$(id -u)/com.swarm.desk
```

Then, from the checkout, put the released files back, uninstall, and remove the two skill links:

```sh
patches/apply.sh --revert
uv tool uninstall omnigent
d=~/.claude/skills
unlink $d/swarm-loop
unlink $d/long-task-swarm
```

`~/agent-skills` holds your ledger and lessons as well as the installed files. Remove it by hand if you
want them gone.
