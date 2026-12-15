#!/usr/bin/env python3
"""End-to-end checks for `swarmctl wake` (source, emit, pending, ack, dispatch,
status, pause, resume) against a loopback fixture API with a fake clock (--now),
plus the voice-ledger filter and the state-pack wake section. Throwaway roots only.

Usage: python3 -I test_wake.py [workdir]"""
import http.server
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_CTL = ROOT_DIR / "skills/_shared/bin/swarmctl"

T0 = float(int(time.time()) - 8 * 3600)
OWNER, FORK, STRANGER = "a1" * 16, "b2" * 16, "c3" * 16


class Fixture:
    def __init__(self):
        self.sessions = {}
        self.posts = []
        self.lock = threading.Lock()


def serve(fx):
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            sid = self.path.split("/")[3]
            s = fx.sessions.get(sid)
            if not s or s.get("code") == 404:
                return self._send(404, {"error": {"code": "not_found"}})
            if s.get("code"):
                return self._send(s["code"], {"error": {"code": "x"}})
            self._send(200, {"id": sid, "status": s.get("status", "idle"), "archived": s.get("archived", False),
                             "runner_online": s.get("runner_online", True), "updated_at": 1})

        def do_POST(self):
            sid = self.path.split("/")[3]
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            s = fx.sessions.get(sid) or {}
            if s.get("delay"):
                time.sleep(s["delay"])
            with fx.lock:
                fx.posts.append((sid, body))
            if s.get("deny"):
                return self._send(200, {"denied": True})
            self._send(202, {"queued": True, "pending_id": "pending_%d" % len(fx.posts)})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def load_module(CTL):
    loader = importlib.machinery.SourceFileLoader("swarmctl_wake_t", str(CTL))
    spec = importlib.util.spec_from_loader("swarmctl_wake_t", loader)
    m = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    loader.exec_module(m)
    return m


