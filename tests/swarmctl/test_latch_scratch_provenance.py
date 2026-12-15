#!/usr/bin/env python3
"""End-to-end checks for --choice-basis latch, scratch/probe run isolation, and
Codex rollout/logs model provenance in cost-join.
Every root (shared, governance, chat.db, Codex homes, Codex sessions) is a
throwaway fixture under the workdir.

Usage: python3 -I test_latch_scratch_provenance.py [workdir]"""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CTL = Path(os.environ.get("SWARMCTL_TEST_BIN") or (ROOT / "skills/_shared/bin/swarmctl"))
LATCH = ROOT / "skills/_shared/model-latch.json"
AUTHORITY = ROOT / "skills/_governance/authority.json"


def run_suite(work):
    work = Path(work).resolve()
    if work.exists():
        shutil.rmtree(work)
    shared, gov, native, sessions = work / "_shared", work / "_governance", work / "codex-native", work / "codex-sessions"
    for d in (shared, gov, native, sessions):
        d.mkdir(parents=True)
    shutil.copy(LATCH, shared / "model-latch.json")
    shutil.copy(AUTHORITY, gov / "authority.json")
    (shared / "model-registry.json").write_text(json.dumps({"models": [
        {"id": "gpt-6-luna", "relative_cost_tier": 1},
        {"id": "gpt-6.1-sol", "relative_cost_tier": 3},
    ]}), encoding="utf-8")
    (shared / "fleet").mkdir(parents=True)
    (shared / "fleet" / "config.json").write_text(json.dumps({"usage": {"front": [], "lead_days": 1.0}}), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("SWARM_") and k != "CODEX_HOME"}
    env.update(
        SWARM_SHARED_ROOT=str(shared),
        SWARM_GOV_ROOT=str(gov),
        SWARM_CODEX_NATIVE_ROOT=str(native),
        SWARM_CODEX_SESSIONS_ROOT=str(sessions),
        SWARM_CHAT_DB=str(work / "no-chat.db"),
        CODEX_HOME=str(work / "no-codex-home"),
    )
    results = []

    def ctl(*args, expect=0, extra_env=None):
        p = subprocess.run([sys.executable, str(CTL)] + [str(a) for a in args],
                           env=dict(env, **(extra_env or {})), capture_output=True, text=True)
        if p.returncode != expect:
            raise AssertionError("exit %d (wanted %d) for %s\n%s\n%s" % (p.returncode, expect, args, p.stdout, p.stderr))
        return p.stdout + p.stderr

    def check(name, cond, detail=""):
        results.append({"check": name, "pass": bool(cond), "detail": str(detail)[:400]})
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  :: " + str(detail)[:400]))

    def lines(path):
        return [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()] if Path(path).exists() else []

    def mkrun(name):
        r = work / "runs" / name
        r.mkdir(parents=True)
        return r

    def start(run, item, model, *extra, harness="codex-native-ui", role="info-gathering", expect=0, extra_env=None):
        out = ctl("attempt", "start", "--run", run, "--item", item, "--role", role, "--size", "S",
                  "--harness", harness, "--model", model, "--coordinator", "claude-sonnet-5-5",
                  *extra, expect=expect, extra_env=extra_env)
        ids = [l.split("=", 1)[1] for l in out.splitlines() if l.startswith("ATTEMPT_ID=")]
        return (ids[0] if ids else None), out

    def live_rows():
        rows = []
        for f in sorted((shared / "outcomes").glob("attempts-*.jsonl")):
            rows += lines(f)
        return rows

    # ───────────── 1. --choice-basis latch ─────────────
    lr = mkrun("latch")
    aid, out = start(lr, "001", "gpt-6-luna", "--choice-basis", "latch", "--requested-by-user", "gpt-5.6-luna",
                     "--requested", 'user: "use luna 5.6, cheaper"')
    ev = [e for e in lines(lr / "attempts.jsonl") if e.get("attempt_id") == aid][0]
    check("latch basis records requested_by_user, latched_to and the latch entry",
          ev["choice_basis"] == "latch" and ev["requested_by_user"] == "gpt-5.6-luna"
          and ev["latched_to"] == "gpt-6-luna" and ev["latch_entry"] == "gpt-5.6-luna", ev)
    mir = [e for e in live_rows() if e.get("attempt_id") == aid]
    check("latch fields reach the shared outcome mirror",
          mir and mir[0].get("latched_to") == "gpt-6-luna" and mir[0].get("requested_by_user") == "gpt-5.6-luna", mir)
    check("latch basis without --requested-by-user refused (exit 2)",
          "needs --requested-by-user" in start(lr, "002", "gpt-6-luna", "--choice-basis", "latch", expect=2)[1])
    check("latch basis with a NON-latched requested model refused (exit 2)",
          "not latched" in start(lr, "002", "gpt-6-luna", "--choice-basis", "latch", "--requested-by-user", "gpt-6-luna", expect=2)[1])
    check("latch basis with a model other than the declared successor refused (exit 3)",
          "declared successor" in start(lr, "002", "gpt-6.1-sol", "--choice-basis", "latch", "--requested-by-user", "gpt-5.6-luna", expect=3)[1])
    check("--requested-by-user without latch basis refused (exit 2)",
          "only valid with --choice-basis latch" in start(lr, "002", "gpt-6-luna", "--choice-basis", "user",
                                                          "--requested-by-user", "gpt-5.6-luna", expect=2)[1])
    a3, out = start(lr, "003", "claude-opus-5-5", "--choice-basis", "latch", "--requested-by-user", "claude-opus-5",
                    role="final-review", harness="claude-native-ui")
    check("latch basis maps claude-opus-5 -> claude-opus-5-5 (successor accepted, alias spelling)", a3 is not None, out)
    a3b, out = start(lr, "004", "gpt-6.1-sol", "--choice-basis", "latch", "--requested-by-user", "openai/GPT-6-Sol")
    check("latch basis matches the requested model case/provider-insensitively", a3b is not None, out)
    a4, out = start(lr, "005", "gpt-6-luna", "--choice-basis", "user", "--requested", "worker: codex-native-ui / gpt-5.6-luna")
    check("basis 'user' with a latched model in --requested warns (but still records)",
          a4 is not None and "WARNING" in out and "--choice-basis latch" in out, out)
    a5, out = start(lr, "006", "gpt-6-luna", "--choice-basis", "registry")
    check("plain registry basis unchanged: no latch fields, no warning",
          a5 and "WARNING" not in out and "latched_to" not in [e for e in lines(lr / "attempts.jsonl") if e.get("attempt_id") == a5][0], out)
    check("latch basis still refuses a latched dispatch model",
          "latched out" in start(lr, "007", "gpt-5.6-luna", "--choice-basis", "latch", "--requested-by-user", "gpt-5.6-luna", expect=3)[1])
    for a in (aid, a3, a3b, a4, a5):
        ctl("attempt", "close", "--run", lr, "--attempt", a, "--outcome", "accepted", "--basis", "artifact_read")
    check("frontier runs over latch-basis rows", "info-gathering" in ctl("frontier", "--min-n", "1", "--out", work / "fr-latch.json"))

    # ───────────── 2. scratch / probe isolation ─────────────
    before_live = len(live_rows())
    runs_txt = shared / "outcomes" / "runs.txt"
    sr = mkrun("t0probe")
    out = ctl("run", "scratch", "--run", sr)
    check("run scratch marks the run", (sr / ".swarm" / "scratch-run.json").exists() and "SCRATCH" in out, out)
    check("re-marking a scratch run is a no-op", "already a scratch run" in ctl("run", "scratch", "--run", sr))
    sa, out = start(sr, "001", "gpt-6-luna")
    check("scratch attempt start announces where rows go", "SCRATCH run" in out, out)
    ctl("attempt", "link", "--run", sr, "--attempt", sa, "--session", "conv_" + "ab" * 16)
    ctl("attempt", "close", "--run", sr, "--attempt", sa, "--outcome", "accepted", "--basis", "artifact_read")
    check("scratch run writes NO live outcome rows (start/link/close)", len(live_rows()) == before_live, len(live_rows()) - before_live)
    check("scratch run is not added to the live runs index",
          str(sr.resolve()) not in (runs_txt.read_text(encoding="utf-8") if runs_txt.exists() else ""))
    srows = []
    for f in (sr / ".swarm" / "scratch" / "outcomes").glob("attempts-*.jsonl"):
        srows += lines(f)
    check("scratch outcome rows land under <run>/.swarm/scratch/outcomes (3 events, flagged scratch on start)",
          len(srows) == 3 and srows[0].get("scratch") is True, srows)
    check("run-local ledger still complete for the scratch run", len(lines(sr / "attempts.jsonl")) == 3)
    inbox_before = sorted(p.name for p in (gov / "swarm-knowledge" / "inbox").glob("*.jsonl")) if (gov / "swarm-knowledge" / "inbox").exists() else []
    status_before = ctl("kb", "status")
    out = ctl("kb", "propose", "--run", sr, "--attempt", sa, "--item", "001",
              "--lesson", "Probe lesson that must never reach the reviewer.",
              "--scope", "all coordinators", "--evidence", "probe")
    inbox_after = sorted(p.name for p in (gov / "swarm-knowledge" / "inbox").glob("*.jsonl")) if (gov / "swarm-knowledge" / "inbox").exists() else []
    check("scratch proposal is NOT written to the governance inbox",
          inbox_before == inbox_after and "SCRATCH" in out, (inbox_before, inbox_after, out))
    sprops = lines(next((sr / ".swarm" / "scratch" / "inbox").glob("*.jsonl")))
    check("scratch proposal kept in <run>/.swarm/scratch/inbox, flagged scratch",
          len(sprops) == 1 and sprops[0]["scratch"] is True, sprops)
    check("kb status counts unchanged by a scratch proposal", ctl("kb", "status") == status_before)
    pr = mkrun("prior")
    pa, _ = start(pr, "001", "gpt-6-luna")
    check("run scratch refuses a run that already mirrored attempts live (exit 6)",
          "already has" in ctl("run", "scratch", "--run", pr, expect=6))
    check("run scratch --force marks it anyway",
          "SCRATCH" in ctl("run", "scratch", "--run", pr, "--force") and (pr / ".swarm" / "scratch-run.json").exists())
    er = mkrun("envprobe")
    n0 = len(live_rows())
    ea, out = start(er, "001", "gpt-6-luna", extra_env={"SWARM_SCRATCH": "1"})
    check("SWARM_SCRATCH=1 isolates a run without a marker",
          len(live_rows()) == n0 and "SCRATCH run" in out and not (er / ".swarm" / "scratch-run.json").exists(), out)
    fr_before = json.loads((work / "fr-latch.json").read_text(encoding="utf-8"))["attempts_total"]
    ctl("frontier", "--min-n", "1", "--out", work / "fr-after-scratch.json")
    check("global frontier never sees scratch attempts",
          json.loads((work / "fr-after-scratch.json").read_text(encoding="utf-8"))["attempts_total"] == fr_before + 1)

    # ───────────── 3. Codex provenance in cost-join ─────────────
    def tid(n):
        return "01a1d5d0-0000-7000-8000-%012d" % n

    def rollout(home, thread, rows, day="2026/11/13"):
        d = native / home / "codex-home" / "sessions" / day
        d.mkdir(parents=True, exist_ok=True)
        p = d / ("rollout-2026-11-13T08-00-00-%s.jsonl" % thread)
        p.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows), encoding="utf-8")
        return p

    def tc(model):
        return {"type": "turn_context", "payload": {"model": model, "effort": "low"}}

    def tok(n):
        return {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": n, "output_tokens": 1}}}}

    def meta(thread):
        return {"type": "session_meta", "payload": {"id": thread}}

    def reroute(frm, to):
        return {"type": "event_msg", "payload": {"type": "model_reroute", "from_model": frm, "to_model": to, "reason": "high_risk_cyber_activity"}}

    T = {k: tid(i) for i, k in enumerate(["ok", "rer", "label", "dup", "logs", "switch", "claude", "junk", "foreign"], 1)}
    rollout("h-ok", T["ok"], [meta(T["ok"]), tc("gpt-6-luna"), tok(10), tok(20)])
    rollout("h-rer", T["rer"], [meta(T["rer"]), tc("gpt-6.1-sol"), reroute("gpt-6.1-sol", "gpt-6-luna"), tok(10), tok(30)])
    rollout("h-dup1", T["dup"], [meta(T["dup"]), tc("gpt-6-luna"), tok(5)])
    rollout("h-dup2", T["dup"], [meta(T["dup"]), tc("gpt-6-luna"), tok(5)])
    rollout("h-logs", T["logs"], [meta(T["logs"]), tc("gpt-6-luna"), tok(5)])
    lcon = sqlite3.connect(str(native / "h-logs" / "codex-home" / "logs_2.sqlite"))
    lcon.execute("CREATE TABLE logs (ts INTEGER, target TEXT, thread_id TEXT, feedback_log_body TEXT)")
    lcon.execute("INSERT INTO logs VALUES (1,'codex_core',?, 'model rerouted: gpt-6-luna -> ?')", (T["logs"],))
    lcon.execute("INSERT INTO logs VALUES (2,'codex_core','other-thread', 'model rerouted: x')")
    lcon.commit()
    lcon.close()
    rollout("h-switch", T["switch"], [meta(T["switch"]), tc("gpt-6-luna"), tok(5), tc("gpt-6.1-sol"), tok(9)])
    rollout("h-junk", T["junk"], ["{not json", json.dumps([1, 2]), {"type": "x", "payload": "str"}, meta(T["junk"]), tc("gpt-6-luna"), tok(3)])
    rollout("h-foreign", T["foreign"], [meta("someone-else"), tc("gpt-6.1-sol"), tok(3)])

    db = work / "chat.db"
    con = sqlite3.connect(str(db))
    con.executescript("CREATE TABLE conversations(workspace_id INTEGER,id BLOB,parent_conversation_id BLOB,title TEXT);"
                      "CREATE TABLE omnigent_conversation_metadata(workspace_id INTEGER,id BLOB,session_usage BLOB,external_session_id TEXT);")

    def conv(n, label_model, ext, title):
        cid = bytes([n]) * 16
        con.execute("INSERT INTO conversations VALUES(0,?,?,?)", (cid, None, title))
        u = {"total_cost_usd": 0.01, "input_tokens": 10, "output_tokens": 1,
             "by_model": {label_model: {"total_cost_usd": 0.01, "input_tokens": 10, "output_tokens": 1}}}
        con.execute("INSERT INTO omnigent_conversation_metadata VALUES(0,?,?,?)", (cid, b"\x00\x00" + json.dumps(u).encode(), ext))

    prov_run = mkrun("prov")
    A = {}
    plan = [("ok", "gpt-6-luna", "codex-native-ui"), ("rer", "gpt-6.1-sol", "codex-native-ui"),
            ("label", "gpt-6.1-sol", "codex-native-ui"), ("dup", "gpt-6-luna", "codex-native-ui"),
            ("logs", "gpt-6-luna", "codex-native-ui"), ("switch", "gpt-6-luna", "codex-native-ui"),
            ("claude", "gpt-6.1-sol", "claude-sdk"), ("junk", "gpt-6-luna", "codex-native-ui"),
            ("foreign", "gpt-6.1-sol", "codex-native-ui")]
    for i, (k, model, harness) in enumerate(plan, 1):
        A[k], _ = start(prov_run, "P%d" % i, model, harness=harness)
        conv(0x60 + i, model, T[k], "[att:%s] worker" % A[k])
        ctl("attempt", "close", "--run", prov_run, "--attempt", A[k], "--outcome", "accepted", "--basis", "artifact_read")
    con.commit()
    con.close()
    prehash = hashlib.sha256(db.read_bytes()).hexdigest()
    loghash = hashlib.sha256((native / "h-logs" / "codex-home" / "logs_2.sqlite").read_bytes()).hexdigest()
    ctl("cost-join", "--db", db, "--run", prov_run)
    C = {r["attempt_id"]: r for r in lines(shared / "outcomes" / "costs.jsonl")}
    c = {k: C[A[k]] for k in A}
    check("codex rollout, no reroute -> model_provenance rollout, effective = turn_context model",
          c["ok"]["model_provenance"] == "rollout" and c["ok"]["effective_models"] == ["gpt-6-luna"] and c["ok"]["codex_threads"] == 1, c["ok"])
    check("model_reroute event -> rollout-rerouted, effective = to_model (label still says the requested model)",
          c["rer"]["model_provenance"] == "rollout-rerouted" and c["rer"]["effective_models"] == ["gpt-6-luna"]
          and list(c["rer"]["by_model"]) == ["gpt-6.1-sol"] and c["rer"]["rollout_reroutes"][0]["to"] == "gpt-6-luna", c["rer"])
    check("no rollout for the Codex thread -> label-only with the configured label",
          c["label"]["model_provenance"] == "label-only" and c["label"]["effective_models"] == ["gpt-6.1-sol"], c["label"])
    check("two rollouts for one thread (ambiguous) -> label-only", c["dup"]["model_provenance"] == "label-only", c["dup"])
    check("reroute visible only in that home's logs_2.sqlite (target unknown) -> label-only, counted",
          c["logs"]["model_provenance"] == "label-only" and c["logs"]["log_reroute_rows"] == 1, c["logs"])
    check("turn_context model switch -> both models effective",
          c["switch"]["model_provenance"] == "rollout" and c["switch"]["effective_models"] == ["gpt-6-luna", "gpt-6.1-sol"], c["switch"])
    check("non-Codex harness -> harness-reported, labels as effective",
          c["claude"]["model_provenance"] == "harness-reported" and c["claude"]["effective_models"] == ["gpt-6.1-sol"], c["claude"])
    check("garbage rollout lines are skipped, not fatal",
          c["junk"]["model_provenance"] == "rollout" and c["junk"]["effective_models"] == ["gpt-6-luna"], c["junk"])
    check("rollout whose session_meta is another session gives no evidence -> label-only",
          c["foreign"]["model_provenance"] == "label-only", c["foreign"])
    check("cost-join leaves chat.db and Codex logs byte-identical",
          prehash == hashlib.sha256(db.read_bytes()).hexdigest()
          and loghash == hashlib.sha256((native / "h-logs" / "codex-home" / "logs_2.sqlite").read_bytes()).hexdigest())
    check("re-running cost-join appends nothing (provenance is deterministic)",
          "0 records appended" in ctl("cost-join", "--db", db, "--run", prov_run))
    missing_native = dict(SWARM_CODEX_NATIVE_ROOT=str(work / "does-not-exist"))
    ctl("cost-join", "--db", db, "--run", prov_run, extra_env=missing_native)
    C2 = {r["attempt_id"]: r for r in lines(shared / "outcomes" / "costs.jsonl")}
    check("absent Codex homes degrade to label-only, never crash", C2[A["ok"]]["model_provenance"] == "label-only", C2[A["ok"]])
    ctl("cost-join", "--db", db, "--run", prov_run)

    # proposals ranked through provenance
    P = {}
    for k in ("ok", "rer", "label"):
        o = ctl("kb", "propose", "--run", prov_run, "--attempt", A[k], "--item", "P",
                "--lesson", "Provenance fixture lesson %s: poll DONE by file." % k,
                "--scope", "all coordinators", "--evidence", "fixture", "--verified")
        P[k] = o.split()[1]
    rid = ctl("kb", "review-prepare").split()[0].split("=")[1]
    pb = {p["id"]: p for p in json.loads((gov / "swarm-knowledge" / "reviews" / rid / "input.json").read_text(encoding="utf-8"))["proposals"]}
    ok_, rer_, lab_ = pb[P["ok"]], pb[P["rer"]], pb[P["label"]]
    check("rollout-confirmed luna worker -> status confirmed (basis rollout), authority 10",
          ok_["model_provenance"]["status"] == "confirmed" and ok_["model_provenance"]["basis"] == "rollout" and ok_["authority"] == 10, ok_)
    check("requested Sol but rerouted to Luna -> mismatch, authority drops 30 -> 10",
          rer_["model_provenance"]["status"] == "mismatch" and rer_["model_provenance"]["effective"] == ["gpt-6-luna"] and rer_["authority"] == 10, rer_)
    check("label-only Sol -> status label-only (never 'confirmed'), keeps requested authority 30",
          lab_["model_provenance"]["status"] == "label-only" and lab_["authority"] == 30, lab_)

    # host fallback (no chat.db session): native Codex rollout with a reroute
    hr = mkrun("hostprov")
    hs = tid(77)
    d = sessions / "2026/11/13"
    d.mkdir(parents=True)
    (d / ("rollout-2026-11-13T09-00-00-%s.jsonl" % hs)).write_text("".join(json.dumps(r) + "\n" for r in [
        meta(hs), tc("gpt-6.1-sol"), tok(10), reroute("gpt-6.1-sol", "gpt-6-luna"), tok(25)
    ]), encoding="utf-8")
    ha, _ = start(hr, "H1", "gpt-6.1-sol")
    ctl("attempt", "link", "--run", hr, "--attempt", ha, "--session", hs)
    ctl("attempt", "close", "--run", hr, "--attempt", ha, "--outcome", "accepted", "--basis", "artifact_read")
    ctl("cost-join", "--db", work / "absent.db", "--run", hr)
    h = {r["attempt_id"]: r for r in lines(shared / "outcomes" / "costs.jsonl")}[ha]
    check("host Codex rollout: reroute re-buckets later tokens to the to_model and marks rollout-rerouted",
          h["source"] == "codex-rollout" and h["model_provenance"] == "rollout-rerouted"
          and h["by_model"]["gpt-6.1-sol"]["input_tokens"] == 10 and h["by_model"]["gpt-6-luna"]["input_tokens"] == 15
          and h["effective_models"] == ["gpt-6-luna", "gpt-6.1-sol"], h)

    # scratch cost-join destination
    live_costs = len(lines(shared / "outcomes" / "costs.jsonl"))
    ctl("cost-join", "--db", db, "--run", sr)
    check("cost-join for a scratch run writes only under the run's scratch dir",
          len(lines(shared / "outcomes" / "costs.jsonl")) == live_costs
          and len(lines(sr / ".swarm" / "scratch" / "outcomes" / "costs.jsonl")) == 1)

    (work / "results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    fails = [r for r in results if not r["pass"]]
    print("\n%d checks, %d failed" % (len(results), len(fails)))
    return 1 if fails else 0


def main():
    if len(sys.argv) > 1:
        return run_suite(Path(sys.argv[1]))
    with tempfile.TemporaryDirectory(prefix="swarmctl-latch-prov-") as td:
        return run_suite(Path(td))


if __name__ == "__main__":
    sys.exit(main())
