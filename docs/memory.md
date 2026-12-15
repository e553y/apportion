# What the run keeps

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="reset-dark.svg">
  <img src="reset.svg" width="640" alt="The default soft threshold is 150k tokens. At a successful turn end, a soft reset needs a matching checkpoint and no work in flight. After a previous reset, the configured number of turns must also have passed. The default hard threshold is 250k at successful turn end, even with work in flight. A script builds a state pack from run files, reports and stored user messages from this session. It includes the goal, rules, recorded questions, messages, lesson excerpts, work in flight, open queue and recent synopses. The same session continues in a new context with room for another turn. The 60k start plus pack is an example that varies with pack size.">
</picture>

Queued messages can defer a turn-end reset. A cold wake or lost client can instead trigger a turn-start rebuild, with the incoming message replayed separately. If the pack cannot be built or stored, the managed reset is skipped. The script selects excerpts without shortening the files. The user ledger is normally outside the byte budget. The builder escapes delimiters and masks recognized secrets throughout the pack.

## What a reset keeps

Managed resets use the bundled coordinator in the [full setup](full-setup.md) and the
[managed context reset patch](../patches/0001-managed-context-reset.patch). In Claude Code alone,
the skills still record work in the run folder and Claude Code manages its own context.

The configured thresholds can vary by model. The turn-end soft reset uses a matching checkpoint
and waits for in-flight work to clear. The turn-end hard reset can carry active work into the rebuilt
context. The run folder keeps the queue and reports, so the coordinator can check the files for
work that is still underway.

For long lessons, the pack can keep the start, newest end and lines that look like rules.
The stored user-message ledger can grow across resets and is normally outside the pack’s byte budget.

## The next run

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="next-run-dark.svg">
  <img src="next-run.svg" width="640" alt="Before the first item, long-task-swarm or the bundled Omnigent coordinator can copy still-relevant lessons from a closely related run into an “Inherited from …” section of LEARNINGS.md if a close run exists. Separately, proposed machinery lessons stay hidden until a reviewer approves them for publication in swarm-knowledge.md. The coordinator reads shared lessons from the same installation when published.">
</picture>

Plain swarm-loop starts with an empty local lessons file and can read published lessons from the same installation. A clean install has no seeded lessons and can review its first proposals. The optional reviewer can promote an eligible proposal with verified user provenance, support from two independent runs, or a verified source of sufficient authority whose evidence the reviewer checked. The publishing pause applies to the author’s deployment.

The two paths serve different purposes. Local inheritance copies selected lessons into the new run
before its first item. Shared machinery lessons can reach runs in the same installation after publication.
Inheritance is a written step that the coordinator model follows, not code; plain swarm-loop
skips it and reads only published shared lessons.

## Limits

The size of the rebuilt context depends in part on how much user text the session has stored.
Whether inherited lessons improve subsequent runs has yet to be measured.

[Follow one item through the queue](architecture.md#the-loop).