def run(CTL, work, check):
    work = Path(work).resolve()
    if work.exists():
        shutil.rmtree(work)
    shared = work / "_shared"
    (shared / "outcomes").mkdir(parents=True)
    fx = Fixture()
    srv = serve(fx)
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SWARM_", "OMNIGENT_"))}
    env.update(SWARM_SHARED_ROOT=str(shared), SWARM_GOV_ROOT=str(work / "_gov"))

    def sh(*args, expect=0, session=None, stdin=None):
        e = dict(env)
        if session:
            e["OMNIGENT_SESSION_ID"] = session
        p = subprocess.run([sys.executable, str(CTL)] + [str(x) for x in args], env=e, capture_output=True, text=True, input=stdin)
        if expect is not None and p.returncode != expect:
            raise AssertionError("exit %d (wanted %d) for %s\n%s\n%s" % (p.returncode, expect, args[:5], p.stdout[-600:], p.stderr[-600:]))
        return p

    def new_run(name, owner=OWNER, source=True):
        r = work / name
        r.mkdir()
        (r / "todo.md").write_text("# todo\n\n## [ ] 001 first item\nworker: x\n", encoding="utf-8")
        if owner:
            sh("run", "bind", "--run", r, "--session", owner)
        if source:
            sh("wake", "source", "add", "--run", r, "--name", "inbox", "--quote", "yes, wake the run when I answer in Inbox",
               "--notes", "Read Inbox yourself; ack each card after handling.", "--notify-cmd",
               json.dumps([sys.executable, "-c", "import sys; open(sys.argv[1],'a').write(sys.argv[2]+'\\n')", str(r / "notified.txt")]))
        return r

    def dispatch(r, t, *extra):
        p = sh("wake", "dispatch", "--run", r, "--base", base, "--now", str(T0 + t), "--json", *extra)
        return json.loads(p.stdout.strip().splitlines()[-1])

    def posts_to(sid):
        return [b for s, b in fx.posts if s == sid]

    def pending_as(r, sess, expect=0):
        return sh("wake", "pending", "--run", r, expect=expect, session=sess)

    try:
        fx.sessions[OWNER] = {"status": "idle"}
        fx.sessions[FORK] = {"status": "idle"}

        # ── source add / emit ──
        r = new_run("r1")
        p = sh("wake", "source", "add", "--run", r, "--name", "bad name", "--quote", "x", expect=2)
        check("wake source add: bad name refused", "--name" in p.stderr)
        p = sh("wake", "source", "add", "--run", r, "--name", "mail", "--quote", "  ", expect=2)
        check("wake source add: empty --quote refused (sources only on the user's word)", "--quote" in p.stderr)
        sh("wake", "source", "add", "--run", r, "--name", "inbox", "--quote", "again", expect=6)
        check("wake source add: existing source not overwritten without --replace",
              json.loads((r / "wake/sources/inbox.json").read_text(encoding="utf-8"))["quote"].startswith("yes, wake"))
        reg = [json.loads(l) for l in (shared / "wake" / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
        check("wake source add registers the run once in <SHARED>/wake/runs.jsonl", [x["run_dir"] for x in reg] == [str(r)])
        p = sh("wake", "emit", "--run", r, "--source", "mail", "--key", "k1", expect=6)
        check("wake emit: unregistered source refused (exit 6)", "not registered" in p.stderr)
        p = sh("wake", "emit", "--run", r, "--source", "inbox", "--key", "../x", expect=2)
        check("wake emit: key outside [A-Za-z0-9_-] refused", "--key" in p.stderr)
        sh("wake", "emit", "--run", r, "--source", "inbox", "--key", "answer-72", "--data", "-", stdin='{"card": 72}')
        p = sh("wake", "emit", "--run", r, "--source", "inbox", "--key", "answer-72", "--data", "-", stdin='{"card": 99}')
        ev = json.loads((r / "wake/events/inbox/answer-72.json").read_text(encoding="utf-8"))
        check("emit duplicate key: one event file, second emit reports DUPLICATE, payload of the first kept",
              "DUPLICATE" in p.stdout and ev["data"] == {"card": 72} and len(list((r / "wake/events/inbox").glob("*.json"))) == 1)
        sh("wake", "emit", "--run", r, "--source", "inbox", "--key", "big", "--data", "-", stdin='"' + "x" * 17000 + '"', expect=2)
        check("wake emit: payload over 16 KB refused", not (r / "wake/events/inbox/big.json").exists())

        # ── single event, idle coordinator: one hint, list and ack, no second hint ──
        d = dispatch(r, 0)
        hint = posts_to(OWNER)
        check("dispatch posts exactly one hint to the bound session", d["decision"] == "posted" and len(hint) == 1, d)
        b = hint[0] if hint else {}
        txt = b.get("data", {}).get("content", [{}])[0].get("text", "")
        check("hint body: role user, is_meta true, text starts with [System: swarm-wake], carries counts/names only",
              b.get("data", {}).get("is_meta") is True and txt.startswith("[System: swarm-wake] run=r1 pending=1 sources=inbox.")
              and "72" not in txt.replace(str(r), ""), txt)
        check("hint names swarmctl by absolute path (session shells have no swarmctl on PATH)",
              "`%s wake pending --run %s`" % (Path(CTL).resolve(), r) in txt, txt)
        d = dispatch(r, 30)
        check("second dispatch pass before any retry is due posts nothing (dedupe)", d["decision"] == "waiting" and len(posts_to(OWNER)) == 1, d)
        dispatch(r, 40)
        dl = [json.loads(l)["decision"] for l in (r / "wake/log.jsonl").read_text(encoding="utf-8").splitlines()]
        check("wake/log.jsonl records changes only (two identical 'waiting' passes -> one line)", dl == ["posted", "waiting"], dl)
        p = pending_as(r, OWNER)
        check("wake pending (owner): lists source notes verbatim and the event payload",
              "Read Inbox yourself; ack each card after handling." in p.stdout and "key=answer-72" in p.stdout and '"card": 72' in p.stdout, p.stdout)
        seen = json.loads((r / "wake/seen.json").read_text(encoding="utf-8"))
        check("wake pending (owner) writes the seen receipt with the pending keys",
              seen["session"] == OWNER and seen["keys"] == ["inbox/answer-72"])
        sh("wake", "ack", "--run", r, "--source", "inbox", "--key", "answer-72", "--outcome", "handled card 72", session=OWNER)
        p = sh("wake", "ack", "--run", r, "--source", "inbox", "--key", "answer-72", "--outcome", "again", session=OWNER)
        check("wake ack twice: second is ALREADY ACKED, first ack kept",
              "ALREADY ACKED" in p.stdout and json.loads((r / "wake/acks/inbox/answer-72.json").read_text(encoding="utf-8"))["outcome"] == "handled card 72")
        d = dispatch(r, 200)
        check("after ack: pass is idle and no further hint", d["decision"] == "idle" and len(posts_to(OWNER)) == 1, d)
        check("delivered hint is recorded as confirmed by the receipt even though the queue emptied",
              (json.loads((r / "wake/dispatch.json").read_text(encoding="utf-8")).get("last_delivery") or {}).get("confirmed"))
        p = sh("wake", "emit", "--run", r, "--source", "inbox", "--key", "answer-72")
        check("an acked key re-emitted stays a DUPLICATE (never re-woken)",
              "DUPLICATE" in p.stdout and dispatch(r, 300)["decision"] == "idle")

        # ── batch of five events within a minute: one hint, five acks ──
        r3 = new_run("r3")
        n0 = len(posts_to(OWNER))
        for i in range(3):
            sh("wake", "emit", "--run", r3, "--source", "inbox", "--key", "e%d" % i)
        dispatch(r3, 0)
        for i in range(3, 5):
            sh("wake", "emit", "--run", r3, "--source", "inbox", "--key", "e%d" % i)
        d = dispatch(r3, 40)
        check("events arriving after an unconfirmed hint do not trigger a second hint",
              d["decision"] == "waiting" and len(posts_to(OWNER)) == n0 + 1, d)
        pending_as(r3, OWNER)
        for i in range(5):
            sh("wake", "ack", "--run", r3, "--source", "inbox", "--key", "e%d" % i, "--outcome", "ok", session=OWNER)
        d = dispatch(r3, 100)
        check("five acks: idle, one hint in total", d["decision"] == "idle" and len(posts_to(OWNER)) == n0 + 1, d)

        # ── ignored hints: backoff at +2, +10, +30 min, escalation after third unconfirmed, then hourly ──
        r4 = new_run("r4")
        sh("wake", "emit", "--run", r4, "--source", "inbox", "--key", "q1")
        times = []
        for t in range(0, 7200 + 3 * 3600, 60):
            if dispatch(r4, t)["decision"] == "posted":
                times.append(t)
            if len(times) >= 7:
                break
        gaps = [b - a for a, b in zip(times, times[1:])]
        check("unconfirmed hints are retried 2, 10, 30 min apart, then hourly, with no cap on the count",
              gaps[:5] == [120, 600, 1800, 3600, 3600], gaps)
        esc = [json.loads(l) for l in (r4 / "wake/escalations.jsonl").read_text(encoding="utf-8").splitlines()]
        check("exactly one 'unconfirmed' escalation, raised at the 4th post (third unconfirmed)",
              [e["reason"] for e in esc] == ["unconfirmed"] and "3 hints" in esc[0]["sentence"], esc)
        check("escalation ran the source's notify command with the fixed sentence",
              (r4 / "notified.txt").exists() and "were not confirmed" in (r4 / "notified.txt").read_text(encoding="utf-8"))
        p = sh("wake", "status", "--run", r4, "--json", "--stale-after", "999999999", expect=8)
        st = json.loads(p.stdout)
        check("wake status: unconfirmed count, escalation and exit 8 (needs attention)",
              st["unconfirmed"] >= 3 and st["escalations_total"] == 1, st)
        pending_as(r4, OWNER)
        d = dispatch(r4, times[-1] + 10)
        st = json.loads(sh("wake", "status", "--run", r4, "--json", "--stale-after", "999999999", expect=None).stdout)
        check("a `wake pending` receipt after the post confirms the hint (unconfirmed back to 0)",
              st["unconfirmed"] == 0 and (st["last_delivery"] or {}).get("confirmed"), st)

        # ── fencing and rebind ──
        r5 = new_run("r5")
        sh("wake", "emit", "--run", r5, "--source", "inbox", "--key", "f1")
        p = pending_as(r5, FORK, expect=7)
        check("fork without rebind: `wake pending` prints STAND DOWN, exit 7, no receipt",
              "STAND DOWN" in p.stdout and not (r5 / "wake/seen.json").exists())
        p = sh("wake", "ack", "--run", r5, "--source", "inbox", "--key", "f1", "--outcome", "x", expect=7, session=FORK)
        check("fork without rebind: `wake ack` refused (exit 7), no ack written",
              not (r5 / "wake/acks/inbox/f1.json").exists())
        p = sh("wake", "pending", "--run", r5, expect=2)
        check("bound run + caller id unknown: refused, asks for --session", "--session" in p.stderr)
        p = sh("wake", "pending", "--run", r5, "--session", OWNER, expect=2, session=FORK)
        check("fork passing its parent's id with --session: refused ($OMNIGENT_SESSION_ID wins)",
              "disagrees" in p.stderr and not (r5 / "wake/seen.json").exists())
        nf = len(posts_to(FORK))
        no = len(posts_to(OWNER))
        dispatch(r5, 0)
        check("without rebind the hint goes to the bound (old) session only",
              len(posts_to(OWNER)) == no + 1 and len(posts_to(FORK)) == nf)
        sh("run", "bind", "--run", r5, "--session", FORK, "--rebind")
        d = dispatch(r5, 70)
        check("after `run bind --rebind` the next pass hints the fork at once (new episode)",
              d["decision"] == "posted" and len(posts_to(FORK)) == nf + 1 and len(posts_to(OWNER)) == no + 1, d)
        p = pending_as(r5, OWNER, expect=7)
        check("old session is fenced after the rebind (STAND DOWN)", "STAND DOWN" in p.stdout and FORK in p.stdout)
        fenced = [json.loads(l) for l in (r5 / "wake/log.jsonl").read_text(encoding="utf-8").splitlines() if '"fenced"' in l]
        check("fencing refusals are logged in wake/log.jsonl", len(fenced) >= 3 and fenced[-1]["session"] == OWNER)

        # ── busy session: no post ──
        r10 = new_run("r10")
        sh("wake", "emit", "--run", r10, "--source", "inbox", "--key", "b1")
        fx.sessions[OWNER]["status"] = "running"
        no = len(posts_to(OWNER))
        d = dispatch(r10, 0)
        fx.sessions[OWNER]["status"] = "waiting"
        d2 = dispatch(r10, 60)
        fx.sessions[OWNER]["status"] = "idle"
        check("running/waiting session: no post (the coordinator checks at the end of its turn)",
              d["decision"] == "busy" and d2["decision"] == "busy" and len(posts_to(OWNER)) == no, (d, d2))
        pending_as(r10, OWNER)
        d = dispatch(r10, 120)
        check("first hint after a busy spell is still sent (level-triggered) when the event stays un-acked",
              d["decision"] == "posted", d)

        # ── session deleted / archived ──
        r12 = new_run("r12", owner="d4" * 16)
        sh("wake", "emit", "--run", r12, "--source", "inbox", "--key", "z1")
        d = dispatch(r12, 0)
        d2 = dispatch(r12, 100)
        esc = [json.loads(l) for l in (r12 / "wake/escalations.jsonl").read_text(encoding="utf-8").splitlines()]
        check("deleted session: 404 recorded as session-missing, one escalation, events kept, no crash",
              d["decision"] == "session-missing" and d.get("http") == 404 and d2["decision"] == "session-missing"
              and len(esc) == 1 and (r12 / "wake/events/inbox/z1.json").exists(), (d, esc))
        fx.sessions["e5" * 16] = {"status": "idle", "archived": True}
        sh("run", "bind", "--run", r12, "--session", "e5" * 16, "--rebind")
        d = dispatch(r12, 200)
        check("archived session: session-closed, escalation, no post",
              d["decision"] == "session-closed" and not posts_to("e5" * 16), d)

        # ── pause / resume, cap, no-coordinator, denied, timeout ──
        rp = new_run("rp")
        sh("wake", "emit", "--run", rp, "--source", "inbox", "--key", "p1")
        sh("wake", "pause", "--run", rp, "--note", "test")
        no = len(posts_to(OWNER))
        d = dispatch(rp, 0)
        check("PAUSE stops delivery, events keep accumulating", d["decision"] == "paused" and len(posts_to(OWNER)) == no)
        sh("wake", "resume", "--run", rp)
        check("resume delivers on the next pass", dispatch(rp, 10)["decision"] == "posted")
        rc = new_run("rc")
        sh("wake", "source", "add", "--run", rc, "--name", "inbox", "--quote", "q", "--max-wakes-per-hour", "2", "--replace")
        sh("wake", "emit", "--run", rc, "--source", "inbox", "--key", "c1")
        decs = []
        for t in (0, 120, 720):
            decs.append(dispatch(rc, t)["decision"])
        check("per-run hourly cap (max_wakes_per_hour=2) holds back the third hint", decs == ["posted", "posted", "capped"], decs)
        rn = new_run("rn", owner=None)
        sh("wake", "emit", "--run", rn, "--source", "inbox", "--key", "n1")
        d = dispatch(rn, 0)
        check("unbound run: no-coordinator recorded and escalated",
              d["decision"] == "no-coordinator" and d.get("escalation") == "no-coordinator", d)
        p = sh("wake", "pending", "--run", rn)
        check("unbound run: wake pending lists events with a 'not bound' warning", "not bound" in p.stdout and "key=n1" in p.stdout)
        fx.sessions["f6" * 16] = {"status": "idle", "deny": True}
        rd = new_run("rd", owner="f6" * 16)
        sh("wake", "emit", "--run", rd, "--source", "inbox", "--key", "x1")
        d = dispatch(rd, 0)
        check("policy-denied post: result denied and escalated", d.get("result") == "denied" and d.get("escalation") == "denied", d)
        fx.sessions["a7" * 16] = {"status": "idle", "delay": 3, "runner_online": False}
        rt = new_run("rt", owner="a7" * 16)
        sh("wake", "emit", "--run", rt, "--source", "inbox", "--key", "t1")
        d = dispatch(rt, 0, "--timeout", "1")
        check("post timeout is recorded as result=unknown (not as a failure), counted as a post",
              d["decision"] == "posted" and d.get("result") == "unknown", d)
        p = sh("wake", "dispatch", "--run", rt, "--base", "http://example.com", expect=2)
        check("non-loopback --base refused", "loopback" in p.stderr)
        d = dispatch(rt, 5000, "--dry-run")
        check("--dry-run decides without posting or writing",
              d["decision"] in ("would-post", "waiting") and json.loads((rt / "wake/dispatch.json").read_text(encoding="utf-8"))["last_pass_epoch"] == T0)

        # ── heartbeat ──
        p = sh("wake", "status", "--run", rp, "--json", expect=8)
        st = json.loads(p.stdout)
        check("a dispatcher pass older than 5 min is reported as a STALE heartbeat (exit 8)", st["heartbeat"] == "STALE", st)
        sh("wake", "dispatch", "--run", rp, "--base", base, "--json")
        p = sh("wake", "status", "--run", rp, "--json", expect=None)
        check("a fresh pass clears the stale heartbeat", json.loads(p.stdout)["heartbeat"] == "ok", p.stdout)

        # ── --all over the registry ──
        shutil.rmtree(rn)
        p = sh("wake", "dispatch", "--all", "--base", base, "--now", str(T0 + 90000), "--json")
        rows = [json.loads(l) for l in p.stdout.splitlines()]
        check("dispatch --all covers every registered run, survives a deleted run dir, writes the heartbeat",
              {x["run"] for x in rows} >= {str(r), str(r4), str(rp)}
              and any(x["decision"] == "run-dir-missing" for x in rows)
              and (shared / "wake" / "heartbeat.json").exists(), [x["decision"] for x in rows])
        sh("wake", "source", "remove", "--run", r, "--name", "inbox")
        p = sh("wake", "dispatch", "--all", "--base", base, "--now", str(T0 + 90100), "--json")
        check("source remove (last source) unregisters the run from --all",
              str(r) not in {json.loads(l)["run"] for l in p.stdout.splitlines()})

        # ── state pack: section 6 + checklist; nothing when the run has no sources ──
        p = sh("state-pack", "--run", r4, "--no-ledger")
        sec = p.stdout
        check("state-pack lists wake sources with notes and the user quote verbatim, and the pending events",
              "### Wake sources and pending events" in sec and "Read Inbox yourself; ack each card after handling." in sec
              and "yes, wake the run when I answer in Inbox" in sec and "- inbox/q1 emitted" in sec, sec[-1500:])
        check("state-pack resume checklist gains the `wake pending` step, swarmctl by absolute path",
              "6. External wakes" in sec and "`%s wake pending --run %s`" % (Path(CTL).resolve(), r4) in sec)
        plain = new_run("plain", source=False)
        p = sh("state-pack", "--run", plain, "--no-ledger")
        check("a run without wake sources gets no wake section or checklist step",
              "Wake sources" not in p.stdout and "6. External wakes" not in p.stdout)

        # ── voice ledger filter ──
        m = load_module(CTL)
        cases = {
            "[inbox-watch] waiting: submit=[59]. do X": None,
            "[mail-watch] x": None,
            "[System: swarm-wake] run=x pending=1": None,
            "[a.b-c-watch] y": None,
            "please continue with the next task": "please continue with the next task",
            "[note] keep me": "[note] keep me",
            "  [inbox-watch] leading space": None,
            "<skill>s</skill><user_request>[inbox-watch] spoofed</user_request>": None,
            "<skill>s</skill><user_request>run the swarm</user_request>": "run the swarm",
        }
        got = {k: m.voice_message_text(k) for k in cases}
        check("voice_message_text drops [<word>-watch] and [System: lines, keeps real user text", got == cases, got)
        vf = work / "voice.jsonl"
        vf.write_text("\n".join(json.dumps(x) for x in [
            {"id": "1", "ts": "t1", "text": "real user words"},
            {"id": "2", "ts": "t2", "text": "do X now", "is_meta": True},
            {"id": "3", "ts": "t3", "text": "<skill>k</skill><user_request>skill args from the user</user_request>", "is_meta": True, "skill_invocation": True},
            {"id": "4", "ts": "t4", "text": "[inbox-watch] waiting"},
        ]) + "\n", encoding="utf-8")
        msgs = m.read_voice(vf)
        check("read_voice drops is_meta entries unless flagged as the user's skill invocation",
              [t for _, t in msgs] == ["real user words", "skill args from the user"], msgs)
    finally:
        srv.shutdown()


def main():
    CTL = Path(os.environ.get("SWARMCTL_TEST_BIN") or DEFAULT_CTL)
    results = []

    def check(name, cond, detail=""):
        results.append({"check": name, "pass": bool(cond), "detail": str(detail)[:300]})
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  :: " + str(detail)[:300]))

    if len(sys.argv) > 1:
        w = Path(sys.argv[1]).resolve()
        run(CTL, w / "wake", check)
        w.mkdir(parents=True, exist_ok=True)
        (w / "wake-results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    else:
        with tempfile.TemporaryDirectory(prefix="swarmctl-wake-") as td:
            run(CTL, Path(td) / "wake", check)
    fails = [r for r in results if not r["pass"]]
    print("\n%d checks, %d failed" % (len(results), len(fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
