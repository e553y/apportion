# Shared swarm authority

Use `$SWARM_SHARED_ROOT` (absolute) or `~/agent-skills/_shared`. Read this
README, `model-registry.json` and generated `swarm-knowledge.md` once at seed.
The operator owns the registry and `model-latch.json`; coordinators propose
changes and never edit either. Knowledge is published by the meta-review
pipeline; never edit, merge, or accept shared lessons yourself.

## 1. Routing in todo.md

At seed, resolve registry role defaults and aliases once into `## Routing`:

```markdown
## Routing
info-gathering: codex-native-ui / gpt-6-luna # registry r2
implementation: codex-native-ui / gpt-6.1-sol # registry r2
analysis: codex-native-ui / gpt-6.1-sol # registry r2
planning: codex-native-ui / gpt-6-astra # registry r2
review: claude-native-ui / claude-sonnet-5-5 # registry r2
final-review: claude-native-ui / claude-opus-5-5 # registry r2
mechanical: codex-native-ui / gpt-6-luna # registry r2

## [ ] 004 — Example item
role: implementation
size: M
worker: claude-native-ui / claude-opus-5-5, reasoning high # user: "use opus for this fix"
```

When the user says anything about models, harness or effort, edit `todo.md`
in the same turn, before anything else: run-wide rules change matching
Routing lines and any affected pending item overrides; one-off rules change
only that item's `worker:` line. Preserve the user's words in a trailing
comment. The newest applicable user rule wins within its scope. At dispatch
use the item's `worker:` line, else the Routing line for its `role:`. Do not
re-read the registry or another rules file per dispatch. Unknown or ambiguous
names require clarification; never guess or silently switch after a failure.
Only use a fallback the user authorized when its specified trigger occurs.

