# D75 — Who fixes the restart tool after it failed its check twice?
run: <run>
asked: 2026-11-27T19:02:40Z
checked: 2026-11-27T19:02:40Z
blocks: 074-6
stakes: normal
topic: omnigent-restart

## Background
The restart tool (the command OpenClaw would run every 2 minutes to restart Omnigent safely) was built by Gemini and checked by Codex Terra. Terra rejected it twice in a row. The first round of problems is fixed, but four remain:
- a second start attempt is blocked forever when a new server is already up but its host has not reconnected,
- a crash right after the start command leaves the tool stuck,
- error alerts can still repeat during one run of failures,
- one safety check fails when the tool runs from inside the omnigent folder (this was also why the test was flaky).

Gemini's claimed size cut (1,041 to 793 lines) was mostly packing lines together; the real logic barely shrank. Nothing is installed and nothing live was touched. Usage now: [weekly usage percentages omitted].

## Options
- a) Gemini fixes it again. Consequence: cheapest; it has missed problems in both rounds, so a third check is likely to find more.
- b) Fable, who designed the tool, fixes the four problems and simplifies its own design where it can. Consequence: [usage omitted]; most likely to end the back and forth.
- c) Codex Sol 6.2 fixes it. Consequence: strong builder, but [usage omitted], so other swarms may run short.

## Recommendation
b. Fable knows why each rule exists, so it can fix the state handling and cut real complexity at the same time. Codex Terra checks the result either way.

## Blocked until answered
The next fix pass (074-6), then the install steps.

## If no answer
Nothing runs on the restart tool; restarts stay by hand. [omitted]

## How to answer
"a", "b" or "c".

## Controls
- one: Which option? = a | b | c

## Sources
- reports/074V2/REVIEW-2.md (the four open problems), reports/074V/REVIEW.md (the first round), reports/074-5/synopsis.md (the fix pass)

## Answer
Which option? -> b
(Omnigent inbox, answer file decisions/answers/a-D75-<card-sha>-<id>.md, card_sha <card-sha> matched, verified_human: no)
