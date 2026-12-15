#!/usr/bin/env python3
"""Scratch tests for restartctl Chunk 2: request, cancel, status, done, lock, fences."""

from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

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

SESSION_A = "a" * 32
SESSION_B = "b" * 32
LIVE_LABEL = "ai.omnigent.host"
LIVE_PORT = 6767


def _assert_scratch_config(cfg, scratch_root):
    if cfg.get("label") == LIVE_LABEL or cfg.get("port") == LIVE_PORT:
        raise AssertionError("Refusing test config with live label or port 6767")
    mgr = cfg.get("manager_run")
    if mgr:
        resolved = Path(mgr).resolve()
        try:
            resolved.relative_to(scratch_root.resolve())
        except ValueError:
            raise AssertionError("Refusing manager_run outside scratch root: %s" % resolved)


class RestartChunk2Tests(unittest.TestCase):
    def setUp(self):
        if not RESTARTCTL.is_file():
            self.skipTest("restartctl not found at %s" % RESTARTCTL)
        if not SWARMCTL.is_file():
            self.skipTest("swarmctl not found at %s" % SWARMCTL)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.shared = self.root / "shared"
        self.gov = self.root / "gov"
        self.rdir = self.shared / "restart"
        self.run_dir = self.root / "runs" / "mgr"
        self.other_run = self.root / "runs" / "other"
        self.inputs = self.root / "inputs"
        for path in (self.rdir, self.run_dir, self.other_run, self.inputs):
            path.mkdir(parents=True, exist_ok=True)

        self.write_config(
            {
                "manager_run": str(self.run_dir),
                "expiry_hours": 6,
                "label": "test.scratch.host",
                "port": 16767,
            }
        )
        self.bind_run(self.run_dir, SESSION_A)
        self.bind_run(self.other_run, SESSION_A)

        self.why_file = self.write_input("why.txt", "batched restart for test\nsecond line of why\n")
        self.live_file = self.write_input("live.txt", "change one\nchange two\n")
        self.after_file = self.write_input("after.txt", "re-arm watch timer\nverify live changes\n")

    def write_config(self, cfg):
        _assert_scratch_config(cfg, self.root)
        (self.rdir / "config.json").write_text(json.dumps(cfg, indent=1) + "\n", encoding="utf-8")

    def write_input(self, name, content):
        path = self.inputs / name
        path.write_text(content, encoding="utf-8")
        return path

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

    def run_restartctl(self, args, session=SESSION_A, py_flags=("-B",), script=None, cwd=None):
        cmd = [sys.executable, *py_flags, str(script or RESTARTCTL), *args]
        return subprocess.run(
            cmd,
            env=self.make_env(session=session),
            capture_output=True,
            text=True,
            cwd=str(cwd) if cwd else None,
            timeout=20,
        )

    def run_swarmctl(self, args, session=SESSION_A, py_flags=("-I",)):
        cmd = [sys.executable, *py_flags, str(SWARMCTL), *args]
        return subprocess.run(
            cmd,
            env=self.make_env(session=session),
            capture_output=True,
            text=True,
            timeout=20,
        )

    def bind_run(self, run_dir, session):
        res = self.run_swarmctl(["run", "bind", "--run", str(run_dir), "--session", session])
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)

    def add_restart_wake_source(self):
        res = self.run_swarmctl(
            [
                "wake",
                "source",
                "add",
                "--run",
                str(self.run_dir),
                "--name",
                "restart",
                "--quote",
                "test approval for scratch restart wake source",
                "--session",
                SESSION_A,
            ]
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)

    def emit_restart_wake(self, req_id, outcome):
        data_file = self.inputs / ("wake-%s.json" % req_id)
        data_file.write_text(
            json.dumps({"id": req_id, "outcome": outcome, "checks": {"ok": True}}),
            encoding="utf-8",
        )
        res = self.run_swarmctl(
            [
                "wake",
                "emit",
                "--run",
                str(self.run_dir),
                "--source",
                "restart",
                "--key",
                req_id,
                "--data",
                str(data_file),
            ]
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)

    def wake_pending_list(self):
        res = self.run_swarmctl(
            ["wake", "pending", "--run", str(self.run_dir), "--json"],
            session=SESSION_A,
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        return json.loads(res.stdout)["pending"]

    def read_log(self):
        log_path = self.rdir / "log.jsonl"
        if not log_path.exists():
            return []
        return [
            json.loads(line)
            for line in log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def append_log_row(self, row):
        log_path = self.rdir / "log.jsonl"
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, sort_keys=True) + "\n")

    def file_request(self, run_dir=None, session=SESSION_A, why=None, live=None, after=None,
                     py_flags=("-B",), script=None, cwd=None):
        args = ["request", "--run", str(run_dir or self.run_dir)]
        if why is not False:
            args += ["--why-file", str(why or self.why_file)]
        if live is not False:
            args += ["--live-file", str(live or self.live_file)]
        if after is not False:
            args += ["--after-file", str(after or self.after_file)]
        return self.run_restartctl(args, session=session, py_flags=py_flags, script=script, cwd=cwd)

    def create_request(self, py_flags=("-B",)):
        res = self.file_request(py_flags=py_flags)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        req_id = res.stdout.strip().split()[1]
        return req_id

    # --- T1: valid request + status output ---
    def test_T1_request_and_status(self):
        req_id = self.create_request()
        req_file = self.rdir / "requests" / (req_id + ".json")
        self.assertTrue(req_file.is_file())

        raw_bytes = req_file.read_bytes()
        expected_sha = hashlib.sha256(raw_bytes).hexdigest()
        payload = json.loads(raw_bytes.decode("utf-8"))
        self.assertEqual(payload["schema"], 1)
        self.assertEqual(payload["id"], req_id)
        self.assertEqual(payload["run"], str(self.run_dir))
        self.assertEqual(payload["session"], SESSION_A)
        self.assertEqual(payload["why"], "batched restart for test\nsecond line of why")
        self.assertEqual(payload["live"], ["change one", "change two"])
        self.assertEqual(payload["after"], ["re-arm watch timer", "verify live changes"])

        rows = self.read_log()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["event"], "requested")
        self.assertEqual(rows[0]["id"], req_id)
        self.assertEqual(rows[0]["sha256"], expected_sha)

        # Status before any tick
        st0 = self.run_restartctl(["status"], session=None)
        self.assertEqual(st0.returncode, 0, st0.stderr)
        self.assertIn("id: " + req_id, st0.stdout)
        self.assertIn("state: waiting", st0.stdout)
        self.assertIn("open: yes", st0.stdout)
        self.assertIn("last_tick: never", st0.stdout)

        # Append a tick event 45s ago and verify status reports age and '| ' quoting
        tick_ts = (datetime.now(timezone.utc) - timedelta(seconds=45)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        self.append_log_row({"ts": tick_ts, "event": "tick"})
        st1 = self.run_restartctl(["status"], session=None)
        self.assertEqual(st1.returncode, 0, st1.stderr)
        self.assertIn("last_tick: " + tick_ts + " (", st1.stdout)
        self.assertIn("s ago)", st1.stdout)

        lines = st1.stdout.splitlines()
        self.assertIn("| batched restart for test", lines)
        self.assertIn("| second line of why", lines)
        self.assertIn("| change one", lines)
        self.assertIn("| change two", lines)
        self.assertIn("| re-arm watch timer", lines)
        self.assertIn("| verify live changes", lines)

        # Every line after why:/live:/after: headings must start with '| '
        section = None
        for line in lines:
            if line in ("why:", "live:", "after:"):
                section = line
                continue
            if section is not None:
                self.assertTrue(
                    line.startswith("| "),
                    "unquoted line %r inside section %s" % (line, section),
                )

    # --- T2: cancel on waiting; done on up/refused/expired acks wake ---
    def test_T2_cancel_and_done_all_outcomes(self):
        self.add_restart_wake_source()

        # Cancel on waiting
        req_cancel = self.create_request()
        res_can = self.run_restartctl(["cancel", "--id", req_cancel])
        self.assertEqual(res_can.returncode, 0, res_can.stderr + res_can.stdout)
        self.assertEqual(self.read_log()[-1]["event"], "cancelled")
        self.assertEqual(self.read_log()[-1]["id"], req_cancel)

        # Done on up -> logs done and acks wake
        req_up = self.create_request()
        self.append_log_row({"ts": "2026-11-27T12:00:00Z", "event": "up", "id": req_up})
        self.emit_restart_wake(req_up, "up")
        self.assertEqual(len(self.wake_pending_list()), 1)

        res_done = self.run_restartctl(["done", "--id", req_up])
        self.assertEqual(res_done.returncode, 0, res_done.stderr + res_done.stdout)
        self.assertEqual(self.read_log()[-1]["event"], "done")
        self.assertEqual(self.read_log()[-1]["id"], req_up)
        self.assertEqual(self.wake_pending_list(), [])

        # Done on refused -> logs closed and acks wake; refused is non-open consistently
        req_ref = self.create_request()
        self.append_log_row(
            {"ts": "2026-11-27T12:05:00Z", "event": "refused", "id": req_ref, "reason": "no perm"}
        )
        self.emit_restart_wake(req_ref, "refused")
        self.assertEqual(len(self.wake_pending_list()), 1)

        st_ref = self.run_restartctl(["status"], session=None)
        self.assertEqual(st_ref.returncode, 0, st_ref.stderr)
        self.assertIn("state: refused", st_ref.stdout)
        self.assertIn("open: no", st_ref.stdout)

        # 074C note 3: refused is non-open, so a new request is allowed even before done
        req_exp = self.create_request()
        # And closing the refused request still works cleanly
        res_ref_done = self.run_restartctl(["done", "--id", req_ref])
        self.assertEqual(res_ref_done.returncode, 0, res_ref_done.stderr + res_ref_done.stdout)
        self.assertEqual(self.read_log()[-1]["event"], "closed")
        self.assertEqual(self.read_log()[-1]["from"], "refused")
        self.assertEqual(self.read_log()[-1]["id"], req_ref)
        self.assertEqual(self.wake_pending_list(), [])

        # Done on expired -> logs closed and acks wake; expired is non-open consistently
        self.append_log_row({"ts": "2026-11-27T18:05:00Z", "event": "expired", "id": req_exp})
        self.emit_restart_wake(req_exp, "expired")
        self.assertEqual(len(self.wake_pending_list()), 1)

        st_exp = self.run_restartctl(["status"], session=None)
        self.assertEqual(st_exp.returncode, 0, st_exp.stderr)
        self.assertIn("state: expired", st_exp.stdout)
        self.assertIn("open: no", st_exp.stdout)

        res_exp_done = self.run_restartctl(["done", "--id", req_exp])
        self.assertEqual(res_exp_done.returncode, 0, res_exp_done.stderr + res_exp_done.stdout)
        self.assertEqual(self.read_log()[-1]["event"], "closed")
        self.assertEqual(self.read_log()[-1]["from"], "expired")
        self.assertEqual(self.read_log()[-1]["id"], req_exp)
        self.assertEqual(self.wake_pending_list(), [])

    # --- T3: flock restart/.lock serializes cancel against stopping ---
    def test_T3_lock_prevents_cancel_after_stopping(self):
        req_id = self.create_request()
        lock_path = self.rdir / ".lock"
        fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            proc = subprocess.Popen(
                [sys.executable, "-B", str(RESTARTCTL), "cancel", "--id", req_id],
                env=self.make_env(session=SESSION_A),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            time.sleep(0.3)
            self.assertIsNone(proc.poll(), "cancel did not wait for restart/.lock")

            # While holding the lock, simulate tick moving the request to stopping
            self.append_log_row(
                {"ts": "2026-11-27T12:10:00Z", "event": "stopping", "id": req_id}
            )
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

        stdout, stderr = proc.communicate(timeout=10)
        self.assertNotEqual(proc.returncode, 0, "cancel unexpectedly succeeded: " + stdout)
        self.assertIn("stopping", stderr)
        events = [row["event"] for row in self.read_log() if row.get("id") == req_id]
        self.assertNotIn("cancelled", events)

    # --- must-DENY D1: OMNIGENT_SESSION_ID unset ---
    def test_D1_session_unset_denied(self):
        res_req = self.file_request(session=None)
        self.assertNotEqual(res_req.returncode, 0)
        self.assertIn("OMNIGENT_SESSION_ID", res_req.stderr)
        self.assertEqual(self.read_log(), [])

        req_id = self.create_request()
        res_can = self.run_restartctl(["cancel", "--id", req_id], session=None)
        self.assertNotEqual(res_can.returncode, 0)
        self.assertIn("OMNIGENT_SESSION_ID", res_can.stderr)

        self.append_log_row({"ts": "2026-11-27T12:00:00Z", "event": "up", "id": req_id})
        res_done = self.run_restartctl(["done", "--id", req_id], session=None)
        self.assertNotEqual(res_done.returncode, 0)
        self.assertIn("OMNIGENT_SESSION_ID", res_done.stderr)

    # --- must-DENY D2: session not bound coordinator ---
    def test_D2_unbound_session_denied(self):
        res = self.file_request(session=SESSION_B)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("not the bound coordinator", res.stderr)
        self.assertEqual(self.read_log(), [])

    # --- must-DENY D3: run is not manager_run ---
    def test_D3_non_manager_run_denied(self):
        res = self.file_request(run_dir=self.other_run, session=SESSION_A)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("not manager_run", res.stderr)
        self.assertEqual(self.read_log(), [])

    # --- must-DENY D4: second request while one is open ---
    def test_D4_second_open_request_denied(self):
        req_id = self.create_request()
        for state in ("waiting", "stopping", "starting", "up"):
            if state != "waiting":
                self.append_log_row({"ts": "2026-11-27T12:00:00Z", "event": state, "id": req_id})
            res = self.file_request()
            self.assertNotEqual(res.returncode, 0, "expected denial while state=%s" % state)
            self.assertIn("open request", res.stderr)
            self.assertIn(req_id, res.stderr)

    # --- must-DENY D5: no --after-file ---
    def test_D5_missing_after_file_denied(self):
        res_omitted = self.file_request(after=False)
        self.assertNotEqual(res_omitted.returncode, 0)
        self.assertIn("--after-file", res_omitted.stderr)
        self.assertEqual(self.read_log(), [])

        res_missing = self.file_request(after=self.inputs / "does-not-exist.txt")
        self.assertNotEqual(res_missing.returncode, 0)
        self.assertIn("--after-file", res_missing.stderr)

        empty = self.write_input("empty-after.txt", "   \n\n")
        res_empty = self.file_request(after=empty)
        self.assertNotEqual(res_empty.returncode, 0)
        self.assertIn("--after-file", res_empty.stderr)

    # --- must-DENY D6: done on waiting, stopping, or starting ---
    def test_D6_done_on_non_closable_states_denied(self):
        req_id = self.create_request()
        for state in ("waiting", "stopping", "starting"):
            if state != "waiting":
                self.append_log_row({"ts": "2026-11-27T12:00:00Z", "event": state, "id": req_id})
            res = self.run_restartctl(["done", "--id", req_id])
            self.assertNotEqual(res.returncode, 0, "expected done denial in state=%s" % state)
            self.assertIn("must be up, refused, or expired", res.stderr)
        events = [row["event"] for row in self.read_log()]
        self.assertNotIn("done", events)
        self.assertNotIn("closed", events)

    # --- must-DENY D7: done or cancel from another session ---
    def test_D7_done_and_cancel_from_other_session_denied(self):
        req_id = self.create_request()
        res_can = self.run_restartctl(["cancel", "--id", req_id], session=SESSION_B)
        self.assertNotEqual(res_can.returncode, 0)
        self.assertIn("not the bound coordinator", res_can.stderr)

        self.append_log_row({"ts": "2026-11-27T12:00:00Z", "event": "up", "id": req_id})
        res_done = self.run_restartctl(["done", "--id", req_id], session=SESSION_B)
        self.assertNotEqual(res_done.returncode, 0)
        self.assertIn("not the bound coordinator", res_done.stderr)

        # Even if coordinator.json were rebound to SESSION_B, SESSION_B did not own req_id
        self.run_swarmctl(
            ["run", "bind", "--run", str(self.run_dir), "--session", SESSION_B, "--rebind"]
        )
        res_done_rebound = self.run_restartctl(["done", "--id", req_id], session=SESSION_B)
        self.assertNotEqual(res_done_rebound.returncode, 0)
        self.assertIn("does not own request", res_done_rebound.stderr)

    # --- must-DENY D8: why > 400 chars or request file > 4 KB ---
    def test_D8_size_limits_denied(self):
        long_why = self.write_input("long_why.txt", "x" * 401)
        res_why = self.file_request(why=long_why)
        self.assertNotEqual(res_why.returncode, 0)
        self.assertIn("400 characters", res_why.stderr)
        self.assertEqual(self.read_log(), [])

        # Exactly 400 chars for why, but huge live list pushes JSON over 4096 bytes
        ok_why = self.write_input("ok_why.txt", "y" * 400)
        big_live = self.write_input(
            "big_live.txt", "\n".join("item-%03d: %s" % (i, "z" * 80) for i in range(60))
        )
        res_big = self.file_request(why=ok_why, live=big_live)
        self.assertNotEqual(res_big.returncode, 0)
        self.assertIn("4096 bytes", res_big.stderr)
        self.assertEqual(self.read_log(), [])

    # --- must-DENY D9: cancel on stopping, starting, or up ---
    def test_D9_cancel_on_non_waiting_states_denied(self):
        req_id = self.create_request()
        for state in ("stopping", "starting", "up"):
            self.append_log_row({"ts": "2026-11-27T12:00:00Z", "event": state, "id": req_id})
            res = self.run_restartctl(["cancel", "--id", req_id])
            self.assertNotEqual(res.returncode, 0, "expected cancel denial in state=%s" % state)
            self.assertIn("only waiting requests can be cancelled", res.stderr)
        events = [row["event"] for row in self.read_log()]
        self.assertNotIn("cancelled", events)

    # --- C1 control: removing session check makes D2 pass ---
    def test_C1_control_remove_session_check_passes_D2(self):
        # First verify D2 fails on the real script
        res_real = self.file_request(session=SESSION_B)
        self.assertNotEqual(res_real.returncode, 0)
        self.assertIn("not the bound coordinator", res_real.stderr)

        # Mutate a temp copy by removing the bound-session comparison
        mutated = self.root / "restartctl_no_session_check"
        src = RESTARTCTL.read_text(encoding="utf-8")
        target = '    if env_sess != bound:\n        die("session %s is not the bound coordinator for %s" % (env_sess, run_path))'
        self.assertIn(target, src, "session check line not found for C1 mutation")
        patched = src.replace(target, "    pass", 1)
        self.assertNotEqual(src, patched, "C1 mutation did not change script")
        mutated.write_text(patched, encoding="utf-8")
        mutated.chmod(0o755)

        res_mut = self.file_request(session=SESSION_B, script=mutated)
        self.assertEqual(res_mut.returncode, 0, res_mut.stderr + res_mut.stdout)
        self.assertIn("REQUESTED ", res_mut.stdout)

    # --- T4: -I isolated mode subprocess test ---
    def test_T4_isolated_mode_subprocess(self):
        self.add_restart_wake_source()
        poison_cwd = self.root / "poison_cwd"
        poison_cwd.mkdir()
        # Shadow stdlib-like or sibling names in cwd to verify -I ignores cwd
        (poison_cwd / "json.py").write_text("raise RuntimeError('shadowed json')\n", encoding="utf-8")

        res_req = self.file_request(py_flags=("-I",), cwd=poison_cwd)
        self.assertEqual(res_req.returncode, 0, res_req.stderr + res_req.stdout)
        req_id = res_req.stdout.strip().split()[1]

        res_st = self.run_restartctl(["status"], session=None, py_flags=("-I",), cwd=poison_cwd)
        self.assertEqual(res_st.returncode, 0, res_st.stderr)
        self.assertIn("id: " + req_id, res_st.stdout)

        self.append_log_row({"ts": "2026-11-27T12:00:00Z", "event": "up", "id": req_id})
        self.emit_restart_wake(req_id, "up")
        res_done = self.run_restartctl(
            ["done", "--id", req_id], session=SESSION_A, py_flags=("-I",), cwd=poison_cwd
        )
        self.assertEqual(res_done.returncode, 0, res_done.stderr + res_done.stdout)
        self.assertEqual(self.wake_pending_list(), [])

    def test_help_lists_five_commands(self):
        res = self.run_restartctl(["--help"], session=None, py_flags=("-I",))
        self.assertEqual(res.returncode, 0, res.stderr)
        for cmd in ("request", "cancel", "status", "done", "tick"):
            self.assertIn(cmd, res.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
