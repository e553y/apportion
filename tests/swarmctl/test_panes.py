#!/usr/bin/env python3
"""End-to-end checks for `swarmctl panes` (reap, keep, release, mark-close)
against a loopback fixture API, fixture `ps` table, and fixture tmux-attach table.
Throwaway roots only.

Usage: python3 -I test_panes.py [workdir]"""
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_CTL = ROOT_DIR / "skills/_shared/bin/swarmctl"

NOW = 1795400000
ROOT_SESSION = "a0" * 16
OTHER_ROOT = "b0" * 16


def sid(n):
    return "%032x" % (0xc0ffee000000 + n)


CONFIG = {
    "schema": 1, "revision": 1,
    "harnesses": {
        "claude": {"agent_names": ["claude-native-ui"], "terminal_id": "terminal_claude_main", "close": True,
                   "window_min": 60, "close_after_min": 60, "consider_from_min": 55, "limit": None},
        "codex": {"agent_names": ["codex-native-ui"], "terminal_id": "terminal_codex_main", "close": False, "window_min": None, "limit": None},
        "agy": {"agent_names": ["antigravity-native-ui"], "terminal_id": "terminal_antigravity_main", "close": False, "window_min": None, "limit": None},
    },
    "pane_cap": None,
    "close_now": {"settle_min": 2, "title_regex": "(?i)(^|[^a-z])scratch([^a-z]|$)", "retried": True, "scratch_runs": True},
    "busy": {"mcp_child_regex": "(?i)mcp", "shell_regex": "^(/\\S*/)?(ba|z|da|k|c|tc|fi)?sh( |$)"},
}

MCP_KIDS = [
    "/Users/x/.local/bin/index-mcp",
    "npm exec mcp-remote https://example/mcp",
    "node /x/browser-mcp/server.mjs",
    "/x/omnigent/bin/python -I -m omnigent.harnesses.claude_native.bridge serve-mcp --bridge-dir /tmp/b",
]


