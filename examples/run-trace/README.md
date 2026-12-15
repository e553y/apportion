# Run trace: the restart tool that was rejected twice

This is the real trace of building `restartctl`, the tool that lets a coordinator ask for a safe restart of its own Omnigent server (November 27, 2026). Omnigent is the server the agents run in; the coordinator is the agent handing out work; OpenClaw is a separate scheduler that stays up during the restart.

## Ten steps

| # | Step | Who | Result | File |
|---|---|---|---|---|
| 1 | Design | Fable (Anthropic) | A request file and a check every two minutes that waits until no agent is working, restarts once, then wakes the coordinator. | [01-design.md](01-design.md) |
| 2 | Design review | Gemini (Google) | Accepted with changes: 2 blocker, 4 major, 3 minor findings. | [02-design-review.md](02-design-review.md) |
| 3 | Changes folded in | Fable (Anthropic), re-checked by Gemini (Google) | 9 of 9 findings fixed; a re-check made before reading what the designer said it had changed returned **READY**. | [03-design-fix-check.md](03-design-fix-check.md) |
| 4 | Build | Gemini (Google), 3 code chunks; Codex (OpenAI), 1 text-only chunk | Builder's tests pass: 15/15 and 31/31; scratch-host restart proven in 3.425 s, 5.513 s, and 4.030 s. Script reached 1,041 lines ([06-fix-1.md](06-fix-1.md)) against a 350-line estimate. | [04-build-chunk1.md](04-build-chunk1.md), [04-build-chunk3.md](04-build-chunk3.md), [04-build-chunk4.md](04-build-chunk4.md) |
| 5 | Check | Codex (OpenAI) | **Rejected**: wake delivery could be permanently lost, retry could run over a live server, error alerts repeated, wording was incomplete, and the scratch-host E2E failed intermittently on independent rerun. | [05-review-1.md](05-review-1.md) |
| 6 | Fix | Gemini (Google) | Builder's tests pass (15/15; 34/34 three times each under `-B` and `-I`); file reported trimmed from 1,041 to 793 lines. | [06-fix-1.md](06-fix-1.md) |
| 7 | Second check | Codex (OpenAI) | **Rejected**: four problems remained (a second start could block forever, a crash after restart left it stuck, error alerts repeated, and a safety check failed from inside the repo folder), and the trim was mostly packing (808 to 797 AST statements; 0 to 32 semicolons). | [07-review-2.md](07-review-2.md) |
| 8 | Who fixes it now? | The person | After two failed checks, the system stopped and asked on a card. The person picked the designer (Fable), not the builder (answered in the Omnigent inbox; an inbox answer is `verified_human: no`, see [01-design.md](01-design.md) §4). | [08-decision-card.md](08-decision-card.md) |
| 9 | Second fix | Fable (Anthropic) | One check of who holds the server's port (`old \| free \| new \| unknown`) closed the recovery gaps. AST statements fell 797 to 746 while physical lines rose 793 to 940 as 114 packed lines were unfolded. | [09-fix-2.md](09-fix-2.md) |
| 10 | Third check | Codex (OpenAI) | **Accepted** for rollout (the first real restart still needed the person present): 4 of 4 fixed; 15/15 and 40/40; 24 end-to-end passes (2 tests x 3 runs x 2 Python modes `-B`/`-I` x 2 working folders). | [10-review-3.md](10-review-3.md) |

Note on step 1: [01-design.md](01-design.md) was updated in place during the fold and the second fix, so it shows the final design text (including the note on the real final size).

## What the reviewer rejected

The sentences below are quoted word for word from the two rejections by Codex (OpenAI, model Terra), with cuts marked `[...]`.

First check ([05-review-1.md](05-review-1.md)):

> **Wake delivery can be permanently lost:** `restartctl` lines 771–773 and 898–902 log the terminal state before emitting; `emit_wake_event` (610–624) can fail and its result is ignored. [...] A crash in the gap or a failed emit therefore never retries, contrary to DESIGN §§5–6's recovery and exactly-one wake guarantee.

