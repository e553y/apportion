#!/usr/bin/env python3
"""Scratch tests for restartctl Chunk 3: tick gate, recipe, recovery, alerts, controls, E2E."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import importlib.machinery
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch
from urllib import request as urlrequest

LIVE_SKILLS = (Path.home() / "agent-skills").resolve()
for _env_var in ("SWARM_SHARED_ROOT", "SWARM_GOV_ROOT"):
    _val = os.environ.get(_env_var)
    if _val:
        _resolved = Path(_val).expanduser().resolve()
        try:
            _resolved.relative_to(LIVE_SKILLS)
        except ValueError:
            pass
        else:
            raise SystemExit("Refusing to run tests with %s under ~/agent-skills" % _env_var)

HERE = Path(__file__).resolve().parent
DEFAULT_BIN = HERE.parents[1] / "skills" / "_shared" / "bin" / "restartctl"
RESTARTCTL = Path(os.environ.get("RESTARTCTL_TEST_BIN") or DEFAULT_BIN).resolve()
SWARMCTL = RESTARTCTL.with_name("swarmctl")
SCRATCH_HOST_SH = HERE / "scratch_host.sh"
OMNIGENT_PY = Path(os.environ.get("OMNIGENT_VENV_PYTHON") or (Path.home() / ".local/share/uv/tools/omnigent/bin/python"))

SESSION_A = "a" * 32
HOST_ID_A = "h" * 32
LIVE_LABEL = "ai.omnigent.host"
SCRATCH_LABEL = "test.scratch.host"
LIVE_PORT = 6767


def _pick_free_port():
    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
            if port != LIVE_PORT:
                return port
    raise RuntimeError("no free scratch port found")


def _assert_scratch_config(cfg, scratch_root):
    if cfg.get("label") == LIVE_LABEL or cfg.get("port") == LIVE_PORT:
        raise AssertionError("Refusing test config with live label or port 6767")
    for key in ("manager_run", "pid_file"):
        val = cfg.get(key)
        if val:
            resolved = Path(val).resolve()
            try:
                resolved.relative_to(scratch_root.resolve())
            except ValueError:
                raise AssertionError("Refusing %s outside scratch root: %s" % (key, resolved))


def _fmt_utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


STUB_SERVER_PY = r'''#!/usr/bin/env python3
"""Minimal HTTP stub server for restartctl Chunk 3 tests."""
import http.server, json, os, signal, socketserver, sys, urllib.parse
from pathlib import Path

port = int(sys.argv[1])
state_file = Path(sys.argv[2])
pid_file = Path(sys.argv[3])
log_file = Path(sys.argv[4])
snap_file = Path(sys.argv[5])

def load_state():
    try:
        return json.loads(state_file.read_text(encoding="utf-8"))
    except Exception:
        return {}

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj):
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        st = load_state()
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/health":
            code = int(st.get("health_status", 200))
            return self._send(code, {"status": "ok" if code == 200 else "err"})
        if parsed.path == "/v1/sessions":
            if st.get("sessions_status", 200) != 200:
                return self._send(int(st["sessions_status"]), {"error": "down"})
            if st.get("sessions_bad_json"):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{not-json")
                return
            pages = st.get("session_pages")
            if isinstance(pages, dict):
                key = qs.get("after", ["_first"])[0]
                page = pages.get(key, {"data": [], "has_more": False})
                return self._send(200, page)
            return self._send(200, {"data": st.get("sessions", []), "has_more": False})
        if parsed.path.startswith("/v1/sessions/"):
            sid = parsed.path.split("/v1/sessions/", 1)[1]
            sess_map = st.get("session_by_id", {})
            if sid in sess_map:
                return self._send(200, sess_map[sid])
            return self._send(404, {"error": "not_found"})
        if parsed.path == "/v1/hosts":
            code = int(st.get("hosts_status", 200))
            return self._send(code, {"hosts": st.get("hosts", [])})
        return self._send(404, {"error": "unknown"})

class Server(socketserver.TCPServer):
    allow_reuse_address = True

srv = Server(("127.0.0.1", port), Handler)

def _on_term(_sig, _frame):
    try:
        if log_file.exists():
            snap_file.write_text(log_file.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            snap_file.write_text("", encoding="utf-8")
    except Exception:
        pass
    os._exit(0)

signal.signal(signal.SIGTERM, _on_term)

st0 = load_state()
if st0.get("write_pid_file", True):
    pf_port = int(st0.get("pid_file_port", port))
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text("%d\n%d\n" % (os.getpid(), pf_port), encoding="utf-8")

srv.serve_forever()
'''


class RestartChunk3StubTests(unittest.TestCase):
    def setUp(self):
        if not RESTARTCTL.is_file() or not SWARMCTL.is_file():
            self.skipTest("restartctl or swarmctl missing")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.shared = self.root / "shared"
        self.gov = self.root / "gov"
        self.rdir = self.shared / "restart"
        self.outcomes = self.shared / "outcomes"
        self.wake_shared = self.shared / "wake"
        self.run_dir = self.root / "runs" / "mgr"
        self.bundle_dir = self.root / "bundle"
        self.inputs = self.root / "inputs"
        self.stubs = self.root / "stubs"
        for d in (self.rdir, self.outcomes, self.wake_shared, self.run_dir,
                  self.bundle_dir, self.inputs, self.stubs):
            d.mkdir(parents=True, exist_ok=True)

        self.port = _pick_free_port()
        self.base_url = "http://127.0.0.1:%d" % self.port
        self.pid_file = self.root / "data" / "local_server.pid"
        self.server_state_path = self.root / "server_state.json"
        self.sigterm_snap = self.root / "sigterm_log_snapshot.jsonl"
        self.lctl_state_path = self.root / "launchctl_state.json"
        self.lctl_calls_path = self.root / "launchctl_calls.jsonl"
        self.git_state_path = self.root / "git_state.json"
        self.py_state_path = self.root / "py_state.json"
        self.spawned_pids_file = self.root / "spawned_pids.txt"
        self.procs = []
        self.addCleanup(self._cleanup_procs)

        self.stub_server_script = self.stubs / "stub_server.py"
        self.stub_server_script.write_text(STUB_SERVER_PY, encoding="utf-8")
        self.stub_server_script.chmod(0o755)
        self._write_stubs()

        self.set_server_state({
            "health_status": 200,
            "sessions": [{"id": SESSION_A, "status": "idle"}],
            "session_by_id": {SESSION_A: {"id": SESSION_A, "host_id": HOST_ID_A, "status": "idle"}},
            "hosts": [{"host_id": HOST_ID_A, "status": "online"}],
            "write_pid_file": True,
        })
        self.set_launchctl_state({
            "host_pid": 42424,
            "loaded": [SCRATCH_LABEL, "com.swarm.wake", "com.swarm.desk"],
            "spawn_on_kickstart": True,
            "noisy_stderr": True,
        })
        self.set_git_state({"rc": 0, "stdout": "", "stderr": "stub git stderr noise\n"})
        self.set_py_state({"rc": 0, "stderr": "stub python stderr noise\n"})

        self.cfg = {
            "manager_run": str(self.run_dir),
            "expiry_hours": 6,
            "min_gap_hours": 2,
            "label": SCRATCH_LABEL,
            "pid_file": str(self.pid_file),
            "port": self.port,
            "base_url": self.base_url,
            "bundle_dir": str(self.bundle_dir),
            "omnigent_python": str(self.stubs / "stub_python"),
            "launchctl_bin": str(self.stubs / "stub_launchctl"),
            "git_bin": str(self.stubs / "stub_git"),
        }
        self.write_config(self.cfg)
        self.write_permission("Standing permission for scratch restart tests.\n")
        self.write_heartbeat(_fmt_utc(datetime.now(timezone.utc)))
        self.bind_run(self.run_dir, SESSION_A)
        self.add_restart_wake_source()

        self.why_file = self.write_input("why.txt", "batched test restart")
        self.live_file = self.write_input("live.txt", "change A\nchange B\n")
        self.after_file = self.write_input("after.txt", "re-arm timer\ncheck desk\n")

    def _cleanup_procs(self):
        pids = set()
        for p in self.procs:
            pids.add(p.pid)
        if self.spawned_pids_file.exists():
            for line in self.spawned_pids_file.read_text(encoding="utf-8").splitlines():
                if line.strip().isdigit():
                    pids.add(int(line.strip()))
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        for p in self.procs:
            try:
                p.wait(timeout=3)
            except Exception:
                pass

    def _write_stubs(self):
        lctl = self.stubs / "stub_launchctl"
        lctl.write_text('''#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path

state = json.loads(Path(%r).read_text(encoding="utf-8"))
calls = Path(%r)
with calls.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:]}) + "\\n")
if state.get("noisy_stderr"):
    sys.stderr.write("stub launchctl stderr noise\\n")
args = sys.argv[1:]
if not args:
    sys.exit(2)
cmd = args[0]
target = args[-1]
bare = target.split("/")[-1]
if cmd == "print":
    if bare not in state.get("loaded", []):
        sys.exit(113)
    print("\\tstate = running")
    if bare == %r and state.get("host_pid"):
        print("\\tpid = %%s" %% state["host_pid"])
    sys.exit(0)
if cmd == "kickstart":
    if state.get("spawn_on_kickstart"):
        p = subprocess.Popen(
            [sys.executable, %r, str(%d), %r, %r, %r, %r],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        with Path(%r).open("a", encoding="utf-8") as fh:
            fh.write(str(p.pid) + "\\n")
    sys.exit(int(state.get("kickstart_rc", 0)))
sys.exit(2)
''' % (
            str(self.lctl_state_path), str(self.lctl_calls_path), SCRATCH_LABEL,
            str(self.stub_server_script), self.port, str(self.server_state_path),
            str(self.pid_file), str(self.rdir / "log.jsonl"), str(self.sigterm_snap),
            str(self.spawned_pids_file),
        ), encoding="utf-8")
        lctl.chmod(0o755)

        git_stub = self.stubs / "stub_git"
        git_stub.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
st = json.loads(Path(%r).read_text(encoding="utf-8"))
if st.get("require_no_locks") and os.environ.get("GIT_OPTIONAL_LOCKS") != "0":
    sys.stderr.write("missing GIT_OPTIONAL_LOCKS=0\\n")
    sys.exit(99)
if st.get("stdout"):
    sys.stdout.write(st["stdout"])
if st.get("stderr"):
    sys.stderr.write(st["stderr"])
sys.exit(int(st.get("rc", 0)))
''' % str(self.git_state_path), encoding="utf-8")
        git_stub.chmod(0o755)

        py_stub = self.stubs / "stub_python"
        py_stub.write_text('''#!/usr/bin/env python3
import json, sys
from pathlib import Path
st = json.loads(Path(%r).read_text(encoding="utf-8"))
if st.get("stderr"):
    sys.stderr.write(st["stderr"])
sys.exit(int(st.get("rc", 0)))
''' % str(self.py_state_path), encoding="utf-8")
        py_stub.chmod(0o755)

    def write_config(self, cfg, check_scratch=True):
        if check_scratch:
            _assert_scratch_config(cfg, self.root)
        (self.rdir / "config.json").write_text(json.dumps(cfg, indent=1) + "\n", encoding="utf-8")

    def write_permission(self, text):
        (self.rdir / "permission.txt").write_text(text, encoding="utf-8")

    def write_heartbeat(self, ts_str):
        (self.wake_shared / "heartbeat.json").write_text(
            json.dumps({"last_pass": ts_str, "runs": 1}) + "\n", encoding="utf-8"
        )

    def write_input(self, name, content):
        p = self.inputs / name
        p.write_text(content, encoding="utf-8")
        return p

    def set_server_state(self, data):
        self.server_state_path.write_text(json.dumps(data), encoding="utf-8")

    def set_launchctl_state(self, data):
        self.lctl_state_path.write_text(json.dumps(data), encoding="utf-8")

    def set_git_state(self, data):
        self.git_state_path.write_text(json.dumps(data), encoding="utf-8")

    def set_py_state(self, data):
        self.py_state_path.write_text(json.dumps(data), encoding="utf-8")

    def start_stub_server(self):
        p = subprocess.Popen(
            [sys.executable, str(self.stub_server_script), str(self.port),
             str(self.server_state_path), str(self.pid_file),
             str(self.rdir / "log.jsonl"), str(self.sigterm_snap)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.procs.append(p)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if self.pid_file.exists():
                try:
                    with urlrequest.urlopen(self.base_url + "/health", timeout=0.5) as r:
                        if r.status in (200, 500, 503):
                            return p
                except Exception:
                    pass
            time.sleep(0.05)
        raise RuntimeError("stub server failed to start")

    def make_env(self, session=SESSION_A):
        env = dict(os.environ)
        env["SWARM_SHARED_ROOT"] = str(self.shared)
        env["SWARM_GOV_ROOT"] = str(self.gov)
        env["SWARM_SCRATCH"] = "1"
        if session is None:
            env.pop("OMNIGENT_SESSION_ID", None)
        else:
            env["OMNIGENT_SESSION_ID"] = session
        return env

    def run_restartctl(self, args, session=SESSION_A, py_flags=("-I",), script=None, cwd=None, env_extra=None):
        cmd = [sys.executable, *py_flags, str(script or RESTARTCTL), *args]
        env = dict(self.make_env(session=session), **(env_extra or {}))
        return subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True, timeout=30)

    def run_tick(self, extra_args=(), py_flags=("-I",), script=None, cwd=None, env_extra=None):
        res = self.run_restartctl(["tick", *extra_args], session=None, py_flags=py_flags, script=script,
                                  cwd=cwd, env_extra=env_extra)
        # T3 contract enforced on EVERY tick!
        self.assertEqual(res.returncode, 0, "tick exited non-zero: rc=%d out=%r err=%r" % (res.returncode, res.stdout, res.stderr))
        self.assertEqual(res.stderr, "", "tick wrote to stderr: %r" % res.stderr)
        return res

    def run_swarmctl(self, args, session=SESSION_A):
        return subprocess.run([sys.executable, "-I", str(SWARMCTL), *args],
                              env=self.make_env(session=session), capture_output=True, text=True, timeout=20)

    def bind_run(self, run_dir, session):
        res = self.run_swarmctl(["run", "bind", "--run", str(run_dir), "--session", session])
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)

    def add_restart_wake_source(self):
        res = self.run_swarmctl([
            "wake", "source", "add", "--run", str(self.run_dir),
            "--name", "restart", "--quote", "scratch test restart source", "--session", SESSION_A,
        ])
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)

    def wake_pending(self):
        res = self.run_swarmctl(["wake", "pending", "--run", str(self.run_dir), "--json"])
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        return json.loads(res.stdout)["pending"]

    def read_log(self, with_tick_ok=False):
        p = self.rdir / "log.jsonl"
        if not p.exists():
            return []
        rows = [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
        # tick_ok = the marker every successful tick ends with; hidden unless a test asks for it
        return rows if with_tick_ok else [r for r in rows if r.get("event") != "tick_ok"]

    def append_log_row(self, row):
        with (self.rdir / "log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")

    def seed_installed(self):
        self.append_log_row({"ts": _fmt_utc(datetime.now(timezone.utc) - timedelta(hours=3)), "event": "installed"})

    def create_request(self, why=None, live=None, after=None):
        res = self.run_restartctl([
            "request", "--run", str(self.run_dir),
            "--why-file", str(why or self.why_file),
            "--live-file", str(live or self.live_file),
            "--after-file", str(after or self.after_file),
        ])
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        return res.stdout.strip().split()[1]

    def kickstart_calls(self):
        if not self.lctl_calls_path.exists():
            return []
        rows = [json.loads(ln) for ln in self.lctl_calls_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return [r["argv"] for r in rows if r["argv"] and r["argv"][0] == "kickstart"]

    def pid_alive(self, pid):
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    # --- T1: happy path + done notice ---
    def test_T1_two_quiet_ticks_restart_verify_and_wake(self):
        self.seed_installed()
        self.set_git_state({"rc": 0, "stdout": "", "stderr": "git noise\n", "require_no_locks": True})
        srv = self.start_stub_server()
        old_pid = srv.pid
        req_id = self.create_request()

        r1 = self.run_tick()
        self.assertEqual(r1.stdout, "")
        self.assertTrue(self.pid_alive(old_pid))
        self.assertEqual(self.kickstart_calls(), [])

        r2 = self.run_tick()
        self.assertEqual(r2.stdout, "")
        srv.wait(timeout=5)
        self.assertFalse(self.pid_alive(old_pid))

        # Verify `stopping` was already written to log.jsonl BEFORE SIGTERM reached old server
        self.assertTrue(self.sigterm_snap.exists(), "stub server never saw SIGTERM")
        snap_rows = [json.loads(ln) for ln in self.sigterm_snap.read_text(encoding="utf-8").splitlines() if ln.strip()]
        stopping_rows = [r for r in snap_rows if r.get("event") == "stopping" and r.get("id") == req_id]
        self.assertEqual(len(stopping_rows), 1)
        self.assertEqual(stopping_rows[0]["old_pid"], old_pid)
        self.assertTrue(stopping_rows[0]["old_lstart"])
        self.assertEqual(stopping_rows[0]["old_host_pid"], 42424)

        ks = self.kickstart_calls()
        self.assertEqual(len(ks), 1)
        self.assertEqual(ks[0][:2], ["kickstart", "-k"])
        self.assertTrue(ks[0][2].endswith("/" + SCRATCH_LABEL))

        events = [r["event"] for r in self.read_log() if r.get("id") == req_id]
        self.assertEqual(events, ["requested", "tick", "stopping", "starting", "up"])

        pend = self.wake_pending()
        self.assertEqual(len(pend), 1)
        self.assertEqual(pend[0]["source"], "restart")
        self.assertEqual(pend[0]["key"], req_id)
        data = pend[0]["event"]["data"]
        self.assertLess(len(json.dumps(data).encode("utf-8")), 900)
        self.assertEqual(set(data.keys()), {"id", "outcome", "old_pid", "new_pid", "restarted_at", "checks"})
        self.assertEqual(data["outcome"], "up")
        self.assertEqual(data["old_pid"], old_pid)
        self.assertNotEqual(data["new_pid"], old_pid)

        # Close via done -> next tick prints one-time success notice, following tick is silent
        res_done = self.run_restartctl(["done", "--id", req_id])
        self.assertEqual(res_done.returncode, 0, res_done.stderr + res_done.stdout)
        r3 = self.run_tick()
        self.assertIn("Omnigent restarted", r3.stdout)
        self.assertIn(req_id, r3.stdout)
        self.assertIn("manager resumed", r3.stdout)
        r4 = self.run_tick()
        self.assertEqual(r4.stdout, "")

    # --- D1: missing or empty permission.txt ---
    def test_D1_missing_or_empty_permission(self):
        self.seed_installed()
        srv = self.start_stub_server()
        (self.rdir / "permission.txt").unlink()
        req1 = self.create_request()
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["event"], "refused")
        self.assertEqual(self.read_log()[-1]["reason"], "missing_permission")
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

        self.write_permission("   \n\t\n")
        req2 = self.create_request()
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["event"], "refused")
        self.assertEqual(self.read_log()[-1]["id"], req2)
        self.assertEqual(self.read_log()[-1]["reason"], "missing_permission")
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

    # --- D2, D2b, D2c, D2d: busy sessions ---
    def test_D2_D2b_D2c_busy_session_statuses(self):
        self.seed_installed()
        srv = self.start_stub_server()
        req_id = self.create_request()
        for status in ("running", "waiting", "launching"):
            self.set_server_state({
                "sessions": [{"id": "s1", "status": "idle"}, {"id": "s2", "status": status}],
                "session_by_id": {SESSION_A: {"id": SESSION_A, "host_id": HOST_ID_A}},
                "hosts": [{"host_id": HOST_ID_A, "status": "online"}],
            })
            self.run_tick()
            self.run_tick()
            last = self.read_log()[-1]
            self.assertEqual(last["state"], "waiting")
            self.assertEqual(last["blocked_by"], "session_busy:" + status)
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

    def test_D2d_busy_session_on_page_2(self):
        self.seed_installed()
        srv = self.start_stub_server()
        self.set_server_state({
            "session_pages": {
                "_first": {"data": [{"id": "p1", "status": "idle"}], "last_id": "p1", "has_more": True},
                "p1": {"data": [{"id": "p2", "status": "running"}], "last_id": "p2", "has_more": False},
            },
            "session_by_id": {SESSION_A: {"id": SESSION_A, "host_id": HOST_ID_A}},
            "hosts": [{"host_id": HOST_ID_A, "status": "online"}],
        })
        self.create_request()
        self.run_tick()
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["blocked_by"], "session_busy:running")
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

    # --- D3: quiet on one tick only ---
    def test_D3_quiet_on_one_tick_only(self):
        self.seed_installed()
        srv = self.start_stub_server()
        req_id = self.create_request()
        self.run_tick()
        last = self.read_log()[-1]
        self.assertEqual(last["event"], "tick")
        self.assertEqual(last["id"], req_id)
        self.assertEqual(last["quiet_count"], 1)
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

    # --- D4: open attempt 1h blocks, 5h does not ---
    def test_D4_open_attempt_1h_blocks_5h_allows(self):
        self.seed_installed()
        srv = self.start_stub_server()
        now = datetime.now(timezone.utc)
        ym = now.strftime("%Y-%m")
        ledger = self.outcomes / ("attempts-%s.jsonl" % ym)
        ledger.write_text(json.dumps({
            "event": "start", "attempt_id": "run:001:a1", "ts": _fmt_utc(now - timedelta(hours=1)),
        }) + "\n", encoding="utf-8")
        req_id = self.create_request()
        self.run_tick()
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["blocked_by"], "attempt_open:run:001:a1")
        self.assertTrue(self.pid_alive(srv.pid))

        # Same attempt 5 hours old does NOT block
        ledger.write_text(json.dumps({
            "event": "start", "attempt_id": "run:001:a1", "ts": _fmt_utc(now - timedelta(hours=5)),
        }) + "\n", encoding="utf-8")
        self.run_tick()
        self.run_tick()
        srv.wait(timeout=5)
        self.assertEqual([r["event"] for r in self.read_log() if r.get("id") == req_id][-1], "up")

    # --- D4b: month split ---
    def test_D4b_ledger_month_split(self):
        self.seed_installed()
        srv = self.start_stub_server()
        now = datetime.now(timezone.utc)
        prev_ym = (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        curr_ym = now.strftime("%Y-%m")
        prev_file = self.outcomes / ("attempts-%s.jsonl" % prev_ym)
        curr_file = self.outcomes / ("attempts-%s.jsonl" % curr_ym)
        prev_file.write_text(json.dumps({
            "event": "start", "attempt_id": "run:split:a1", "ts": _fmt_utc(now - timedelta(hours=1)),
        }) + "\n", encoding="utf-8")
        req_id = self.create_request()
        self.run_tick()
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["blocked_by"], "attempt_open:run:split:a1")
        self.assertTrue(self.pid_alive(srv.pid))

        # Close it in current month's file -> now unblocked
        curr_file.write_text(json.dumps({
            "event": "close", "attempt_id": "run:split:a1", "ts": _fmt_utc(now - timedelta(minutes=5)),
        }) + "\n", encoding="utf-8")
        self.run_tick()
        self.run_tick()
        srv.wait(timeout=5)
        self.assertEqual([r["event"] for r in self.read_log() if r.get("id") == req_id][-1], "up")

    # --- D4c: ledger folder unreadable ---
    def test_D4c_ledger_folder_unreadable(self):
        self.seed_installed()
        srv = self.start_stub_server()
        self.outcomes.chmod(0o000)
        self.addCleanup(lambda: self.outcomes.chmod(0o755))
        self.create_request()
        self.run_tick()
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["blocked_by"], "ledger_unreadable")
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

    # --- D5, D5b, D5c: git dirty / git error / import failure ---
    def test_D5_D5b_D5c_bundle_and_import_checks(self):
        self.seed_installed()
        srv = self.start_stub_server()
        self.create_request()

        self.set_git_state({"rc": 0, "stdout": " M config.yaml\n", "stderr": ""})
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["blocked_by"], "bundle_dirty")

        self.set_git_state({"rc": 128, "stdout": "", "stderr": "fatal: not a git repo\n"})
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["blocked_by"], "git_error")

        self.set_git_state({"rc": 0, "stdout": "", "stderr": ""})
        self.set_py_state({"rc": 1, "stderr": "SyntaxError: bad patch\n"})
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["blocked_by"], "import_check_failed")

        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

    # --- D6: cooldown 30 min blocks; closed never triggers cooldown or notice ---
    def test_D6_cooldown_and_closed_no_cooldown_no_notice(self):
        self.seed_installed()
        srv = self.start_stub_server()
        ago30 = _fmt_utc(datetime.now(timezone.utc) - timedelta(minutes=30))

        # A closed (refused) request 30m ago must NOT trigger cooldown or restart notice
        self.append_log_row({"ts": ago30, "event": "requested", "id": "r-prev-ref", "run": str(self.run_dir), "session": SESSION_A})
        self.append_log_row({"ts": ago30, "event": "refused", "id": "r-prev-ref", "reason": "test"})
        self.append_log_row({"ts": ago30, "event": "closed", "id": "r-prev-ref", "from": "refused"})
        r_idle = self.run_tick()
        self.assertEqual(r_idle.stdout, "", "closed request must never print restart notice")

        req_ok = self.create_request()
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["event"], "tick")
        self.assertEqual(self.read_log()[-1]["quiet_count"], 1)
        self.run_restartctl(["cancel", "--id", req_ok])

        # Now seed an actual completed restart 30m ago -> must refuse with cooldown_active
        self.append_log_row({"ts": ago30, "event": "requested", "id": "r-prev-up", "run": str(self.run_dir), "session": SESSION_A})
        self.append_log_row({"ts": ago30, "event": "up", "id": "r-prev-up"})
        self.append_log_row({"ts": ago30, "event": "done", "id": "r-prev-up"})
        self.append_log_row({"ts": ago30, "event": "notice", "id": "r-prev-up", "kind": "done_notice"})

        req_blocked = self.create_request()
        self.run_tick()
        last = self.read_log()[-1]
        self.assertEqual(last["event"], "refused")
        self.assertEqual(last["id"], req_blocked)
        self.assertEqual(last["reason"], "cooldown_active")
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

    # --- D7: expired request ---
    def test_D7_expired_request(self):
        self.seed_installed()
        srv = self.start_stub_server()
        req_id = self.create_request()
        # Rewrite log row expires to 5 min ago
        rows = self.read_log()
        for r in rows:
            if r.get("id") == req_id and r.get("event") == "requested":
                r["expires"] = _fmt_utc(datetime.now(timezone.utc) - timedelta(minutes=5))
        (self.rdir / "log.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        self.run_tick()
        last = self.read_log()[-1]
        self.assertEqual(last["event"], "expired")
        self.assertEqual(last["id"], req_id)
        pend = self.wake_pending()
        self.assertEqual(len(pend), 1)
        self.assertEqual(pend[0]["event"]["data"]["outcome"], "expired")
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

    # --- D8: request file edited after filing ---
    def test_D8_request_file_edited_sha_mismatch(self):
        self.seed_installed()
        srv = self.start_stub_server()
        req_id = self.create_request()
        req_file = self.rdir / "requests" / (req_id + ".json")
        req_file.write_text(req_file.read_text(encoding="utf-8") + " ", encoding="utf-8")
        self.run_tick()
        last = self.read_log()[-1]
        self.assertEqual(last["event"], "refused")
        self.assertEqual(last["reason"], "request_sha_mismatch")
        self.assertEqual(self.wake_pending()[0]["event"]["data"]["outcome"], "refused")
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

    # --- D9: wake job unloaded or restart source missing ---
    def test_D9_wake_job_unloaded_or_source_missing(self):
        self.seed_installed()
        srv = self.start_stub_server()
        self.create_request()

        self.set_launchctl_state({"host_pid": 42424, "loaded": [SCRATCH_LABEL, "com.swarm.desk"], "spawn_on_kickstart": True})
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["blocked_by"], "wake_job_unloaded")

        self.set_launchctl_state({"host_pid": 42424, "loaded": [SCRATCH_LABEL, "com.swarm.wake"], "spawn_on_kickstart": True})
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["blocked_by"], "desk_job_unloaded")

        self.set_launchctl_state({"host_pid": 42424, "loaded": [SCRATCH_LABEL, "com.swarm.wake", "com.swarm.desk"], "spawn_on_kickstart": True})
        self.write_heartbeat(_fmt_utc(datetime.now(timezone.utc) - timedelta(minutes=10)))
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["blocked_by"], "wake_heartbeat_stale")

        self.write_heartbeat(_fmt_utc(datetime.now(timezone.utc)))
        (self.run_dir / "wake" / "sources" / "restart.json").unlink()
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["blocked_by"], "restart_source_missing")

        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

    # --- D10: cancelled request ---
    def test_D10_cancelled_request(self):
        self.seed_installed()
        srv = self.start_stub_server()
        req_id = self.create_request()
        self.run_restartctl(["cancel", "--id", req_id])
        self.run_tick()
        self.run_tick()
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

    # --- D11: config label changed to another launchd job ---
    def test_D11_disallowed_config_label(self):
        self.seed_installed()
        srv = self.start_stub_server()
        bad_cfg = dict(self.cfg, label="com.example.other-job")
        self.write_config(bad_cfg, check_scratch=False)
        req_id = self.create_request()
        self.run_tick()
        last = self.read_log()[-1]
        self.assertEqual(last["event"], "refused")
        self.assertEqual(last["id"], req_id)
        self.assertIn("disallowed config label", last["reason"])
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

    # --- D12: sessions unreadable or stuck cursor ---
    def test_D12_sessions_unreadable_and_stuck_cursor(self):
        self.seed_installed()
        self.create_request()
        # Server not even running -> connection refused
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["blocked_by"], "sessions_unreadable")
        self.assertEqual(self.kickstart_calls(), [])

        # Server returns stuck cursor
        srv = self.start_stub_server()
        self.set_server_state({
            "session_pages": {
                "_first": {"data": [{"id": "p1", "status": "idle"}], "last_id": "p1", "has_more": True},
                "p1": {"data": [{"id": "p1", "status": "idle"}], "last_id": "p1", "has_more": True},
            },
        })
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["blocked_by"], "sessions_stuck_cursor")
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

    # --- D13: pid file port or listener mismatch ---
    def test_D13_pidfile_port_and_listener_mismatch(self):
        self.seed_installed()
        srv = self.start_stub_server()
        # Case A: wrong port on line 2
        self.pid_file.write_text("%d\n%d\n" % (srv.pid, self.port + 1), encoding="utf-8")
        req1 = self.create_request()
        self.run_tick()
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["event"], "refused")
        self.assertEqual(self.read_log()[-1]["reason"], "pid_file_port_mismatch")
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertEqual(self.kickstart_calls(), [])

        # Case B: line 1 is not the listener on port
        bystander = subprocess.Popen(["/bin/sleep", "60"])
        self.procs.append(bystander)
        self.pid_file.write_text("%d\n%d\n" % (bystander.pid, self.port), encoding="utf-8")
        req2 = self.create_request()
        self.run_tick()
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["event"], "refused")
        self.assertEqual(self.read_log()[-1]["id"], req2)
        self.assertEqual(self.read_log()[-1]["reason"], "pid_not_listener")
        self.assertTrue(self.pid_alive(srv.pid))
        self.assertTrue(self.pid_alive(bystander.pid))
        self.assertEqual(self.kickstart_calls(), [])

    # --- D14: in stopping, recycled pid with different lstart is never signalled ---
    def test_D14_recycled_pid_never_signalled(self):
        self.seed_installed()
        bystander = subprocess.Popen(["/bin/sleep", "60"])
        self.procs.append(bystander)
        req_id = self.create_request()
        self.append_log_row({
            "ts": _fmt_utc(datetime.now(timezone.utc)), "event": "stopping", "id": req_id,
            "old_pid": bystander.pid, "old_lstart": "Mon Jan  1 00:00:00 2020", "old_host_pid": 42424,
        })
        self.run_tick()
        self.assertTrue(self.pid_alive(bystander.pid), "recycled pid with different lstart was signalled!")
        self.assertIsNone(bystander.poll())

    # --- D15: old server survives SIGTERM and SIGKILL -> no kickstart, 1 alert, still stopping ---
    def test_D15_unsignallable_server_survives_sigkill(self):
        self.seed_installed()
        # Simulate an uninterruptible-sleep (U-state) server surviving SIGTERM + SIGKILL
        stub_ps = self.stubs / "stub_ps_stuck"
        stuck_lstart = "Mon Jan  1 00:00:00 2020"
        stub_ps.write_text("#!/bin/sh\necho 'U    %s'\n" % stuck_lstart, encoding="utf-8")
        stub_ps.chmod(0o755)
        victim = subprocess.Popen(
            [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"]
        )
        self.procs.append(victim)
        time.sleep(0.1)

        self.write_config(dict(self.cfg, ps_bin=str(stub_ps)))
        req_id = self.create_request()
        self.append_log_row({
            "ts": _fmt_utc(datetime.now(timezone.utc)), "event": "stopping", "id": req_id,
            "old_pid": victim.pid, "old_lstart": stuck_lstart, "old_host_pid": 42424,
        })

        # Use narrow in-process wait constants so D15 runs fast without test-only config keys
        loader = importlib.machinery.SourceFileLoader("restartctl_d15", str(RESTARTCTL))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)

        def run_fast_tick():
            out_buf, err_buf = StringIO(), StringIO()
            with patch.dict(os.environ, self.make_env(session=None), clear=True), \
                 patch.object(mod, "SIGTERM_WAIT_S", 0.2), \
                 patch.object(mod, "SIGKILL_WAIT_S", 0.2), \
                 redirect_stdout(out_buf), redirect_stderr(err_buf):
                mod.cmd_tick(type("Args", (), {"base": None})())
            self.assertEqual(err_buf.getvalue(), "")
            return out_buf.getvalue()

        r1_out = run_fast_tick()
        self.assertIn("did not stop", r1_out)
        self.assertEqual(self.kickstart_calls(), [])

        # Ticks 2, 3, 4: silent (alert printed only once), still stopping, never kickstarts
        for _ in range(3):
            self.assertEqual(run_fast_tick(), "")
            self.assertEqual(self.kickstart_calls(), [])

        events = [r["event"] for r in self.read_log() if r.get("id") == req_id]
        self.assertNotIn("starting", events)
        self.assertEqual(events.count("stop_failed"), 3)
        self.assertEqual(events.count("alert"), 1)

    # --- F1 & F2: recovery from stopping (before stop / after stop before kickstart) ---
    def test_F1_and_F2_recovery_from_stopping(self):
        self.seed_installed()
        # F1: tick killed right after logging stopping (old server still alive)
        srv = self.start_stub_server()
        lstart = subprocess.check_output(["/bin/ps", "-o", "lstart=", "-p", str(srv.pid)], text=True).strip()
        req1 = self.create_request()
        self.append_log_row({
            "ts": _fmt_utc(datetime.now(timezone.utc)), "event": "stopping", "id": req1,
            "old_pid": srv.pid, "old_lstart": lstart, "old_host_pid": 42424,
        })
        self.run_tick()
        srv.wait(timeout=5)
        self.assertEqual([r["event"] for r in self.read_log() if r.get("id") == req1][-1], "up")
        self.run_restartctl(["done", "--id", req1])

        # Stop the newly spawned stub server so port is free for F2
        self._cleanup_procs()
        self.procs = []
        if self.spawned_pids_file.exists():
            self.spawned_pids_file.unlink()
        if self.lctl_calls_path.exists():
            self.lctl_calls_path.unlink()

        # F2: tick killed after server already died, before kickstart
        dead = subprocess.Popen(["/usr/bin/true"])
        dead.wait()
        req2 = self.create_request()
        self.append_log_row({
            "ts": _fmt_utc(datetime.now(timezone.utc)), "event": "stopping", "id": req2,
            "old_pid": dead.pid, "old_lstart": "Mon Jan  1 00:00:00 2020", "old_host_pid": 42424,
        })
        self.run_tick()
        self.assertEqual(len(self.kickstart_calls()), 1)
        self.assertEqual([r["event"] for r in self.read_log() if r.get("id") == req2][-1], "up")

    # --- F3: starting with /health 200 but /v1/hosts offline ---
    def test_F3_starting_health_200_host_offline_stays_starting(self):
        self.seed_installed()
        srv = self.start_stub_server()
        self.set_server_state({
            "health_status": 200,
            "session_by_id": {SESSION_A: {"id": SESSION_A, "host_id": HOST_ID_A}},
            "hosts": [{"host_id": HOST_ID_A, "status": "offline"}],
        })
        req_id = self.create_request()
        self.append_log_row({
            "ts": _fmt_utc(datetime.now(timezone.utc)), "event": "starting", "id": req_id,
            "old_pid": srv.pid + 99999,
        })
        r = self.run_tick()
        self.assertEqual(r.stdout, "")
        self.assertEqual(self.read_log()[-1]["failed_check"], "host_offline")
        self.assertEqual(self.wake_pending(), [])

    # --- F4: starting with server on another port ---
    def test_F4_starting_wrong_port_stays_starting(self):
        self.seed_installed()
        srv = self.start_stub_server()
        self.pid_file.write_text("%d\n%d\n" % (srv.pid, self.port + 2), encoding="utf-8")
        req_id = self.create_request()
        self.append_log_row({
            "ts": _fmt_utc(datetime.now(timezone.utc)), "event": "starting", "id": req_id,
            "old_pid": srv.pid + 99999,
        })
        r = self.run_tick()
        self.assertEqual(r.stdout, "")
        self.assertEqual(self.read_log()[-1]["failed_check"], "pid_file_not_ready")
        self.assertEqual(self.wake_pending(), [])

    # --- F5: 5m second kickstart, 10m alert once across 10 ticks, never 3rd, recovery once ---
    def test_F5_starting_5m_retry_10m_alert_and_recovery_once(self):
        self.seed_installed()
        self.set_launchctl_state({
            "host_pid": 42424,
            "loaded": [SCRATCH_LABEL, "com.swarm.wake", "com.swarm.desk"],
            "spawn_on_kickstart": False,
        })
        req_id = self.create_request()
        dead = subprocess.Popen(["/usr/bin/true"])
        dead.wait()
        t_6m_ago = _fmt_utc(datetime.now(timezone.utc) - timedelta(minutes=6))
        self.append_log_row({"ts": t_6m_ago, "event": "stopping", "id": req_id, "old_pid": dead.pid, "old_lstart": "Mon Jan  1 00:00:00 2020"})
        self.append_log_row({"ts": t_6m_ago, "event": "starting", "id": req_id, "kickstart_no": 1})

        # At 6 min: fires exactly one more kickstart -k (2nd), no alert yet
        r_5m = self.run_tick()
        self.assertEqual(r_5m.stdout, "")
        self.assertEqual(len(self.kickstart_calls()), 1)

        # Backdate starting to 11 min ago -> across 10 ticks: 1 alert total, NEVER a 3rd kickstart
        rows = self.read_log()
        t_11m_ago = _fmt_utc(datetime.now(timezone.utc) - timedelta(minutes=11))
        for r in rows:
            if r.get("id") == req_id and r.get("event") == "starting":
                r["ts"] = t_11m_ago
        (self.rdir / "log.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

        outputs = [self.run_tick().stdout for _ in range(10)]
        non_empty = [o for o in outputs if o]
        self.assertEqual(len(non_empty), 1, "expected exactly 1 alert across 10 ticks: %r" % outputs)
        self.assertIn("Omnigent did not come back after restart " + req_id, non_empty[0])
        self.assertEqual(len(self.kickstart_calls()), 1, "must never run a 3rd kickstart")

        # Now bring server back -> recovery announced ONCE, then silent
        self.start_stub_server()
        r_rec = self.run_tick()
        self.assertIn("Omnigent recovered for restart " + req_id, r_rec.stdout)
        self.assertEqual(len(self.wake_pending()), 1)
        r_after = self.run_tick()
        self.assertEqual(r_after.stdout, "")

    # --- F6: up with no done after 20 min -> alert once ---
    def test_F6_up_no_done_after_20m_alert_once(self):
        self.seed_installed()
        req_id = self.create_request()
        t_21m_ago = _fmt_utc(datetime.now(timezone.utc) - timedelta(minutes=21))
        self.append_log_row({"ts": t_21m_ago, "event": "up", "id": req_id})
        r1 = self.run_tick()
        self.assertEqual(
            r1.stdout.strip(),
            "Omnigent is back but the manager has not resumed; open its chat and write: resume.",
        )
        r2 = self.run_tick()
        self.assertEqual(r2.stdout, "")

    # --- T2: first tick prints installed once; subsequent empty ticks print 0 bytes ---
    def test_T2_installed_once_then_silent(self):
        r1 = self.run_tick()
        self.assertEqual(r1.stdout, "restart tick installed\n")
        self.assertEqual(self.read_log()[0]["event"], "installed")
        r2 = self.run_tick()
        self.assertEqual(r2.stdout, "")
        r3 = self.run_tick()
        self.assertEqual(r3.stdout, "")

    # --- T4: injected internal exception -> exit 0, empty stderr, 1 log line, 1 alert line ---
    def test_T4_injected_internal_exception(self):
        self.seed_installed()
        mutated = self.root / "restartctl_boom"
        src = RESTARTCTL.read_text(encoding="utf-8")
        target = "def _tick_locked(args, rdir, sroot):\n"
        self.assertIn(target, src)
        patched = src.replace(target, target + '    raise RuntimeError("injected_boom")\n', 1)
        self.assertNotEqual(src, patched)
        mutated.write_text(patched, encoding="utf-8")
        mutated.chmod(0o755)

        before_len = len(self.read_log())
        r1 = self.run_tick(script=mutated)
        after_rows = self.read_log()
        self.assertEqual(len(after_rows), before_len + 1)
        self.assertEqual(after_rows[-1]["event"], "error")
        self.assertEqual(len(r1.stdout.strip().splitlines()), 1)
        self.assertIn("unexpected error", r1.stdout)

        # Second consecutive error: still exit 0 / empty stderr, no duplicate alert
        r2 = self.run_tick(script=mutated)
        self.assertEqual(r2.stdout, "")

    # --- T5: why/live/after never appear in stdout or wake data ---
    def test_T5_no_free_text_in_stdout_or_wake_data(self):
        markers = ("WHY_TEXT_MARKER_741", "LIVE_TEXT_MARKER_742", "AFTER_TEXT_MARKER_743")
        why_f = self.write_input("m_why.txt", markers[0])
        live_f = self.write_input("m_live.txt", markers[1])
        after_f = self.write_input("m_after.txt", markers[2])

        srv = self.start_stub_server()
        req_id = self.create_request(why=why_f, live=live_f, after=after_f)
        all_stdout = [self.run_tick().stdout, self.run_tick().stdout]
        srv.wait(timeout=5)
        self.run_restartctl(["done", "--id", req_id])
        all_stdout.append(self.run_tick().stdout)

        joined_out = "\n".join(all_stdout)
        log_text = (self.rdir / "log.jsonl").read_text(encoding="utf-8")
        ev_file = self.run_dir / "wake" / "events" / "restart" / (req_id + ".json")
        ev_text = ev_file.read_text(encoding="utf-8")
        for m in markers:
            self.assertNotIn(m, joined_out)
            self.assertNotIn(m, log_text)
            self.assertNotIn(m, ev_text)

    # --- C1, C2, C3: mutation controls ---
    def _mutate_script(self, name, target, replacement):
        src = RESTARTCTL.read_text(encoding="utf-8")
        self.assertIn(target, src, "mutation target not found for %s" % name)
        patched = src.replace(target, replacement, 1)
        self.assertNotEqual(src, patched)
        bin_dir = self.shared / "bin"
        bin_dir.mkdir(exist_ok=True)
        sw_link = bin_dir / "swarmctl"
        if not sw_link.exists():
            sw_link.symlink_to(SWARMCTL)
        out = self.root / name
        out.write_text(patched, encoding="utf-8")
        out.chmod(0o755)
        return out

    def test_C1_remove_second_look_restarts_D3(self):
        self.seed_installed()
        srv = self.start_stub_server()
        req_id = self.create_request()
        mut = self._mutate_script(
            "restartctl_c1",
            '    if req["quiet_count"] < 1:',
            '    if False:',
        )
        self.run_tick(script=mut)
        srv.wait(timeout=5)
        self.assertEqual([r["event"] for r in self.read_log() if r.get("id") == req_id][-1], "up")

    def test_C2_unreadable_sessions_empty_restarts_D12(self):
        self.seed_installed()
        srv = self.start_stub_server()
        self.set_server_state({
            "sessions_status": 500,
            "health_status": 200,
            "session_by_id": {SESSION_A: {"id": SESSION_A, "host_id": HOST_ID_A}},
            "hosts": [{"host_id": HOST_ID_A, "status": "online"}],
        })
        req_id = self.create_request()
        mut = self._mutate_script(
            "restartctl_c2",
            '            return False, "sessions_unreadable"',
            '            return True, None',
        )
        self.run_tick(script=mut)
        self.run_tick(script=mut)
        srv.wait(timeout=5)
        self.assertEqual([r["event"] for r in self.read_log() if r.get("id") == req_id][-1], "up")

    def test_C3_drop_waiting_from_busy_restarts_D2b(self):
        self.seed_installed()
        srv = self.start_stub_server()
        self.set_server_state({
            "sessions": [{"id": "s1", "status": "waiting"}],
            "session_by_id": {SESSION_A: {"id": SESSION_A, "host_id": HOST_ID_A}},
            "hosts": [{"host_id": HOST_ID_A, "status": "online"}],
        })
        req_id = self.create_request()
        mut = self._mutate_script(
            "restartctl_c3",
            'BUSY_STATUSES = frozenset(("running", "waiting", "launching"))',
            'BUSY_STATUSES = frozenset(("running", "launching"))',
        )
        self.run_tick(script=mut)
        self.run_tick(script=mut)
        srv.wait(timeout=5)
        self.assertEqual([r["event"] for r in self.read_log() if r.get("id") == req_id][-1], "up")

    # --- R1 (074V): idempotent wake reconciliation for up / refused / expired ---
    def test_R1_wake_reconciliation_failed_emit_and_crash_all_outcomes(self):
        self.seed_installed()
        now = datetime.now(timezone.utc)
        now_ts = _fmt_utc(now)
        src_file = self.run_dir / "wake" / "sources" / "restart.json"
        saved_src = src_file.read_text(encoding="utf-8")

        # (a) Failed emit on refused: remove restart source so emit fails, then restore and reconcile
        req_ref = self.create_request()
        (self.rdir / "permission.txt").unlink()
        src_file.unlink()
        self.run_tick()
        self.assertEqual(self.read_log()[-1]["event"], "wake_emit_failed")
        self.assertEqual(self.wake_pending(), [])
        # Restore source -> next tick reconciles and emits refused wake event
        src_file.write_text(saved_src, encoding="utf-8")
        self.run_tick()
        pend = self.wake_pending()
        self.assertEqual(len(pend), 1, "refused wake event was not reconciled on next tick")
        self.assertEqual(pend[0]["key"], req_ref)
        self.assertEqual(pend[0]["event"]["data"]["outcome"], "refused")
        # Next tick is idempotent (no duplicate emit or failure)
        before_n = len(self.read_log())
        self.run_tick()
        self.assertNotIn("wake_emit_failed", [r["event"] for r in self.read_log()[before_n:]])
        self.assertEqual(self.run_restartctl(["done", "--id", req_ref]).returncode, 0)

        # (b) Failed emit on expired -> restore source -> reconciled
        self.write_permission("Standing permission.\n")
        req_exp = self.create_request()
        rows = self.read_log()
        for r in rows:
            if r.get("id") == req_exp and r.get("event") == "requested":
                r["expires"] = _fmt_utc(now - timedelta(minutes=5))
        (self.rdir / "log.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        src_file.unlink()
        self.run_tick()
        self.assertEqual(self.wake_pending(), [])
        src_file.write_text(saved_src, encoding="utf-8")
        self.run_tick()
        pend = self.wake_pending()
        self.assertEqual(len(pend), 1, "expired wake event was not reconciled on next tick")
        self.assertEqual(pend[0]["key"], req_exp)
        self.assertEqual(pend[0]["event"]["data"]["outcome"], "expired")
        self.assertEqual(self.run_restartctl(["done", "--id", req_exp]).returncode, 0)

        # (c) Interrupted transition (crash right after logging up, no wake event on disk)
        req_up = self.create_request()
        self.append_log_row({
            "ts": now_ts, "event": "up", "id": req_up,
            "old_pid": 11111, "new_pid": 22222, "host_id": HOST_ID_A,
            "checks": {"pid_file": True, "health": True, "host_online": True, "jobs_loaded": True},
        })
        self.assertEqual(self.wake_pending(), [])
        self.run_tick()
        pend = self.wake_pending()
        self.assertEqual(len(pend), 1, "up wake event was not reconciled after crash")
        self.assertEqual(pend[0]["key"], req_up)
        self.assertEqual(pend[0]["event"]["data"]["outcome"], "up")
        self.assertEqual(pend[0]["event"]["data"]["new_pid"], 22222)
        self.assertEqual(self.run_restartctl(["done", "--id", req_up]).returncode, 0)

        # (d) Already acked in wake ledger (even if event file absent): never re-emits
        req_ack = self.create_request()
        self.append_log_row({"ts": now_ts, "event": "refused", "id": req_ack, "reason": "test_acked"})
        ack_path = self.run_dir / "wake" / "acks" / "restart" / (req_ack + ".json")
        ack_path.parent.mkdir(parents=True, exist_ok=True)
        ack_path.write_text(json.dumps({"key": req_ack}) + "\n", encoding="utf-8")
        self.run_tick()
        ev_path = self.run_dir / "wake" / "events" / "restart" / (req_ack + ".json")
        self.assertFalse(ev_path.exists(), "must not re-emit when wake ack already exists")

    # --- R2 (074V): retry kickstart fails closed on ps failure and busy configured port ---
    def test_R2_retry_kickstart_fail_closed_on_ps_failure_and_busy_port(self):
        self.seed_installed()
        self.set_launchctl_state({
            "host_pid": 42424,
            "loaded": [SCRATCH_LABEL, "com.swarm.wake", "com.swarm.desk"],
            "spawn_on_kickstart": False,
        })
        # (a) Real live scratch process + failing ps stub (both noisy and silent exit 1)
        live_proc = subprocess.Popen(["/bin/sleep", "60"])
        self.procs.append(live_proc)
        real_lstart = subprocess.check_output(
            ["/bin/ps", "-o", "lstart=", "-p", str(live_proc.pid)], text=True
        ).strip()
        for idx, body in enumerate((
            "#!/bin/sh\necho 'ps broken' >&2\nexit 1\n",
            "#!/bin/sh\nexit 1\n",
        )):
            bad_ps = self.stubs / ("bad_ps_%d" % idx)
            bad_ps.write_text(body, encoding="utf-8")
            bad_ps.chmod(0o755)
            self.write_config(dict(self.cfg, ps_bin=str(bad_ps)))
            req_id = self.create_request()
            t_6m = _fmt_utc(datetime.now(timezone.utc) - timedelta(minutes=6))
            self.append_log_row({"ts": t_6m, "event": "stopping", "id": req_id, "old_pid": live_proc.pid, "old_lstart": real_lstart})
            self.append_log_row({"ts": t_6m, "event": "starting", "id": req_id, "kickstart_no": 1})
            self.run_tick()
            self.assertEqual(self.kickstart_calls(), [], "retry kickstart ran despite failing ps stub #%d" % idx)
            self.append_log_row({"ts": _fmt_utc(datetime.now(timezone.utc)), "event": "cancelled", "id": req_id})

        # (b) Real ps + dead old_pid, but a live scratch server still listens on configured port -> no retry kickstart
        self.write_config(self.cfg)
        srv = self.start_stub_server()
        self.pid_file.unlink()  # prevent verify_recovery from passing so retry path is reached
        dead = subprocess.Popen(["/usr/bin/true"])
        dead.wait()
        req_busy = self.create_request()
        t_6m = _fmt_utc(datetime.now(timezone.utc) - timedelta(minutes=6))
        self.append_log_row({"ts": t_6m, "event": "stopping", "id": req_busy, "old_pid": dead.pid, "old_lstart": "Mon Jan  1 00:00:00 2020"})
        self.append_log_row({"ts": t_6m, "event": "starting", "id": req_busy, "kickstart_no": 1})
        self.run_tick()
        self.assertEqual(self.kickstart_calls(), [], "retry kickstart ran while configured port still had listener %d" % srv.pid)

    # --- R3 (074V): error alert dedup over 3+ consecutive failures, recovery, and corrupt log ---
    def test_R3_internal_error_alert_dedup_streak_and_recovery(self):
        self.seed_installed()
        mut = self._mutate_script(
            "restartctl_r3_boom",
            "def _tick_locked(args, rdir, sroot):\n",
            'def _tick_locked(args, rdir, sroot):\n    raise RuntimeError("boom_streak")\n',
        )
        # 4 consecutive failures -> alert printed ONCE on tick 1 only
        outs = [self.run_tick(script=mut).stdout for _ in range(4)]
        self.assertEqual(len([o for o in outs if o]), 1, "expected 1 alert across 4 consecutive failures: %r" % outs)
        self.assertTrue(outs[0] and outs[1:] == ["", "", ""])

        # Recovery tick -> silent
        self.assertEqual(self.run_tick().stdout, "")

        # Next streak of 3 failures -> alert printed ONCE on first failure of new streak
        outs2 = [self.run_tick(script=mut).stdout for _ in range(3)]
        self.assertEqual(len([o for o in outs2 if o]), 1, "expected 1 alert on new failure streak: %r" % outs2)
        self.assertTrue(outs2[0] and outs2[1:] == ["", ""])

        # Corrupt log.jsonl over 3 consecutive ticks -> alert printed ONCE only
        (self.rdir / "log.jsonl").write_text("{corrupt json\n", encoding="utf-8")
        outs3 = [self.run_tick().stdout for _ in range(3)]
        self.assertEqual(len([o for o in outs3 if o]), 1, "expected 1 alert on corrupt log streak: %r" % outs3)
        self.assertTrue(outs3[0] and outs3[1:] == ["", ""])

    # --- R4 (074V2 #1): the installed-runtime import gate ignores the caller's cwd and PYTHONPATH ---
    def test_R4_import_gate_independent_of_cwd_and_env(self):
        if not OMNIGENT_PY.is_file():
            self.skipTest("omnigent venv python not installed at %s" % OMNIGENT_PY)
        self.seed_installed()
        self.start_stub_server()
        # A directory that shadows the installed package, like the omnigent checkout does
        shadow = self.root / "shadow"
        (shadow / "omnigent").mkdir(parents=True)
        (shadow / "omnigent" / "__init__.py").write_text("", encoding="utf-8")
        probe = subprocess.run([str(OMNIGENT_PY), "-c", "import omnigent.host.service_entry"],
                               cwd=str(shadow), capture_output=True, text=True, timeout=30)
        self.assertNotEqual(probe.returncode, 0, "shadow dir does not shadow the installed package; test would not bite")
        self.write_config(dict(self.cfg, omnigent_python=str(OMNIGENT_PY)))
        req_id = self.create_request()
        for cwd, extra in ((str(shadow), {}), (str(self.root), {"PYTHONPATH": str(shadow)}), (str(shadow), {"PYTHONPATH": str(shadow)})):
            self.run_tick(cwd=cwd, env_extra=extra)
            last = [r for r in self.read_log() if r.get("id") == req_id][-1]
            self.assertNotEqual(last.get("blocked_by"), "import_check_failed", "gate depends on cwd=%s env=%s" % (cwd, extra))
            self.assertTrue(last.get("quiet") or last.get("event") in ("stopping", "starting", "up"), last)

    # --- R5 (074V2 #2): 5-minute retry proceeds past a VERIFIED new server; unknown listeners still block ---
    def _seed_starting_6m_ago(self, old_pid):
        req_id = self.create_request()
        t_6m = _fmt_utc(datetime.now(timezone.utc) - timedelta(minutes=6))
        self.append_log_row({"ts": t_6m, "event": "stopping", "id": req_id, "old_pid": old_pid, "old_lstart": "Mon Jan  1 00:00:00 2020"})
        self.append_log_row({"ts": t_6m, "event": "starting", "id": req_id, "kickstart_no": 1})
        return req_id

    def test_R5_retry_with_verified_new_server_host_offline(self):
        self.seed_installed()
        self.set_launchctl_state({
            "host_pid": 42424,
            "loaded": [SCRATCH_LABEL, "com.swarm.wake", "com.swarm.desk"],
            "spawn_on_kickstart": False,
        })
        # Real scratch listener = the new server (pid file names it, same port); its host never connected
        srv = self.start_stub_server()
        self.set_server_state({
            "health_status": 200,
            "sessions": [],
            "session_by_id": {SESSION_A: {"id": SESSION_A, "host_id": HOST_ID_A}},
            "hosts": [{"host_id": HOST_ID_A, "status": "offline"}],
        })
        dead = subprocess.Popen(["/usr/bin/true"])
        dead.wait()
        req_id = self._seed_starting_6m_ago(dead.pid)
        r = self.run_tick()
        self.assertEqual(r.stdout, "")
        self.assertEqual(len(self.kickstart_calls()), 1, "retry kickstart blocked by a verified new server: %r" % self.read_log()[-1])
        self.assertIsNone(srv.poll(), "the new server must not be signalled")
        # still capped at 2 kickstarts in total
        self.run_tick()
        self.assertEqual(len(self.kickstart_calls()), 1)
        self.append_log_row({"ts": _fmt_utc(datetime.now(timezone.utc)), "event": "cancelled", "id": req_id})

        # Unknown listener: the pid file names another pid than the one listening -> fail closed
        self.lctl_calls_path.unlink()
        bystander = subprocess.Popen(["/bin/sleep", "60"])
        self.procs.append(bystander)
        self.pid_file.write_text("%d\n%d\n" % (bystander.pid, self.port), encoding="utf-8")
        self._seed_starting_6m_ago(dead.pid)
        self.run_tick()
        self.assertEqual(self.kickstart_calls(), [], "retry kickstart ran with an unverified listener on the port")
        self.assertIsNone(srv.poll())
        self.assertIsNone(bystander.poll())

    # --- R6 (074V2 #3): tick died after a successful kickstart, before logging `starting` ---
    def test_R6_crash_after_kickstart_before_starting_log(self):
        self.seed_installed()
        srv = self.start_stub_server()  # the already-restarted server holds the port
        dead = subprocess.Popen(["/usr/bin/true"])
        dead.wait()
        req_id = self.create_request()
        self.append_log_row({
            "ts": _fmt_utc(datetime.now(timezone.utc)), "event": "stopping", "id": req_id,
            "old_pid": dead.pid, "old_lstart": "Mon Jan  1 00:00:00 2020", "old_host_pid": 42424,
        })
        r = self.run_tick()
        self.assertEqual(r.stdout, "")
        events = [x["event"] for x in self.read_log() if x.get("id") == req_id]
        self.assertEqual(events[-2:], ["starting", "up"], events)
        self.assertNotIn("stop_failed", events)
        self.assertEqual(self.kickstart_calls(), [], "must adopt the restarted server, not kickstart again")
        self.assertIsNone(srv.poll(), "the restarted server must not be signalled")
        up = [x for x in self.read_log() if x.get("id") == req_id and x["event"] == "up"][-1]
        self.assertEqual(up["new_pid"], srv.pid)
        self.assertEqual(len(self.wake_pending()), 1)

    def test_R6b_stopping_with_unverified_listener_fails_closed(self):
        self.seed_installed()
        srv = self.start_stub_server()
        self.pid_file.unlink()  # listener on the port, but nothing proves it is a new Omnigent server
        dead = subprocess.Popen(["/usr/bin/true"])
        dead.wait()
        req_id = self.create_request()
        self.append_log_row({
            "ts": _fmt_utc(datetime.now(timezone.utc)), "event": "stopping", "id": req_id,
            "old_pid": dead.pid, "old_lstart": "Mon Jan  1 00:00:00 2020", "old_host_pid": 42424,
        })
        r = self.run_tick()
        self.assertIn("did not stop", r.stdout)
        events = [x["event"] for x in self.read_log() if x.get("id") == req_id]
        self.assertIn("stop_failed", events)
        self.assertNotIn("starting", events)
        self.assertEqual(self.kickstart_calls(), [])
        self.assertIsNone(srv.poll(), "an unverified listener must never be signalled")

    # --- R7 (074V2 #4): one alert per failure streak even when each failing tick logs other rows first ---
    def test_R7_error_dedup_with_intermediate_records(self):
        self.seed_installed()
        req_id = self.create_request()
        self.append_log_row({"ts": _fmt_utc(datetime.now(timezone.utc)), "event": "up", "id": req_id,
                             "old_pid": 11111, "new_pid": 22222})
        src_file = self.run_dir / "wake" / "sources" / "restart.json"
        saved_src = src_file.read_text(encoding="utf-8")
        broken = {k: v for k, v in self.cfg.items() if k != "base_url"}

        def failing_streak(n):
            src_file.unlink()           # wake emit fails and logs wake_emit_failed ...
            self.write_config(broken)   # ... then the tick raises on the missing base_url
            outs = [self.run_tick().stdout for _ in range(n)]
            self.assertIn("wake_emit_failed", [x["event"] for x in self.read_log()[-2 * n:]])
            return outs

        outs = failing_streak(3)
        self.assertTrue("unexpected error" in outs[0] and outs[1:] == ["", ""], "expected 1 alert for 3 failures: %r" % outs)
        # one successful tick ends the streak (explicit tick_ok row) ...
        src_file.write_text(saved_src, encoding="utf-8")
        self.write_config(self.cfg)
        self.assertEqual(self.run_tick().stdout, "")
        self.assertEqual(self.read_log(with_tick_ok=True)[-1]["event"], "tick_ok")
        # ... so the next streak alerts once again
        (self.run_dir / "wake" / "events" / "restart" / (req_id + ".json")).unlink()
        outs2 = failing_streak(3)
        self.assertTrue("unexpected error" in outs2[0] and outs2[1:] == ["", ""], "expected 1 alert on the new streak: %r" % outs2)


class RestartChunk3E2ETests(unittest.TestCase):
    def _boot(self):
        """Real scratch host + server, one manager session, config, and a filed request."""
        if not OMNIGENT_PY.is_file():
            self.skipTest("omnigent venv python not installed at %s" % OMNIGENT_PY)
        if not SCRATCH_HOST_SH.is_file():
            self.skipTest("scratch_host.sh not found at %s" % SCRATCH_HOST_SH)

        root = Path(tempfile.mkdtemp(prefix="restart-e2e-")).resolve()
        host_dir = root / "host"
        shared = root / "shared"
        gov = root / "gov"
        rdir = shared / "restart"
        run_dir = root / "runs" / "mgr"
        inputs = root / "inputs"
        for d in (rdir, shared / "outcomes", shared / "wake", run_dir, inputs):
            d.mkdir(parents=True, exist_ok=True)
        flag = {"passed": False}

        def teardown():
            subprocess.run(
                [str(SCRATCH_HOST_SH), "stop-all", "--dir", str(host_dir)],
                capture_output=True, text=True, timeout=30,
            )
            if flag["passed"]:
                shutil.rmtree(root, ignore_errors=True)
        self.addCleanup(teardown)

        def diag(stage):
            parts = ["stage=%s scratch_dir=%s" % (stage, root)]
            log_p = rdir / "log.jsonl"
            parts.append("log.jsonl:\n" + (log_p.read_text(encoding="utf-8") if log_p.exists() else "<missing>"))
            for rel in ("host/logs/supervisor.log", "host/logs/host-service.log"):
                fp = root / rel
                if fp.exists():
                    parts.append("%s:\n%s" % (rel, fp.read_text(encoding="utf-8")[-1500:]))
            return "\n---\n".join(parts)

        port = _pick_free_port()
        init_res = subprocess.run(
            [str(SCRATCH_HOST_SH), "init", "--dir", str(host_dir), "--port", str(port)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(init_res.returncode, 0, init_res.stderr + init_res.stdout)
        meta = json.loads(init_res.stdout)

        # Make the scratch bundle a clean git repo so real /usr/bin/git checks it
        bdir = Path(meta["bundle_dir"])
        for gcmd in (
            ["/usr/bin/git", "-C", str(bdir), "init", "-q"],
            ["/usr/bin/git", "-C", str(bdir), "config", "user.email", "test@example.invalid"],
            ["/usr/bin/git", "-C", str(bdir), "config", "user.name", "Test"],
            ["/usr/bin/git", "-C", str(bdir), "add", "."],
            ["/usr/bin/git", "-C", str(bdir), "commit", "-q", "-m", "init"],
        ):
            r = subprocess.run(gcmd, capture_output=True, text=True, timeout=15)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

        start_res = subprocess.run(
            [str(SCRATCH_HOST_SH), "start", "--dir", str(host_dir)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(start_res.returncode, 0, start_res.stderr + start_res.stdout)
        ready_res = subprocess.run(
            [str(SCRATCH_HOST_SH), "wait-ready", "--dir", str(host_dir), "--timeout", "45"],
            capture_output=True, text=True, timeout=50,
        )
        self.assertEqual(ready_res.returncode, 0, ready_res.stderr + ready_res.stdout)
        ready = json.loads(ready_res.stdout)
        old_server_pid = int(ready["server_pid"])

        # Create one scratch swarm session WITH agent_id + host_id (0 model turns)
        base_url = meta["base_url"]
        opener = urlrequest.build_opener(urlrequest.ProxyHandler({}))
        with opener.open(base_url + "/v1/agents", timeout=15) as aresp:
            agents_body = json.loads(aresp.read().decode("utf-8"))
        agents = agents_body.get("data", agents_body) if isinstance(agents_body, dict) else agents_body
        swarm_agent = next((a for a in agents if isinstance(a, dict) and a.get("name") == "swarm"), None)
        self.assertIsNotNone(swarm_agent, "scratch swarm agent not found in /v1/agents")
        create_body = json.dumps({
            "agent_id": swarm_agent["id"],
            "host_id": meta["host_id"],
            "workspace": meta["workspace_dir"],
            "title": "074-5 scratch E2E manager",
            "initial_items": [],
        }).encode("utf-8")
        req_http = urlrequest.Request(
            base_url + "/v1/sessions", data=create_body, method="POST",
            headers={"Content-Type": "application/json"},
        )
        with opener.open(req_http, timeout=15) as resp:
            self.assertIn(resp.status, (200, 201))
            sess_data = json.loads(resp.read().decode("utf-8"))
        mgr_session = sess_data["id"]

        # Wait until post-create runner initialization settles to idle before Tick 1
        settle_deadline = time.monotonic() + 15.0
        settled = False
        while time.monotonic() < settle_deadline:
            try:
                with opener.open("%s/v1/sessions/%s?include_items=false" % (base_url, mgr_session), timeout=5) as sr:
                    s_info = json.loads(sr.read().decode("utf-8"))
                with opener.open(base_url + "/v1/sessions?kind=any&limit=1000", timeout=5) as lr:
                    l_info = json.loads(lr.read().decode("utf-8"))
                if (s_info.get("host_id") == meta["host_id"] and s_info.get("status") == "idle"
                        and all(r.get("status") not in ("running", "waiting", "launching") for r in l_info.get("data", []))):
                    settled = True
                    break
            except Exception:
                pass
            time.sleep(0.2)
        self.assertTrue(settled, "scratch session did not settle to idle:\n" + diag("settle"))

        # Launchctl adapter: delegates scratch host to scratch_host.sh, reports scratch wake/desk loaded
        lctl_adapter = root / "e2e_launchctl.sh"
        lctl_adapter.write_text('''#!/usr/bin/env bash
set -euo pipefail
CMD="${1:-}"
TARGET="${@: -1}"
if [[ "$CMD" == "print" && ( "$TARGET" == *"/test.scratch.wake" || "$TARGET" == *"/test.scratch.desk" ) ]]; then
  echo -e "\\tstate = running"
  exit 0
fi
exec %s launchctl --dir %s "$@"
''' % (shlex.quote(str(SCRATCH_HOST_SH)), shlex.quote(str(host_dir))), encoding="utf-8")
        lctl_adapter.chmod(0o755)

        cfg = {
            "manager_run": str(run_dir),
            "expiry_hours": 6,
            "min_gap_hours": 2,
            "label": SCRATCH_LABEL,
            "wake_label": "test.scratch.wake",
            "desk_label": "test.scratch.desk",
            "pid_file": meta["pid_file"],
            "port": int(meta["port"]),
            "base_url": base_url,
            "bundle_dir": str(bdir),
            "omnigent_python": str(OMNIGENT_PY),
            "launchctl_bin": str(lctl_adapter),
        }
        _assert_scratch_config(cfg, root)
        (rdir / "config.json").write_text(json.dumps(cfg, indent=1) + "\n", encoding="utf-8")
        (rdir / "permission.txt").write_text("Standing permission for scratch E2E.\n", encoding="utf-8")
        (shared / "wake" / "heartbeat.json").write_text(
            json.dumps({"last_pass": _fmt_utc(datetime.now(timezone.utc)), "runs": 1}) + "\n",
            encoding="utf-8",
        )

        env = dict(os.environ, SWARM_SHARED_ROOT=str(shared), SWARM_GOV_ROOT=str(gov),
                   SWARM_SCRATCH="1", OMNIGENT_SESSION_ID=mgr_session)
        env_no_sess = dict(env)
        env_no_sess.pop("OMNIGENT_SESSION_ID", None)

        for sw_args in (
            ["run", "bind", "--run", str(run_dir), "--session", mgr_session],
            ["wake", "source", "add", "--run", str(run_dir), "--name", "restart",
             "--quote", "scratch e2e restart source", "--session", mgr_session],
        ):
            r = subprocess.run([sys.executable, "-I", str(SWARMCTL), *sw_args],
                               env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

        why_f = inputs / "why.txt"
        live_f = inputs / "live.txt"
        after_f = inputs / "after.txt"
        why_f.write_text("scratch E2E restart\n", encoding="utf-8")
        live_f.write_text("scratch bundle live\n", encoding="utf-8")
        after_f.write_text("re-arm E2E timer\ncheck E2E desk\n", encoding="utf-8")

        # 1. File request
        r_req = subprocess.run(
            [sys.executable, "-I", str(RESTARTCTL), "request", "--run", str(run_dir),
             "--why-file", str(why_f), "--live-file", str(live_f), "--after-file", str(after_f)],
            env=env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(r_req.returncode, 0, r_req.stderr + r_req.stdout)
        req_id = r_req.stdout.strip().split()[1]

        return types.SimpleNamespace(
            root=root, host_dir=host_dir, rdir=rdir, run_dir=run_dir, meta=meta, base_url=base_url,
            env=env, env_no_sess=env_no_sess, old_server_pid=old_server_pid, req_id=req_id, diag=diag, flag=flag,
        )

    def _tick(self, c, timeout=60):
        return subprocess.run([sys.executable, "-I", str(RESTARTCTL), "tick", "--base", c.base_url],
                              env=c.env_no_sess, capture_output=True, text=True, timeout=timeout)

    def _rows(self, c):
        rows = [json.loads(ln) for ln in (c.rdir / "log.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        return [r for r in rows if r.get("event") != "tick_ok"]

    def _stop_all(self, c):
        stop_res = subprocess.run(
            [str(SCRATCH_HOST_SH), "stop-all", "--dir", str(c.host_dir)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(stop_res.returncode, 0, stop_res.stderr + stop_res.stdout)
        stop_json = json.loads(stop_res.stdout)
        self.assertTrue(stop_json["stopped"], stop_res.stdout)
        self.assertEqual(stop_json["remaining_procs"], [])
        self.assertEqual(stop_json["remaining_port_listeners"], [])
        c.flag["passed"] = True

    def test_E2E_scratch_host_full_lifecycle(self):
        c = self._boot()
        rdir, base_url, env, env_no_sess, diag = c.rdir, c.base_url, c.env, c.env_no_sess, c.diag
        host_dir, meta, run_dir, req_id, old_server_pid = c.host_dir, c.meta, c.run_dir, c.req_id, c.old_server_pid

        # 2. Tick 1 (installed + quiet_count 1)
        t1 = subprocess.run([sys.executable, "-I", str(RESTARTCTL), "tick", "--base", base_url],
                            env=env_no_sess, capture_output=True, text=True, timeout=30)
        self.assertEqual(t1.returncode, 0, diag("t1_rc"))
        self.assertEqual(t1.stderr, "", diag("t1_stderr"))
        self.assertEqual(t1.stdout, "restart tick installed\n", diag("t1_stdout"))
        t1_rows = self._rows(c)
        self.assertEqual(t1_rows[-1].get("quiet_count"), 1, "Tick 1 was blocked:\n" + diag("t1_gate"))

        # 3. Tick 2 (quiet twice -> real stop -> real kickstart -k -> real verify -> up + wake event)
        t2 = subprocess.run([sys.executable, "-I", str(RESTARTCTL), "tick", "--base", base_url],
                            env=env_no_sess, capture_output=True, text=True, timeout=60)
        self.assertEqual(t2.returncode, 0, diag("t2_rc"))
        self.assertEqual(t2.stderr, "", diag("t2_stderr"))
        self.assertEqual(t2.stdout, "", diag("t2_stdout"))
        t2_rows = self._rows(c)
        self.assertEqual(t2_rows[-1].get("event"), "up", "Tick 2 did not reach up:\n" + diag("t2_up"))

        # Verify new server pid on SAME port + host online
        st_after = json.loads(subprocess.check_output(
            [str(SCRATCH_HOST_SH), "status", "--dir", str(host_dir)], text=True, timeout=20,
        ))
        new_server_pid = int(st_after["pid_file"]["pid"])
        self.assertNotEqual(new_server_pid, old_server_pid, "PID unchanged:\n" + diag("pid_unchanged"))
        self.assertEqual(int(st_after["pid_file"]["port"]), int(meta["port"]), diag("port"))
        self.assertEqual(st_after["health"]["status"], 200, diag("health"))
        self.assertTrue(any(
            h.get("host_id") == meta["host_id"] and h.get("status") == "online"
            for h in st_after["hosts"]["hosts"]
        ), diag("host_online"))

        # 4. Wake event exists and is < 900 bytes
        pend_res = subprocess.run(
            [sys.executable, "-I", str(SWARMCTL), "wake", "pending", "--run", str(run_dir), "--json"],
            env=env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(pend_res.returncode, 0, pend_res.stderr + pend_res.stdout)
        pend = json.loads(pend_res.stdout)["pending"]
        self.assertEqual(len(pend), 1, diag("wake_pending"))
        self.assertEqual(pend[0]["key"], req_id)
        ev_data = pend[0]["event"]["data"]
        self.assertEqual(ev_data["outcome"], "up")
        self.assertEqual(ev_data["old_pid"], old_server_pid)
        self.assertEqual(ev_data["new_pid"], new_server_pid)
        self.assertLess(len(json.dumps(ev_data).encode("utf-8")), 900)

        # 5. status shows '| '-quoted after lines
        st_res = subprocess.run([sys.executable, "-I", str(RESTARTCTL), "status"],
                                env=env_no_sess, capture_output=True, text=True, timeout=20)
        self.assertEqual(st_res.returncode, 0, st_res.stderr)
        self.assertIn("state: up", st_res.stdout)
        self.assertIn("| re-arm E2E timer", st_res.stdout.splitlines())
        self.assertIn("| check E2E desk", st_res.stdout.splitlines())

        # 6. done closes request and acks wake event
        done_res = subprocess.run([sys.executable, "-I", str(RESTARTCTL), "done", "--id", req_id],
                                  env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(done_res.returncode, 0, done_res.stderr + done_res.stdout)
        pend2 = json.loads(subprocess.check_output(
            [sys.executable, "-I", str(SWARMCTL), "wake", "pending", "--run", str(run_dir), "--json"],
            env=env, text=True, timeout=20,
        ))["pending"]
        self.assertEqual(pend2, [])

        # 7. Next tick prints one-time success notice; following tick is silent
        t3 = subprocess.run([sys.executable, "-I", str(RESTARTCTL), "tick", "--base", base_url],
                            env=env_no_sess, capture_output=True, text=True, timeout=20)
        self.assertEqual(t3.returncode, 0)
        self.assertEqual(t3.stderr, "")
        self.assertIn("Omnigent restarted", t3.stdout)
        self.assertIn(req_id, t3.stdout)
        t4 = subprocess.run([sys.executable, "-I", str(RESTARTCTL), "tick", "--base", base_url],
                            env=env_no_sess, capture_output=True, text=True, timeout=20)
        self.assertEqual(t4.returncode, 0)
        self.assertEqual(t4.stderr, "")
        self.assertEqual(t4.stdout, "")

        # Explicit teardown check inside test
        self._stop_all(c)

    # --- 074V2 #3 on the real scratch host: restart done by hand while the log still says `stopping` ---
    def test_E2E_crash_after_kickstart_adopts_restarted_host(self):
        c = self._boot()
        old_lstart = subprocess.check_output(["/bin/ps", "-o", "lstart=", "-p", str(c.old_server_pid)], text=True).strip()
        now_ts = _fmt_utc(datetime.now(timezone.utc))
        with (c.rdir / "log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": now_ts, "event": "installed"}) + "\n")
            fh.write(json.dumps({"ts": now_ts, "event": "stopping", "id": c.req_id, "old_pid": c.old_server_pid,
                                 "old_lstart": old_lstart, "old_host_pid": None}) + "\n")
        # What the crashed tick did before it died: stop the old server, kickstart -k the host
        os.kill(c.old_server_pid, signal.SIGTERM)
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if subprocess.run(["/bin/ps", "-p", str(c.old_server_pid)], capture_output=True).returncode != 0:
                break
            time.sleep(0.1)
        ks = subprocess.run([str(SCRATCH_HOST_SH), "kickstart", "--dir", str(c.host_dir), "-k"],
                            capture_output=True, text=True, timeout=30)
        self.assertEqual(ks.returncode, 0, ks.stderr + ks.stdout)
        ready = subprocess.run([str(SCRATCH_HOST_SH), "wait-ready", "--dir", str(c.host_dir), "--timeout", "45"],
                               capture_output=True, text=True, timeout=50)
        self.assertEqual(ready.returncode, 0, ready.stderr + ready.stdout + c.diag("ready"))
        new_server_pid = int(json.loads(ready.stdout)["server_pid"])
        self.assertNotEqual(new_server_pid, c.old_server_pid)
        new_lstart = subprocess.check_output(["/bin/ps", "-o", "lstart=", "-p", str(new_server_pid)], text=True).strip()

        # The next tick must adopt the restarted host: no stop_failed, no second restart, straight to up
        t = self._tick(c)
        self.assertEqual((t.returncode, t.stderr, t.stdout), (0, "", ""), c.diag("tick"))
        events = [r["event"] for r in self._rows(c) if r.get("id") == c.req_id]
        self.assertEqual(events[-2:], ["starting", "up"], c.diag("events"))
        self.assertNotIn("stop_failed", events, c.diag("stop_failed"))
        up = [r for r in self._rows(c) if r.get("id") == c.req_id and r["event"] == "up"][-1]
        self.assertEqual(up["new_pid"], new_server_pid)
        after_lstart = subprocess.check_output(["/bin/ps", "-o", "lstart=", "-p", str(new_server_pid)], text=True).strip()
        self.assertEqual(after_lstart, new_lstart, "the restarted server was replaced or signalled")
        self._stop_all(c)

if __name__ == "__main__":
    unittest.main(verbosity=2)