class Fixture:
    """Sessions keyed by id: dict(parent, harness, agent, title, idle_min, status, bg, last_role, kids, attached, ...)."""

    def __init__(self, work):
        self.work, self.sessions, self.deletes, self.gets = Path(work), {}, [], {}
        self.lock = threading.Lock()

    def add(self, n, **kw):
        s = dict(parent=ROOT_SESSION, harness="claude", title="worker %d" % n, idle_min=90, status="idle", bg=None,
                 last_role="assistant", kids=list(MCP_KIDS), attached="0", resource_min=None, busy_after_gets=None,
                 kind="sub_agent")
        s.update(kw)
        self.sessions[sid(n)] = s
        return sid(n)

    def agent(self, s):
        return {"claude": "claude-native-ui", "codex": "codex-native-ui", "agy": "antigravity-native-ui"}[s["harness"]]

    def sock(self, i):
        return "/tmp/fx/omnigent-terminal-%s/tmux.sock" % i

    def write_ps(self):
        lines, pid = [], 1000
        for _, (k, s) in enumerate(sorted(self.sessions.items())):
            if s.get("no_pane") or s.get("closed"):
                continue
            pid += 100
            cmd = {"claude": "claude", "codex": "codex", "agy": "agy"}[s["harness"]]
            lines.append("%d 1 tmux -S %s -f /dev/null set-option -g history-limit 50000 ; set-option -g @omnigent-conversation-link http://127.0.0.1:6767/c/%s ; new-session -d -s main -x 200 -c /Users/x/dev /usr/local/bin/%s --model m"
                         % (pid, self.sock(k), k, cmd))
            lines.append("%d %d %s --model m --mcp-config {}" % (pid + 1, pid, cmd))
            for j, kc in enumerate(s["kids"]):
                lines.append("%d %d %s" % (pid + 10 + j, pid + 1, kc))
                if kc.startswith("npm exec"):
                    lines.append("%d %d node /x/.npm/_npx/1/node_modules/.bin/mcp-remote https://example/mcp" % (pid + 50 + j, pid + 10 + j))
        (self.work / "ps.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        (self.work / "tmux.json").write_text(json.dumps({self.sock(k): s["attached"] for k, s in self.sessions.items()}), encoding="utf-8")

    def session_json(self, k):
        s = self.sessions[k]
        with self.lock:
            self.gets[k] = self.gets.get(k, 0) + 1
            n = self.gets[k]
        bg = s["bg"]
        if s["busy_after_gets"] is not None and n > s["busy_after_gets"]:
            bg = 1
        return {"id": k, "parent_session_id": s["parent"], "status": s["status"], "agent_name": self.agent(s),
                "kind": s["kind"], "title": s["title"], "llm_model": "claude-sonnet-5-5", "updated_at": NOW - 30,
                "background_task_count": bg, "background_tasks": [{"id": "bt1", "status": "running"}] if bg else None,
                "pending_elicitations": [], "pending_inputs": [], "terminal_pending": False, "active_response_id": None}

    def items(self, k):
        s = self.sessions[k]
        out = [{"type": "message", "role": s["last_role"], "created_at": NOW - int(s["idle_min"] * 60), "status": "completed"}]
        if s["resource_min"] is not None:
            out.insert(0, {"type": "resource_event", "created_at": NOW - int(s["resource_min"] * 60)})
        return {"object": "list", "data": out}


def serve(fx):
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            parts = self.path.split("?")[0].strip("/").split("/")
            if len(parts) >= 3 and parts[:2] == ["v1", "sessions"] and parts[2] in fx.sessions:
                k = parts[2]
                if len(parts) == 3:
                    return self.send(200, fx.session_json(k))
                if parts[3:] == ["items"]:
                    return self.send(200, fx.items(k))
                if parts[3:] == ["resources", "terminals"]:
                    s = fx.sessions[k]
                    tid = CONFIG["harnesses"][s["harness"]]["terminal_id"]
                    return self.send(200, {"object": "list", "data": [] if s.get("closed") else [
                        {"id": tid, "metadata": {"tmux_socket": fx.sock(k), "running": True}}]})
            self.send(404, {"error": {"code": "not_found"}})

        def do_DELETE(self):
            parts = self.path.strip("/").split("/")
            if len(parts) == 6 and parts[2] in fx.sessions:
                fx.deletes.append((parts[2], parts[5]))
                fx.sessions[parts[2]]["closed"] = True
                return self.send(200, {"deleted": True})
            self.send(404, {})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def run(CTL, work, check):
    work = Path(work).resolve()
    if work.exists():
        shutil.rmtree(work)
    (work / "_shared" / "outcomes").mkdir(parents=True)
    cfgp = work / "pane-lifecycle.json"
    cfgp.write_text(json.dumps(CONFIG), encoding="utf-8")
    fx = Fixture(work)
    srv = serve(fx)
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SWARM_", "OMNIGENT_"))}
    env.update(
        SWARM_SHARED_ROOT=str(work / "_shared"),
        SWARM_GOV_ROOT=str(work / "_gov"),
        SWARM_PS_FIXTURE=str(work / "ps.txt"),
        SWARM_TMUX_FIXTURE=str(work / "tmux.json"),
    )

    def ctl(*args, expect=0, cfg=cfgp):
        fx.write_ps()
        extra = ["--base", base, "--now", str(NOW), "--config", str(cfg)] if args and args[0] == "reap" else []
        p = subprocess.run([sys.executable, str(CTL), "panes"] + [str(a) for a in args] + extra, env=env, capture_output=True, text=True)
        if p.returncode != expect:
            raise AssertionError("exit %d (wanted %d) for panes %s\n%s\n%s" % (p.returncode, expect, args[:4], p.stdout[-500:], p.stderr[-500:]))
        return p

    def reap(*args, **kw):
        p = ctl("reap", "--json", *args, **kw)
        d = json.loads(p.stdout)
        return d, {r["session"]: r for r in d["records"]}

    def guarded(name, fn):
        try:
            fn()
        except Exception as exc:
            check("panes: " + name, False, repr(exc)[:300])

    S = {}
    S["old"] = fx.add(1, idle_min=90)
    S["young"] = fx.add(2, idle_min=30)
    S["consider"] = fx.add(3, idle_min=57)
    S["codex"] = fx.add(4, harness="codex", idle_min=500)
    S["agy"] = fx.add(5, harness="agy", idle_min=500)
    S["bgtask"] = fx.add(6, idle_min=90, bg=1)
    S["child"] = fx.add(7, idle_min=90, kids=MCP_KIDS + ["/bin/zsh -c -l source /tmp/snap && eval 'sleep 600' < /dev/null"])
    S["pending"] = fx.add(8, idle_min=90, last_role="user")
    S["running"] = fx.add(9, idle_min=90, status="running")
    S["keep"] = fx.add(10, idle_min=200, title="Fable designer (consult)")
    S["scratch"] = fx.add(11, idle_min=5, title="probe-scratch one-liner")
    S["scratch_new"] = fx.add(12, idle_min=1, title="probe-scratch fresh")
    S["retried"] = fx.add(13, idle_min=10, title="task A attempt 1")
    S["retry2"] = fx.add(14, idle_min=10, title="task A attempt 2")
    S["foreign"] = fx.add(15, idle_min=500, parent=OTHER_ROOT)
    S["toplevel"] = fx.add(16, idle_min=500, parent=None, kind=None)
    S["attached"] = fx.add(17, idle_min=90, attached="1")
    S["resource"] = fx.add(18, idle_min=90, resource_min=1)
    S["race"] = fx.add(19, idle_min=90, busy_after_gets=1)
    S["marked"] = fx.add(20, idle_min=5, title="superseded worker")

    run_dir = work / "runs" / "r1"
    (run_dir / ".swarm").mkdir(parents=True)
    (run_dir / "coordinator.json").write_text(json.dumps({"schema": 1, "session_id": ROOT_SESSION}), encoding="utf-8")
    (run_dir / "attempts.jsonl").write_text("".join(json.dumps(e) + "\n" for e in [
        {"event": "start", "attempt_id": "r1:A:a1", "attempt_no": 1, "item": "A", "ts": "2026-11-22T10:00:00Z"},
        {"event": "link", "attempt_id": "r1:A:a1", "session": S["retried"], "ts": "2026-11-22T10:00:01Z"},
        {"event": "start", "attempt_id": "r1:A:a2", "attempt_no": 2, "item": "A", "ts": "2026-11-22T11:00:00Z"},
        {"event": "link", "attempt_id": "r1:A:a2", "session": S["retry2"], "ts": "2026-11-22T11:00:01Z"},
    ]), encoding="utf-8")
    ledger = run_dir / ".swarm" / "panes-ledger.jsonl"

    try:
        def t_marks():
            ctl("keep", "--run", run_dir, "--session", S["keep"], "--note", "Fable designer, reports back")
            ctl("mark-close", "--run", run_dir, "--session", S["marked"], "--note", "replaced by retry")
            m = json.loads((run_dir / "panes.json").read_text(encoding="utf-8"))["sessions"]
            check("panes: keep / mark-close write <run>/panes.json marks",
                  m[S["keep"]]["class"] == "keep" and m[S["marked"]]["class"] == "close-now", m)
        guarded("marks", t_marks)

        def t_dry():
            d, R = reap("--run", run_dir)
            A = {k: R[v]["action"] for k, v in S.items() if v in R}
            check("panes: dry run is the default and closes nothing (no DELETE, no ledger line)",
                  d["apply"] is False and fx.deletes == [] and not (ledger.exists() and "pane-close" in ledger.read_text(encoding="utf-8")),
                  (d["apply"], fx.deletes))
            check("panes: --run resolves the root from coordinator.json", d["roots"] == [ROOT_SESSION], d["roots"])
            check("panes: claude idle 90 min past the 60 min window -> WOULD close", A["old"] == "WOULD close pane", A["old"])
            check("panes: claude idle 30 min -> inside window, skipped", A["young"].startswith("skip: inside window"), A["young"])
            check("panes: claude idle 57 min -> 'consider' (55) but NOT closed before 60", A["consider"].startswith("skip: consider"), A["consider"])
            check("panes: codex never closed by default", A["codex"] == "skip: harness codex is not closed by policy", A["codex"])
            check("panes: antigravity never closed by default", A["agy"] == "skip: harness agy is not closed by policy", A["agy"])
            check("panes: background_task_count>0 -> busy, skipped", A["bgtask"].startswith("skip: busy (background_task_count=1"), A["bgtask"])
            check("panes: live non-MCP child (background zsh sleep) -> busy, skipped", A["child"].startswith("skip: busy (live non-MCP child"), A["child"])
            check("panes: MCP-only children (incl. npm exec -> node mcp-remote) are not busy",
                  A["old"] == "WOULD close pane" and "children" not in R[S["old"]], R[S["old"]])
            check("panes: pending turn (last conversation item is a user message) -> skipped", A["pending"].startswith("skip: pending turn"), A["pending"])
            check("panes: status=running -> skipped", A["running"].startswith("skip: not idle (status=running"), A["running"])
            check("panes: keep mark (consultant) -> never closed even at 200 min", A["keep"].startswith("skip: kept"), A["keep"])
            check("panes: scratch title idle 5 min -> close-now class, WOULD close",
                  A["scratch"] == "WOULD close pane" and R[S["scratch"]]["class"] == "close-now", R[S["scratch"]])
            check("panes: scratch title idle 1 min -> inside the 2 min settle, skipped", A["scratch_new"].startswith("skip: inside window"), A["scratch_new"])
            check("panes: retried attempt's old session (attempts.jsonl) -> close-now at 10 min; the retry itself stays",
                  A["retried"] == "WOULD close pane" and "retried" in R[S["retried"]].get("why_class", "")
                  and A["retry2"].startswith("skip: inside window"), (A["retried"], A["retry2"]))
            check("panes: mark-close session idle 5 min -> WOULD close", A["marked"] == "WOULD close pane", A["marked"])
            check("panes: child of another root is out of scope", A["foreign"] == "skip: not under the given root(s)", A["foreign"])
            check("panes: top-level session (no parent) is never touched", A["toplevel"].startswith("skip: not a child session"), A["toplevel"])
            check("panes: tmux client attached -> skipped", A["attached"].startswith("skip: tmux client attached"), A["attached"])
            check("panes: idle is measured from the last conversation item, not a newer resource event",
                  A["resource"] == "WOULD close pane" and R[S["resource"]]["idle_min"] == 90.0, R[S["resource"]])
            check("panes: no generic pane cap and no limit warning by default", d["warnings"] == [], d["warnings"])
        guarded("dry run", t_dry)

        def t_text():
            p = ctl("reap", "--root", ROOT_SESSION)
            check("panes: text output ends with a SUMMARY line that says dry run", "SUMMARY" in p.stdout and "dry run" in p.stdout, p.stdout[-300:])
        guarded("text", t_text)

        def t_harness_flag():
            p = ctl("reap", "--root", ROOT_SESSION, "--harness", "codex", expect=2)
            check("panes: --harness codex refused (policy lives in the table file, not a flag)", "not closed by policy" in p.stderr, p.stderr)
        guarded("harness flag", t_harness_flag)

        def t_limit():
            cfg2 = work / "limit.json"
            c = json.loads(json.dumps(CONFIG))
            c["harnesses"]["claude"]["limit"] = 3
            cfg2.write_text(json.dumps(c), encoding="utf-8")
            d, R = reap("--root", ROOT_SESSION, cfg=cfg2)
            n_would = sum(1 for r in d["records"] if r["action"] == "WOULD close pane")
            d0, _ = reap("--root", ROOT_SESSION)
            n0 = sum(1 for r in d0["records"] if r["action"] == "WOULD close pane")
            check("panes: optional per-harness limit only warns, never adds closes inside the window",
                  any("over the per-harness limit 3" in w for w in d["warnings"]) and n_would == n0
                  and R[S["young"]]["action"].startswith("skip: inside"), (d["warnings"], n_would, n0))
        guarded("limit", t_limit)

        def t_apply():
            before = len(fx.deletes)
            fx.gets.clear()
            d, R = reap("--run", run_dir, "--apply")
            closed = sorted(k for k, v in S.items() if R.get(v, {}).get("action") == "closed pane")
            check("panes: --apply closes exactly the eligible panes",
                  closed == sorted(["old", "scratch", "retried", "marked", "resource"]), closed)
            check("panes: DELETE goes to the native terminal route only",
                  sorted(fx.deletes[before:]) == sorted((S[k], "terminal_claude_main") for k in closed), fx.deletes[before:])
            check("panes: busy re-check right before close (background task appears between survey and close) -> skipped",
                  R[S["race"]]["action"].startswith("skip: busy at re-check (background_task_count=1"), R[S["race"]])
            lines = [json.loads(x) for x in ledger.read_text(encoding="utf-8").splitlines() if '"pane-close-attempt"' in x]
            check("panes: one ledger line per close attempt (closed + re-check skip)",
                  len(lines) == 6 and {x["session"] for x in lines} == {S[k] for k in closed + ["race"]}
                  and all(x.get("config_revision") == 1 for x in lines), len(lines))
            check("panes: protected sessions untouched by --apply",
                  not any(fx.sessions[S[k]].get("closed") for k in ("young", "consider", "codex", "agy", "bgtask", "child",
                                                                    "pending", "running", "keep", "foreign", "toplevel",
                                                                    "attached", "scratch_new", "retry2")))
            snap = ledger.read_text(encoding="utf-8")
            fx.sessions[S["race"]]["busy_after_gets"] = None
            fx.gets.clear()
            d2, R2 = reap("--run", run_dir, "--apply")
            check("panes: ledger is append-only (second --apply keeps earlier lines byte for byte)",
                  ledger.read_text(encoding="utf-8").startswith(snap) and len(ledger.read_text(encoding="utf-8")) > len(snap), len(snap))
            check("panes: second --apply closes the race session now that it is idle; closed panes are no longer live",
                  R2[S["race"]]["action"] == "closed pane" and S["old"] not in R2, R2.get(S["race"], {}).get("action"))
        guarded("apply", t_apply)

        def t_release():
            ctl("release", "--run", run_dir, "--session", S["keep"])
            d, R = reap("--run", run_dir)
            check("panes: release drops the keep mark -> closable after its window", R[S["keep"]]["action"] == "WOULD close pane", R[S["keep"]])
        guarded("release", t_release)

        def t_noroot():
            p = ctl("reap", expect=2)
            check("panes: reap without --run/--root/--all-roots refused", "needs --run" in p.stderr, p.stderr)
        guarded("no root", t_noroot)
    finally:
        srv.shutdown()


def main():
    CTL = Path(os.environ.get("SWARMCTL_TEST_BIN") or DEFAULT_CTL)
    results = []

    def check(name, cond, detail=""):
        results.append({"check": name, "pass": bool(cond), "detail": str(detail)[:300]})
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  :: " + str(detail)[:300]))

    if len(sys.argv) > 1:
        run(CTL, Path(sys.argv[1]), check)
    else:
        with tempfile.TemporaryDirectory(prefix="swarmctl-panes-") as td:
            run(CTL, Path(td), check)
    fails = [r for r in results if not r["pass"]]
    print("\n%d checks, %d failed" % (len(results), len(fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
