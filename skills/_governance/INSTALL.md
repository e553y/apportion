# Operator installation (not coordinator instructions)

Install `skills/_shared` as described in the repository README. Preserve any
existing operator-owned registry/latch and migrate existing published lessons
with `swarmctl kb seed --file seed.json`; never seed twice into an existing store.

```sh
mkdir -p "$HOME/agent-skills/_governance/bin"
cp skills/_governance/authority.json "$HOME/agent-skills/_governance/authority.json"
cp skills/_governance/REVIEWER.md "$HOME/agent-skills/_governance/REVIEWER.md"
cp skills/_governance/bin/kb-review.sh skills/_governance/bin/kb_review.py "$HOME/agent-skills/_governance/bin/"
chmod +x "$HOME/agent-skills/_governance/bin/kb-review.sh"
python3 "$HOME/agent-skills/_shared/bin/swarmctl" kb render
"$HOME/agent-skills/_governance/bin/kb-review.sh"
```

Verify reviewer launch flags against the installed CLIs and run a real fixture
on both configured reviewer routes before loading a schedule. The driver uses
tool-free Claude JSON, or read-only Codex with shell/apps/plugins/agents disabled.
It writes decisions itself, opens only bounded cited evidence within proposal
run roots, and applies through the CLI. No approval prompts are auto-answered.
If evidence cannot be opened, the reviewer must leave the entry a candidate.

The default reviewer is `claude-opus-5-5`, with `gpt-6-astra` fallback. Default
calendar is Monday and Thursday 06:30 local. On macOS, expand `__HOME__` in the
plist template to the actual absolute home path, lint it, install under
`~/Library/LaunchAgents/com.swarm.kb-review.plist`, and bootstrap it in your GUI
domain. Verify `launchctl print gui/$(id -u)/com.swarm.kb-review` after loading.
Boot out that service to remove the schedule. Do not copy a host-specific plist
without replacing its paths. On other systems use a scheduler that preserves
the same PATH and whole-job lock semantics.

`SWARM_SHARED_ROOT` and `SWARM_GOV_ROOT` must be absolute. For fixtures set both;
the default governance root is the sibling `_governance` of the shared root.
For standalone transcript usage, optional `SWARM_CLAUDE_PROJECTS_ROOT` and
`SWARM_CODEX_SESSIONS_ROOT` point to the corresponding native transcript trees.
Unknown dollar costs remain null; prices are never inferred.
