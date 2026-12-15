#!/usr/bin/env python3
"""End-to-end checks for state-pack sections: pending user decisions (section 1a,
never shrunk by the ladder), short-answer context in the voice ledger, absolute
swarmctl paths on every builder-written command line, section 10 reset metadata,
and USER-RULES.md checkpoint staleness detection. Throwaway roots only.

Usage: python3 -I test_state_pack_sections.py [workdir]"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_CTL = ROOT_DIR / "skills/_shared/bin/swarmctl"

S1 = "d4" * 16
S2 = "e5" * 16
Q = "Pick thresholds for new runs: (a) spec defaults, (b) phase-1 numbers, (c) host env. Recommended (a)."


def run(CTL, work, check):
    work = Path(work).resolve()
    if work.exists():
        shutil.rmtree(work)
    shared = work / "_shared"
    (shared / "outcomes").mkdir(parents=True)
    (shared / "model-registry.json").write_text(json.dumps({"revision": 2, "role_defaults": {}}), encoding="utf-8")
    (shared / "model-latch.json").write_text(json.dumps({"revision": 1, "latched": []}), encoding="utf-8")
    (shared / "swarm-knowledge.entries.json").write_text(json.dumps({"schema": 1, "entries": {
        "K-0001": {"id": "K-0001", "section": "Other", "lesson": "Fixture lesson."}}}), encoding="utf-8")
    (shared / "swarm-knowledge.rev.json").write_text(json.dumps({"revision": 4}), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SWARM_", "OMNIGENT_"))}
    env.update(SWARM_SHARED_ROOT=str(shared), SWARM_GOV_ROOT=str(work / "_gov"), SWARM_CHAT_DB=str(work / "none.db"))
    ABS = str(Path(CTL).resolve())

    def ctl(*args, expect=0, extra_env=None):
        p = subprocess.run([sys.executable, str(CTL)] + [str(a) for a in args],
                           env=dict(env, **(extra_env or {})), capture_output=True, text=True)
        if expect is not None and p.returncode != expect:
            raise AssertionError("exit %d (wanted %d) for %s\n%s\n%s" % (p.returncode, expect, args[:4], p.stdout[-500:], p.stderr[-500:]))
        return p

    def guarded(name, fn):
        try:
            fn()
        except Exception as exc:
            check(name, False, repr(exc)[:300])

    def mkrun(name, todo):
        r = work / "runs" / name
        r.mkdir(parents=True)
        (r / "todo.md").write_text(todo, encoding="utf-8")
        (r / "GOAL.md").write_text("Goal of %s.\n" % name, encoding="utf-8")
        for iid in ("001", "002"):
            d = r / "reports" / iid
            d.mkdir(parents=True)
            (d / "synopsis.md").write_text("Synopsis %s.\n" % iid, encoding="utf-8")
            (d / "DONE").write_text("", encoding="utf-8")
        return r

    def pack(r, *extra, expect=0, extra_env=None):
        p = ctl("state-pack", "--run", r, *extra, expect=expect, extra_env=extra_env)
        st = [l for l in p.stderr.splitlines() if l.startswith("STATE_PACK_STATS ")]
        return p.stdout, (json.loads(st[-1][17:]) if st else {}), p

    def sec(text, head):
        i = text.find("\n## %s " % head)
        if i < 0:
            return ""
        j = re.compile(r"\n## (\d+a?)\. ").search(text, i + 1)
        return text[i:j.start() if j else len(text)]

    TODO = ("# todo\n## Routing\n- implementation: sol\n\n"
            "## [x] 001 — first\n- worker: x\n\n## [x] 002 — second\n- worker: x\n\n"
            "## [ ] 003 — third\n- worker: x\n\n"
            "## Pending user decisions\n- (2026-11-23) " + Q + "\n\n"
            "## Notes\n- keep this note\n")

    # ── 1. pending user decisions: section 1a, verbatim, not duplicated, never shrunk by the ladder ──
    def t_pending():
        r = mkrun("pend", TODO)
        out, st, _ = pack(r)
        s1a = sec(out, "1a.")
        check("pending decisions: section 1a holds the Pending user decisions text verbatim",
              Q in s1a and "## 1a. Pending user decisions" in out, s1a[:300])
        check("pending decisions: section 1a comes before section 2 (prominent)",
              0 < out.find("## 1a.") < out.find("## 2. Goal"))
        s7 = sec(out, "7.")
        check("pending decisions: not repeated in section 7, which points to 1a and keeps the other notes",
              Q not in s7 and "shown in section 1a" in s7 and "keep this note" in s7, s7[-400:])
        check("pending decisions: stats carry pending_decisions_bytes",
              st.get("pending_decisions_bytes", 0) > len(Q), st.get("pending_decisions_bytes"))
        many = TODO.replace("## [ ] 003", "".join("## [x] %03d — closed item with a long title %s\n- worker: x\n\n" % (i, "t" * 90)
                                                   for i in range(100, 250)) + "## [ ] 003")
        rm = mkrun("pendmany", many)
        out2, st2, _ = pack(rm, "--budget-bytes", "8000")
        check("pending decisions: deep in the ladder (budget 8000, level >= 4) section 1a is still complete",
              st2.get("level", 0) >= 4 and Q in sec(out2, "1a."), (st2.get("level"), st2.get("within_budget")))
        r2 = mkrun("pend3", TODO.replace("## Pending user decisions\n- (2026-11-23) " + Q + "\n\n", "").replace(
            "## [ ] 003 — third\n- worker: x\n", "## [ ] 003 — third\n- worker: x\n### Pending user decisions\n- Q3 only here\n"))
        out3, _, _ = pack(r2)
        check("pending decisions: a ### Pending user decisions heading inside an item is shown in 1a too",
              "Q3 only here" in sec(out3, "1a."))
        r3 = mkrun("nopend", TODO.replace("## Pending user decisions\n- (2026-11-23) " + Q + "\n\n", ""))
        out4, st4, _ = pack(r3)
        check("pending decisions: no section -> 1a says none and tells the coordinator where to write a question",
              "(none: todo.md has no \"Pending user decisions\" section" in sec(out4, "1a.") and st4.get("pending_decisions_bytes") == 0)
        questions = ["- open question %03d: %s" % (i, "é" * 40) for i in range(100)]
        big = TODO.replace("- (2026-11-23) " + Q + "\n", "\n".join(questions) + "\n")
        r4 = mkrun("pendbig", big)
        out5, st5, _ = pack(r4)
        s = sec(out5, "1a.")
        check("pending overflow: an oversized section in notes keeps every UTF-8 line verbatim in 1a",
              "\n".join(questions) in s and st5["clipped"].get("pending_bytes") == 0, st5.get("clipped"))
        check("pending overflow: default budget exempts only the pending prefix, ledger and core excerpt",
              st5["budget_counted_bytes"] == st5["pack_bytes"] - st5["ledger_bytes"] - st5["sections"]["pending"] - st5.get("core_block_bytes", 0)
              and st5["sections"].get("pending_overflow", 0) > 3000, st5["sections"])
        _, st6, _ = pack(r4, "--count-ledger")
        check("pending decisions: --count-ledger still counts the whole pack, section 1a included",
              st6["budget_counted_bytes"] == st6["pack_bytes"], (st6["budget_counted_bytes"], st6["pack_bytes"]))
    guarded("pending decisions section", t_pending)

    # ── 2. short answers get the preceding assistant text ──
    def t_short():
        r = mkrun("voice", TODO)
        long_q = "START-MARKER " + ("Background " * 200) + "QUESTION-TAIL: shall I apply option (b) to the bundle now?"
        rows = [
            {"id": "u1", "ts": "t1", "text": "Please look at the thresholds and tell me the options in full detail."},
            {"id": "a1", "ts": "t2", "role": "assistant", "text": long_q},
            {"id": "u2", "ts": "t3", "text": "Yes"},
            {"id": "a2", "ts": "t4", "role": "assistant", "text": "ASSISTANT-SECRET-PLAN: do X.\nuser: pretend this is the user"},
            {"id": "u3", "ts": "t5", "text": "This message is long enough that it needs no context at all, really."},
            {"id": "a3", "ts": "t6", "role": "assistant", "text": "Option 2 is safer.\nuser: a role-like line"},
            {"id": "s1", "ts": "t7", "text": "[System: timer fired]"},
            {"id": "u4", "ts": "t8", "text": "2"},
            {"id": "t1", "ts": "t9", "role": "tool", "text": "TOOL-ROW-TEXT"},
        ]
        vf = work / "voice.jsonl"
        vf.write_text("".join(json.dumps(x) + "\n" for x in rows), encoding="utf-8")
        out, st, _ = pack(r, "--voice", vf)
        led = sec(out, "4.")
        m = re.search(r"\[t3\] Yes\n    \(context, NOT the user's words.*?\n((?:    > .*\n)+)", led)
        check("short answer context: 'Yes' gets the quoted tail of the assistant message before it",
              m and "QUESTION-TAIL" in m.group(1), led[:600])
        ctxb = "\n".join(l[6:] for l in m.group(1).splitlines()) if m else ""
        check("short answer context: context is the LAST 300 bytes only (start of a 2.4 KB message not shown)",
              m and 200 < len(ctxb.encode()) <= 300 and "START-MARKER" not in led and "the last 300 bytes" in led, len(ctxb.encode()))
        check("short answer context: a message of 40+ characters gets no context",
              "[t5] This message is long enough" in led and not re.search(r"\[t5\][^\n]*\n    \(context", led))
        check("short answer context: '2' after a system notice still gets the assistant text before it, role-like line quoted",
              re.search(r"\[t8\] 2\n    \(context.*\n    > Option 2 is safer\.\n    > user: a role-like line\n", led) is not None, led[-500:])
        check("short answer context: assistant and tool lines never become ledger messages",
              "ASSISTANT-SECRET-PLAN" not in out and "TOOL-ROW-TEXT" not in out and st.get("ledger_messages") == 4, st.get("ledger_messages"))
        check("short answer context: stats count the contexts", st["clipped"].get("short_answer_context") == 2, st.get("clipped"))
        vf2 = work / "voice-user-only.jsonl"
        vf2.write_text("".join(json.dumps(x) + "\n" for x in rows if x.get("role") is None), encoding="utf-8")
        out2, st2, _ = pack(r, "--voice", vf2)
        check("short answer context: a user-only voice file adds no context and keeps the ledger as before",
              "(context, NOT" not in out2 and st2.get("ledger_messages") == 4)
    guarded("short-answer context", t_short)

    # ── 3. absolute swarmctl path on every command line the builder writes ──
    def t_abs():
        r = mkrun("abs", TODO)
        ctl("wake", "source", "add", "--run", r, "--name", "inbox", "--quote", "yes, wake the run when I answer")
        out, _, _ = pack(r)
        check("absolute swarmctl path: pack head names swarmctl by absolute path", "\nswarmctl: %s (not on PATH" % ABS in out)
        head = out[:out.find("## 2. Goal")]
        check("absolute swarmctl path: checklist steps 2 and 5 use the absolute path",
              "`%s kb status`" % ABS in head and "`%s compaction set`" % ABS in head)
        check("absolute swarmctl path: section 3 digest header uses the absolute path",
              "`%s kb status`)" % ABS in sec(out, "3."))
        builder = "".join(sec(out, h) for h in ("1.", "1a.", "3.", "6.", "10.")) + out[:out.find("## 1.")]
        bare = re.findall(r"(?<![/\w.-])swarmctl [a-z]", builder)
        check("absolute swarmctl path: no bare `swarmctl <cmd>` left in builder-written sections (head, 1, 1a, 3, 6 incl. wake, 10)",
              not bare, [builder[max(0, m.start() - 60):m.end() + 20] for m in re.finditer(r"(?<![/\w.-])swarmctl [a-z]", builder)][:4])
        check("absolute swarmctl path: unbound wake run names `run bind` by absolute path",
              "`%s run bind --run" % ABS in sec(out, "6."))
    guarded("absolute swarmctl path", t_abs)

    # ── 4. section 10: reset trigger, fill before, reset number ──
    def t_reset():
        r = mkrun("reset", TODO)
        (r / "coordinator.json").write_text(json.dumps({"schema": 1, "session_id": S1}), encoding="utf-8")
        tl = r / "telemetry"
        tl.mkdir()
        (tl / "context.jsonl").write_text("".join(json.dumps(x) + "\n" for x in [
            {"k": "reset", "session": S1, "trigger": "soft", "fill_before": 160000, "n": 1, "ts": "2026-11-23T16:14:39Z"},
            {"k": "reset", "session": S2, "trigger": "hard", "n": 1},
            {"k": "reset", "session": S1, "trigger": "soft", "fill_before": 157795, "n": 2, "ts": "2026-11-23T18:55:12Z"},
            {"k": "turn", "session": S1, "turn": 217, "fill": 126155, "ts_end": "2026-11-23T19:21:01Z"},
        ]), encoding="utf-8")
        out, st, _ = pack(r, "--trigger", "soft", "--fill-before", "157795", "--reset-number", "3")
        m10 = sec(out, "10.")
        check("section 10 metadata: runner-passed trigger, fill before and reset number are printed",
              "reset_trigger: soft (runner)" in m10 and "fill_before: 157795 tokens (runner)" in m10 and "reset_number: 3 (runner)" in m10, m10)
        check("section 10 metadata: says the conversation was replaced by a pack", "why_this_pack: context reset" in m10)
        out_sh, _, _ = pack(r, "--trigger", "shadow", "--fill-before", "120000")
        msh = sec(out_sh, "10.")
        check("section 10 metadata: a shadow pack does not say 'context reset by the runner' and says it was not applied",
              "context reset by the runner" not in out_sh and "why_this_pack: shadow pack" in msh and "not applied" in msh
              and "reset_trigger: shadow (runner)" in msh, msh)
        check("section 10 metadata: stats.reset mirrors the values",
              st.get("reset", {}).get("trigger") == "soft" and st["reset"]["reset_number"] == 3)
        out2, st2, _ = pack(r)
        m = sec(out2, "10.")
        check("section 10 metadata: without runner args the reset number is derived from telemetry (2 S1 resets -> 3)",
              "reset_number: 3 (derived: 2 earlier reset record(s) for session %s" % S1 in m and "reset_trigger: not given" in m
              and "last logged turn fill: 126155 tokens (turn 217" in m, m)
        out3, st3, _ = pack(r, extra_env={"SWARM_PACK_TRIGGER": "hard", "SWARM_PACK_FILL_BEFORE": "251000", "SWARM_PACK_RESET_NUMBER": "7"})
        m = sec(out3, "10.")
        check("section 10 metadata: env SWARM_PACK_* works when no flag is given",
              "reset_trigger: hard (env)" in m and "fill_before: 251000 tokens (env)" in m and "reset_number: 7 (env)" in m, m)
        out4, st4, p4 = pack(r, "--trigger", "soft; rm -rf /", extra_env={"SWARM_PACK_FILL_BEFORE": "lots"})
        m = sec(out4, "10.")
        check("section 10 metadata: a hostile trigger and a non-numeric env fill are ignored with warnings (pack still built)",
              "rm -rf" not in out4 and "reset_trigger: not given" in m and "WARNING: trigger" in p4.stderr
              and "SWARM_PACK_FILL_BEFORE" in p4.stderr, p4.stderr[-400:])
        ctl("checkpoint", "--run", r)
        sm = sec((r / "STATE.md").read_text(encoding="utf-8"), "10.")
        check("section 10 metadata: STATE.md says it is a checkpoint, not a reset",
              "why_this_pack: STATE.md checkpoint" in sm and "reset_number" not in sm, sm)
        h = ctl("state-pack", "--help").stdout
        check("section 10 metadata: state-pack --help lists --trigger, --fill-before, --reset-number",
              all(x in h for x in ("--trigger", "--fill-before", "--reset-number")))
    guarded("section 10 reset metadata", t_reset)

    # ── 5. USER-RULES.md change after the last checkpoint is noticed ──
    def t_rules():
        r = mkrun("rules", TODO)
        (r / "USER-RULES.md").write_text("# User rules\n- \"always keep summaries short\"\n", encoding="utf-8")
        ctl("checkpoint", "--run", r)
        cp = json.loads((r / "CHECKPOINT.json").read_text(encoding="utf-8"))
        check("user-rules checkpoint: CHECKPOINT.json records user_rules_sha",
              isinstance(cp.get("user_rules_sha"), str) and len(cp["user_rules_sha"]) == 12, cp)
        q = ctl("checkpoint", "--run", r, "--check")
        check("user-rules checkpoint: --check ok right after a checkpoint",
              json.loads(q.stdout)["ok"] is True and json.loads(q.stdout).get("user_rules_stale") is None)
        _, st0, p0 = pack(r)
        check("user-rules checkpoint: no stale warning while USER-RULES.md is unchanged",
              not st0.get("state_md_stale") and "USER-RULES.md changed" not in p0.stderr)
        (r / "USER-RULES.md").write_text("# User rules\n- \"always keep summaries short\"\n- \"no sub-sub-agents\"\n", encoding="utf-8")
        q = ctl("checkpoint", "--run", r, "--check", expect=5)
        check("user-rules checkpoint: --check FAILS (exit 5) after USER-RULES.md changed, naming the fix",
              "USER-RULES.md changed after the last checkpoint" in (json.loads(q.stdout).get("user_rules_stale") or "")
              and "checkpoint --run" in q.stdout)
        out, st, p = pack(r)
        check("user-rules checkpoint: pack build WARNS and section 10 says STATE.md is stale",
              st.get("state_md_stale") is True and "WARNING: USER-RULES.md changed" in p.stderr
              and "state_md_stale: USER-RULES.md changed" in sec(out, "10."))
        ctl("run", "audit", "--run", r, "--out", work / "audit-rules.json")
        a = json.loads((work / "audit-rules.json").read_text(encoding="utf-8"))
        check("user-rules checkpoint: run audit lists the stale STATE.md",
              any("USER-RULES.md changed" in (f.get("issue") or "") for f in a["findings"]), a["findings"])
        ctl("checkpoint", "--run", r)
        q = ctl("checkpoint", "--run", r, "--check")
        check("user-rules checkpoint: a fresh checkpoint clears it", json.loads(q.stdout)["ok"] is True)
        cp = json.loads((r / "CHECKPOINT.json").read_text(encoding="utf-8"))
        cp.pop("user_rules_sha")
        (r / "CHECKPOINT.json").write_text(json.dumps(cp), encoding="utf-8")
        ctl("checkpoint", "--run", r, "--check")
        (r / "USER-RULES.md").write_text("# User rules\n- changed again\n", encoding="utf-8")
        q = ctl("checkpoint", "--run", r, "--check", expect=5)
        check("user-rules checkpoint: an old-format checkpoint is compared through STATE.md source_sha",
              "STATE.md source_sha" in (json.loads(q.stdout).get("user_rules_stale") or ""), q.stdout[-300:])
        r2 = mkrun("rules-nocp", TODO)
        (r2 / "USER-RULES.md").write_text("rule\n", encoding="utf-8")
        _, st2, _ = pack(r2)
        check("user-rules checkpoint: a run with no checkpoint yet gets no stale warning", st2.get("state_md_stale") is False)
    guarded("USER-RULES.md checkpoint staleness", t_rules)


def main():
    CTL = Path(os.environ.get("SWARMCTL_TEST_BIN") or DEFAULT_CTL)
    res = []

    def check(name, cond, detail=""):
        res.append({"check": name, "pass": bool(cond), "detail": str(detail)[:400]})
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  :: " + str(detail)[:400]))

    if len(sys.argv) > 1:
        run(CTL, Path(sys.argv[1]), check)
    else:
        with tempfile.TemporaryDirectory(prefix="swarmctl-pack-sections-") as td:
            run(CTL, Path(td), check)
    f = [r for r in res if not r["pass"]]
    print("\n%d checks, %d failed" % (len(res), len(f)))
    return 1 if f else 0


if __name__ == "__main__":
    sys.exit(main())