> **Scratch-host E2E failed on independent rerun:** `chunk3-B.log` reports 30 stub/control passes and E2E failure at test line 1315: old/new server PID both 22429.

A diagnostic run of the same test passed, so the failure was intermittent. The second check found a likely cause; the first run's data had been deleted, so it could not be certain.

Second check ([07-review-2.md](07-review-2.md)):

> However the fix introduces a recovery regression: when the old process is gone and a new server is listening but the host is offline or another verification fails, the port-busy check at 396–398 prevents the required five-minute second kickstart forever.

> The claimed physical shrink from 1,041 to 793 is substantially formatting: Python AST statement count is 808 -> 797, functions 54 -> 51, and semicolons 0 -> 32 (`complexity.txt`). It does not substantiate a reduction to the intent of the ~350-line complexity budget; the coordinator should assess readability and behavior, not line count alone.

> In the repository cwd, the configured installed venv's `python -c 'import omnigent.host.service_entry, ...'` fails `ModuleNotFoundError` because the checkout shadows the installed package. [...] `check_sound_quiet` at restartctl:523–525 inherits cwd and does not use `-I`; this affects production whenever OpenClaw's command cwd shadows the installed package, as well as the test.

## The trim, measured in statements

After the first fix, the second check counted Python AST statements instead of lines ([07-complexity-verify2.txt](07-complexity-verify2.txt)):

```text
before physical 1041 nonblank 910 statements 808 functions 54 semicolons 0
after physical 793 nonblank 741 statements 797 functions 51 semicolons 32
```

In the second fix, Fable ran a 13-line AST counter ([complexity.py](complexity.py)) before and after restructuring the script ([09-complexity-fix2.txt](09-complexity-fix2.txt)):

```text
pre-fix-restartctl.py physical 793 nonblank 741 statements 797 functions 51 semicolon_chars 36 lines_with_2+_stmts 114
restartctl physical 940 nonblank 821 statements 746 functions 65 semicolon_chars 5 lines_with_2+_stmts 0
```

`semicolon_chars` counts every `;` character (including inside strings), so it reads 36 where the earlier count reads 32. Statements dropped from **797 to 746** while physical lines **rose from 793 to 940** because lines holding two or more statements dropped from **114 to 0**. That finding went straight into [09-fix-2-learnings.md](09-fix-2-learnings.md): measure size in AST statements, not lines.

In the third check ([10-review-3.md](10-review-3.md)), "24 E2E passes" means 2 real scratch-host end-to-end tests x 3 runs each x 2 Python modes (`-B` and `-I`) x 2 working folders (repository checkout and parent directory) — not 24 separate tests.

## What this run shows

- The builder's tests passed, yet the reviewer found a production check that failed when run from the repository folder, and, with a new test of its own, a case where recovery never retried.
- A line-count budget rewarded packing statements onto single lines; counting AST statements caught it, and some later work items got their size limit in statements.
- When a check fails twice in a row, the loop stops and puts the decision on a card for the person instead of looping forever.

## How these files were cleaned

These files are cleaned copies of the real run reports. Home paths, account names, other local run and project names, an unrelated work item, session/host/cron/channel IDs, card fingerprints, and weekly usage state were replaced with `<placeholders>` or `[omitted]`; model names, code findings, test counts, and verdicts were left unchanged. Plans, probe scripts, diffs, other cards, scratch directories, process dumps, and raw test logs from the original run (more than 30 MB) are omitted.

## Supporting files

- [03-design-fold.md](03-design-fold.md) — Fable's finding-by-finding fold of the design review before the re-check.
- [04-build-chunk2.md](04-build-chunk2.md) — Chunk 2 (Gemini): `request`, `cancel`, `status`, and `done` (418 lines, 15/15 tests).
- [09-fix-2-learnings.md](09-fix-2-learnings.md) — Lessons written by Fable after the second fix, including measuring complexity in AST statements.
- [complexity.py](complexity.py), [07-complexity-verify2.txt](07-complexity-verify2.txt), [09-complexity-fix2.txt](09-complexity-fix2.txt) — Statement counter and before/after outputs.