**Out of credit: `equivalence` tiers.** The registry's `equivalence.tiers`
pair interchangeable models across providers (frontier: claude-fable-5-2 /
gpt-6-astra; strong: claude-opus-5-5 / gpt-6.1-sol; balanced:
claude-sonnet-5-5 / gpt-6.1-terra; fast: claude-haiku-5-5 / gpt-6-luna; each
with a benchmark-placed Gemini member and a confidence). This is a fallback
only: use it when the chosen model's provider is out of credit (usage or quota
limit, exhausted credit, or the user says so), never for other failures,
never to save cost and never as a routing default. It never overrides a
user-named model: pause that item and ask, or wait for the reset. Prefer the
same-tier partner on the other non-Google provider, then the Gemini member
unless its confidence is UNCLEAR (that needs the user's OK). Keep the effort,
keep verifier family different from the producer's, and record the swap as
`equivalence.record` says; restore the first choice when credit is back.
The equivalence rule is standing permission for eligible out-of-credit swaps;
the latch is separate. When an item waits for a usage reset, record the
reported quota reset time in its todo.md item and set one timer just after it.
After a managed context reset, do not set a second timer if the state pack
lists this one; if the pack has a timer list without it, set it again from
the recorded time even though the item is not in flight (if that time has
passed, re-read usage now). On firing, re-read the relevant usage
windows: if still dry, record the new reported reset and set one new timer;
if credit is back, restore the first choice. Use a reported quota reset, not
an arbitrary swarm_usage.py retry verdict, which can reflect pace holds.

Aliases use the longest complete version phrase: "opus 5 5" resolves to
`claude-opus-5-5`; bare family names use `aliases.latest_family`. Exact older
models remain exact unless latched. A latched request is refused even when
user-named: explain the latch, update the affected routing to its declared
successor, and proceed with that successor. Only the operator can unlatch.
Never pass a null, empty, or omitted model on an agent-id launch.

## 2. Dispatch and acceptance

Let `CTL="$SWARM_SHARED_ROOT/bin/swarmctl"` after setting the absolute root
(default `~/agent-skills/_shared`). Use Python 3.9 or later.

```sh
python3 "$CTL" kb status
python3 "$CTL" kb check --run /absolute/run
python3 "$CTL" attempt start --run /absolute/run --item 004 --role implementation --size M --harness codex-native-ui --model gpt-6.1-sol --effort high --requested 'worker: codex-native-ui / gpt-6.1-sol, reasoning high' --choice-basis item --coordinator claude-sonnet-5-5
```

`--choice-basis` is `user`, `item` or `registry`. When the user named a latched
model and you dispatch its declared successor, record it as `--choice-basis
latch --requested-by-user <the model they named>`: the ledger then stores
`requested_by_user`, `latched_to` and `latch_entry` instead of crediting the
user with a model they did not choose (start refuses a model other than the
declared successor).
`start` refuses null/latched models and a second open attempt on that item.
Read any KB delta it prints and apply it to pending items before dispatch.
Take `ATTEMPT_ID=…` from stdout. Render the briefing fresh from WORKER.md,
include the attempt id in its header, and use `[att:<id>]` in the child
session title. Pass model and effort at creation; then link the identity:

```sh
python3 "$CTL" attempt link --run /absolute/run --attempt ID --session SESSION
python3 "$CTL" attempt close --run /absolute/run --attempt ID --outcome accepted --basis diff_read,tests_run --judge claude-sonnet-5-5
python3 "$CTL" attempt amend --run /absolute/run --attempt ID --late-defect --note 'later item found a defect'
```

`DONE` closes a report packet; acceptance requires reading the diff/artifact
and actual validation output. Close every attempt including launch failures.
Outcomes: accepted, accepted_with_fix, rejected, blocked, cancelled,
infra_failed. Use accepted_with_fix if you repaired it. Basis is a comma list
of diff_read, tests_run, artifact_read, verifier_agent, user_confirmed, none;
accepted outcomes require a real basis. Role is one of the seven Routing
roles; size is S/M/L. Costs are joined later from usage sources, never guessed
or typed by coordinators. Run `swarmctl run audit --run /absolute/run` on
resume and exit; reconcile every gap. Ledgers and KB receipts survive handoff.

`cost-join` also records `model_provenance` per attempt: Codex sessions are
checked against their rollout (`turn_context.model`, `model_reroute` events)
→ `rollout` / `rollout-rerouted`; without a unique readable rollout the result
is `label-only` (omnigent's Codex `by_model` is the configured label, not an
observation). Other harnesses are `harness-reported`. Worker self-report is
never evidence of the model.

**Probe and test runs** must not write the live ledger or review inbox. Before
the first `attempt start`, run `swarmctl run scratch --run /absolute/run` (or
set `SWARM_SCRATCH=1` for every call): outcome rows, the run index, cost rows
and proposals then stay under `<run>/.swarm/scratch/`. For a fully separate
sandbox instead, point `SWARM_SHARED_ROOT` and `SWARM_GOV_ROOT` at copies.

## 3. Shared lessons: propose, never merge

At Phase 0 read published knowledge once, run `kb status` and `kb check`.
If status says REVIEW OVERDUE, tell the user. `attempt start` checks the
published revision on every dispatch and prints only changed entries.
Apply NEW/CHANGED lessons; stop applying RETIRED ones. Unchanged is one line.

During every report review curate task lessons in the run's LEARNINGS.md
and pending hints. For each `[machinery]` lesson, propose through the CLI:

```sh
python3 "$CTL" kb propose --run /absolute/run --attempt ID --item 004 --lesson 'Use absolute run paths in briefings.' --scope 'all coordinators' --evidence 'report path and observed result' --source-ref reports/004/learnings.md:3 --verified
```

Worker origin/model are derived from the attempt ledger. Use `--origin
coordinator --coordinator MODEL` for your own observations; use `--origin
user --quote 'verbatim words'` for explicit transferable user lessons.
Do not dedupe against known lessons: independent runs proposing the same
mechanism are evidence. Mark verified only after checking evidence. Keep
lessons <=400 characters. Never propose secrets, task facts or one-run
permissions. Model changes use `--kind registry` or `--kind latch`; skill and omnigent
defects use the default lesson kind and are routed by the meta-reviewer.

Proposals remain hidden until a stronger scheduled reviewer promotes them.
Coordinators never inspect pending candidates or make them guidance for
other runs. Status reveals counts and review liveness only. At exit close
attempts, propose lessons and audit; there is no exit merge. The generated
frontier is descriptive reviewer/operator evidence, never a routing input.

A latched request must change the executable model field in the affected
todo `worker:` or Routing line to its declared successor immediately. Keep
the retired requested name only in the trailing user quote/comment; never
leave a retired executable model with a comment saying to use another one.

## 4. Running a review by hand

For an operator or reviewer running `kb review-prepare` / `kb review-apply`
outside the scheduled job (coordinators never do this):

- Print `len()` of each lesson text before the dry run; anything over 400
  characters is refused, so shorten it first.
- One user quote can back several entries: file one `kb propose --origin user
  --quote '…'` per entry rather than attaching one proposal to several.
- `review-prepare` takes the whole inbox, including other runs' proposals.
  Plan a default disposition for everything you did not come for, and stop if
  a proposal you expected is missing.
- Use `{"action": "defer", "proposal_ids": [...]}` for proposals you are not
  reviewing in this pass: `review-apply` writes them back to the inbox
  unchanged so `kb status` still counts them as awaiting meta-review without
  promoting, rejecting, or creating candidates.
- Pass `--verified` only when you opened the evidence yourself.
