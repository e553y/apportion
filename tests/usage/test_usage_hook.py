#!/usr/bin/env python3
"""Scratch end-to-end tests for the watch-only attempt hooks and usage CLI."""

import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

for variable in ("SWARM_SHARED_ROOT", "SWARM_GOV_ROOT"):
    configured = os.environ.get(variable)
    if configured and Path(configured).expanduser().resolve().is_relative_to(
        (Path.home() / "agent-skills").resolve()
    ):
        raise SystemExit(f"Refusing to test with {variable} under ~/agent-skills")

HERE = Path(__file__).resolve().parent
BIN = Path(os.environ.get("SWARMCTL_TEST_BIN") or HERE.parents[1] / "skills/_shared/bin/swarmctl")
UTC = timezone.utc
SECRET = "SENTINEL-55"


class UsageHookTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.shared = self.root / "shared"
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.ledger = self.shared / "outcomes/usage.jsonl"
        self.fixture = self.root / "fixtures"
        self.fixture.mkdir()
        auth = self.root / "auth"
        auth.mkdir()
        (auth / "auth.json").write_text(json.dumps({"tokens": {"access_token": SECRET}}))
        self.env = dict(
            os.environ,
            SWARM_SHARED_ROOT=str(self.shared),
            SWARM_GOV_ROOT=str(self.root / "gov"),
            SWARM_USAGE_FIXTURE=str(self.fixture),
            CODEX_HOME=str(auth),
        )
        self.env.pop("SWARM_SCRATCH", None)
        self.config = self.shared / "fleet/config.json"
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({"usage": {"front": [str(self.run_dir)]}}))
        self.now = datetime.now(UTC)
        self.write_codex_fixture()

    def write_codex_fixture(self, weekly=95):
        def window(duration, used, reset):
            return {
                "limit_window_seconds": duration,
                "used_percent": used,
                "reset_at": int(reset.timestamp()),
            }

        (self.fixture / "codex.json").write_text(
            json.dumps(
                {
                    "rate_limit": {
                        "primary_window": window(18000, 5, self.now + timedelta(hours=4)),
                        "secondary_window": window(604800, weekly, self.now + timedelta(days=6)),
                    }
                }
            )
        )

    def start_args(self, harness="codex-native-ui", model="gpt-6.2-sol"):
        return (
            "attempt",
            "start",
            "--run",
            str(self.run_dir),
            "--item",
            "062b",
            "--role",
            "implementation",
            "--harness",
            harness,
            "--model",
            model,
            "--size",
            "M",
        )

    def close_args(self, attempt):
        return (
            "attempt",
            "close",
            "--run",
            str(self.run_dir),
            "--attempt",
            attempt,
            "--outcome",
            "accepted",
            "--basis",
            "tests_run",
        )

    def command(self, *args, binary=BIN, isolated=False):
        return [sys.executable, "-B", *(["-I"] if isolated else []), str(binary), *args]

    def cli(self, *args, binary=BIN, isolated=False):
        result = subprocess.run(
            self.command(*args, binary=binary, isolated=isolated),
            capture_output=True,
            text=True,
            env=self.env,
            timeout=12,
        )
        self.assert_no_secret(result.stdout, result.stderr)
        return result

    def assert_no_secret(self, *texts):
        for text in texts:
            self.assertNotIn(SECRET, text)
        if self.ledger.exists():
            self.assertNotIn(SECRET, self.ledger.read_text())

    def started(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return next(
            line.split("=", 1)[1]
            for line in result.stdout.splitlines()
            if line.startswith("ATTEMPT_ID=")
        )

    def rows(self, path):
        return [json.loads(line) for line in path.read_text().splitlines()]

    def stubbed_bin(self, stub):
        dest = self.root / "bin"
        dest.mkdir()
        shutil.copy(BIN, dest / BIN.name)
        module = (BIN.parent / "swarm_usage.py").read_text()
        (dest / "swarm_usage.py").write_text(module + "\n" + stub)
        return dest / BIN.name

    def test_hold_start_and_close(self):
        start = self.cli(*self.start_args())
        attempt = self.started(start)
        self.assertIn("usage (watch-only): HOLD, retry ", start.stderr)
        self.assertIn("if usage stays here", start.stderr)
        run_ledger = self.run_dir / "attempts.jsonl"
        (start_event,) = self.rows(run_ledger)
        self.assertEqual(start_event["attempt_id"], attempt)
        (mirror,) = (self.shared / "outcomes").glob("attempts-*.jsonl")
        self.assertEqual(self.rows(mirror), [start_event])

        self.write_codex_fixture(5)
        close = self.cli(*self.close_args(attempt))
        self.assertEqual(close.returncode, 0, close.stderr)
        self.assertIn("usage (watch-only): ALLOW", close.stderr)
        rows = self.rows(self.ledger)
        self.assertEqual([row["event"] for row in rows], ["start", "start", "close", "close"])
        self.assertEqual({row["attempt_id"] for row in rows}, {attempt})
        self.assertTrue(all(row["in_front"] for row in rows))
        self.assertEqual({row["verdict"] for row in rows[:2]}, {"HOLD"})
        self.assertTrue(all(row["retry_at"] for row in rows[:2]))
        self.assertEqual({row["verdict"] for row in rows[2:]}, {"ALLOW"})
        self.assertTrue(all(row["retry_at"] is None for row in rows[2:]))
        self.assertEqual(self.rows(run_ledger), self.rows(mirror))

    def test_isolated_usage(self):
        result = self.cli("usage", "--harness", "codex", isolated=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Usage verdict  HOLD", result.stdout)

    def test_isolated_attempt_start(self):
        start = self.cli(*self.start_args(), isolated=True)
        attempt = self.started(start)
        self.assertIn("usage (watch-only): HOLD", start.stderr)
        self.assertNotIn("WARNING: usage watch-only check failed", start.stderr)
        rows = self.rows(self.ledger)
        self.assertEqual([row["event"] for row in rows], ["start", "start"])
        self.assertEqual({row["attempt_id"] for row in rows}, {attempt})

    def test_reader_exception_warns_and_allows(self):
        binary = self.stubbed_bin(
            "def assess_usage(*args):\n    raise RuntimeError('SENTINEL-55')\n"
        )
        self.config.unlink()
        start = self.cli(*self.start_args(), binary=binary)
        self.started(start)
        self.assertEqual(start.stderr.count("WARNING:"), 1)
        self.assertIn("usage watch-only check failed", start.stderr)
        self.assertFalse(self.ledger.exists())

    def test_append_exception_warns_and_allows(self):
        binary = self.stubbed_bin("def append_usage(*args):\n    raise OSError('SENTINEL-55')\n")
        start = self.cli(*self.start_args(), binary=binary)
        self.started(start)
        self.assertEqual(start.stderr.count("WARNING:"), 1)
        self.assertIn("usage watch-only recording failed", start.stderr)
        self.assertEqual(len(self.rows(self.run_dir / "attempts.jsonl")), 1)

    def test_reader_leaves_attempts_lock_available(self):
        signal = self.root / "reader-in-progress"
        binary = self.stubbed_bin(
            f"""
_assess_usage = assess_usage
def assess_usage(*args):
    import time
    Path({str(signal)!r}).write_text("reading")
    time.sleep(3)
    return _assess_usage(*args)
"""
        )
        attempt = None
        for action in ("start", "close"):
            args = self.start_args() if action == "start" else self.close_args(attempt)
            signal.unlink(missing_ok=True)
            with subprocess.Popen(
                self.command(*args, binary=binary),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=self.env,
            ) as process:
                try:
                    start = time.monotonic()
                    while not signal.exists() and process.poll() is None:
                        self.assertLess(time.monotonic() - start, 6)
                        time.sleep(0.02)
                    self.assertTrue(signal.exists(), "reader was never entered")
                    self.assertIsNone(process.poll())
                    # Lock uses a persistent sibling .flock inode.
                    lock = self.run_dir / ".swarm/attempts.lock.flock"
                    lock.parent.mkdir(parents=True, exist_ok=True)
                    with lock.open("a") as handle:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    out, err = process.communicate(timeout=8)
                    self.assert_no_secret(out, err)
                    self.assertEqual(process.returncode, 0, err)
                    if action == "start":
                        attempt = next(
                            line.split("=", 1)[1]
                            for line in out.splitlines()
                            if line.startswith("ATTEMPT_ID=")
                        )
                finally:
                    if process.poll() is None:
                        process.kill()

    def test_bare_usage_checks_both_claude_routes_with_one_read(self):
        marker = self.root / "claude-reads"
        binary = self.stubbed_bin(
            f"""
def read_meters(provider, now):
    if provider != "claude":
        return {{}}
    with Path({str(marker)!r}).open("a") as handle:
        handle.write("claude\\n")
    reset = now + timedelta(days=6)
    return {{"claude.5h": Meter(0, now + timedelta(hours=4)),
            "claude.week": Meter(85, reset),
            "claude.fable": Meter(20, reset)}}
"""
        )
        result = self.cli("usage", "--json", binary=binary)
        self.assertEqual(result.returncode, 0, result.stderr)
        claude = [row for row in json.loads(result.stdout) if row["harness"] == "claude"]
        self.assertEqual(len(claude), 5)
        self.assertEqual({row["verdict"] for row in claude if row["model"] == "fable"}, {"ALLOW"})
        self.assertEqual({row["verdict"] for row in claude if row["model"] is None}, {"HOLD"})
        self.assertEqual(marker.read_text().splitlines(), ["claude"])

    def test_usage_count_uses_recent_start_verdict_once(self):
        def row(attempt, verdict, *, event="start", age=timedelta(hours=1), **fields):
            return {
                "event": event,
                "attempt_id": attempt,
                "ts": (self.now - age).isoformat(),
                "verdict": verdict,
                **fields,
            }

        rows = [
            row("fable", "ALLOW", window="claude.week", band="OPEN"),
            row("fable", "ALLOW", window="claude.fable", band="OPEN"),
            row("sonnet", "HOLD", window="claude.week", band="HOLD"),
            row("sonnet", "HOLD", window="claude.5h", band="OPEN"),
            row("missing", "unknown"),
            row("closed", "DRY", event="close"),
            row("manual", "DRY", event="usage"),
            row("old", "DRY", age=timedelta(hours=25)),
            row("future", "DRY", age=-timedelta(hours=1)),
            None,
        ]
        self.ledger.parent.mkdir()
        self.ledger.write_text("bad json\n" + "".join(json.dumps(r) + "\n" for r in rows))
        self.write_codex_fixture(5)
        result = self.cli("usage", "--harness", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Usage verdict  ALLOW", result.stdout)
        self.assertIn("Starts in the last 24 h  1 allowed / 1 refused / 1 unknown", result.stdout)

    def test_marked_run_keeps_usage_in_scratch(self):
        mark = self.cli("run", "scratch", "--run", str(self.run_dir))
        self.assertEqual(mark.returncode, 0, mark.stderr)
        self.started(self.cli(*self.start_args()))
        result = self.cli("usage", "--harness", "codex", "--run", str(self.run_dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0 allowed / 1 refused / 0 unknown", result.stdout)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(len(self.rows(self.run_dir / ".swarm/scratch/outcomes/usage.jsonl")), 4)

    def test_secret_oracle_control(self):
        with self.assertRaises(AssertionError):
            self.assert_no_secret("deliberately leaking stub " + SECRET)


if __name__ == "__main__":
    result = unittest.main(verbosity=2, exit=False).result
    failed = len(result.failures) + len(result.errors)
    print(f"RESULT {result.testsRun - failed} passed, {failed} failed")
    sys.exit(not result.wasSuccessful())
