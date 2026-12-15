#!/usr/bin/env python3
"""Offline controls for the standalone usage command. Run with Python 3.9 or newer."""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

for variable in ("SWARM_SHARED_ROOT", "SWARM_GOV_ROOT"):
    configured = os.environ.get(variable)
    live = (Path.home() / "agent-skills").resolve()
    if configured and Path(configured).expanduser().resolve().is_relative_to(live):
        raise SystemExit(f"Refusing to test with {variable} under ~/agent-skills")

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
MODULE = Path(
    os.environ.get("SWARM_USAGE_TEST_MODULE")
    or HERE.parents[1] / "skills" / "_shared" / "bin" / "swarm_usage.py"
)
SPEC = importlib.util.spec_from_file_location("swarm_usage", MODULE)
usage = importlib.util.module_from_spec(SPEC)
sys.dont_write_bytecode = True
SPEC.loader.exec_module(usage)

UTC = timezone.utc
PST = timezone(timedelta(hours=-8))
NOW = datetime(2026, 11, 25, 20, 54, tzinfo=PST)
HOURS = NOW + timedelta(hours=4)
WEEK = datetime(2026, 11, 29, 13, tzinfo=PST)
GOOD = {"claude.5h": (3, HOURS), "claude.week": (62, WEEK), "claude.fable": (20, WEEK)}
DEFAULTS = usage.UsageConfig(frozenset(), 1.0)


class UsageTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.config = self.root / "fleet" / "config.json"
        self.config.parent.mkdir()
        self.ledger = self.root / "outcomes" / "usage.jsonl"
        self.fixture = self.root / "fixtures"
        self.fixture.mkdir()
        self.run_path = self.root / "runs" / "manager"
        self.run_path.mkdir(parents=True)

    def set_config(self, block):
        self.config.write_text(json.dumps({"usage": block}), encoding="utf-8")

    def cli(self, *args):
        env = dict(
            os.environ,
            SWARM_SHARED_ROOT=str(self.root),
            SWARM_GOV_ROOT=str(self.root / "gov"),
            SWARM_USAGE_FIXTURE=str(self.fixture),
        )
        return subprocess.run(
            [sys.executable, "-B", str(MODULE), "usage", *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )

    def test_golden(self):
        rows = json.loads((FIXTURES / "055f-golden.json").read_text(encoding="utf-8"))
        self.assertEqual(len(rows), 47)
        for name, used, now, reset, band, ahead in rows:
            with self.subTest(name=name, now=now):
                verdict = usage.usage_judge(
                    name, used, datetime.fromisoformat(now), datetime.fromisoformat(reset), "M"
                )
                self.assertEqual(verdict.band, band)
                shown = f"{verdict.days_ahead:+.2f}" if verdict.days_ahead is not None else None
                self.assertEqual(shown, ahead)

    def test_boundaries(self):
        reset = NOW + timedelta(days=3.5)
        for ahead, expected in ((1, "OPEN"), (1.0001, "FRONT"), (2, "FRONT"), (2.0001, "HOLD")):
            with self.subTest(ahead=ahead):
                # This elapsed percentage produces an overshoot of 4e-16 at the one-day line.
                used = 50 + ahead * 100 / 7
                self.assertEqual(usage.usage_judge("x.week", used, NOW, reset).band, expected)
        for value, expected in ((75, "OPEN"), (76, "NOFIT"), (100, "DRY"), (None, "UNKNOWN")):
            with self.subTest(used=value):
                self.assertEqual(usage.usage_judge("x.5h", value, NOW, HOURS, "M").band, expected)
        for value, expected in ((0, "OPEN"), (50, "UNKNOWN"), (100, "UNKNOWN")):
            self.assertEqual(usage.usage_judge("x.week", value, NOW, NOW).band, expected)

    def test_retry(self):
        at = NOW.replace(hour=9, minute=52)
        readings = {"claude.5h": (95, at + timedelta(hours=4)), "claude.week": (89, WEEK)}
        expected = datetime(2026, 11, 27, 18, 32, tzinfo=PST)
        for front in (False, True):
            with self.subTest(front=front):
                result = usage.usage_start("claude", "sonnet", "M", front, at, readings)
                self.assertEqual(result.verdict, "HOLD")
                retry = expected - timedelta(days=front)
                self.assertEqual(result.retry_at, retry)
                quiet = dict(readings, **{"claude.5h": (0, retry + timedelta(hours=5))})
                early = usage.usage_start(
                    "claude", "sonnet", "M", front, retry - timedelta(minutes=2), quiet
                )
                on_time = usage.usage_start("claude", "sonnet", "M", front, retry, quiet)
                self.assertIn(early.verdict, ("HOLD", "FRONT"))
                self.assertEqual(on_time.verdict, "ALLOW")
        reset = expected + timedelta(hours=2)
        readings["claude.5h"] = (95, reset)
        result = usage.usage_start("claude", "sonnet", "M", False, at, readings)
        self.assertEqual(result.verdict, "HOLD")
        self.assertEqual(result.retry_at, reset)
        self.assertIn("if usage stays here", usage.format_usage(result)[-1])

    def test_front_path(self):
        link = self.root / "linked-run"
        link.symlink_to(self.run_path)
        self.set_config({"front": [str(link), "manager", 1]})
        config = usage.read_config(self.root)
        self.assertEqual(config.front, {str(self.run_path)})
        self.assertIn("invalid front entry", config.warning)

        def assess(run):
            return usage.assess_usage(
                "claude",
                "sonnet",
                "S",
                run,
                usage.read_config(self.root),
                now=NOW,
                reader=lambda *_: {name: usage.Meter(*meter) for name, meter in GOOD.items()},
            )

        self.assertTrue(assess(self.run_path).in_front)
        self.assertEqual(assess(self.run_path).verdict, "ALLOW")
        self.assertEqual(assess(self.root / "manager").verdict, "FRONT")
        self.set_config({"front": []})
        self.assertEqual(assess(self.run_path).verdict, "FRONT")

    def test_config(self):
        for data in (None, "{", '{"usage": []}'):
            if data is not None:
                self.config.write_text(data, encoding="utf-8")
            config = usage.read_config(self.root)
            self.assertEqual(config[:2], DEFAULTS[:2])
            if data is None:  # no config file at all: silent defaults
                self.assertIsNone(config.warning)
            else:
                self.assertTrue(config.warning)
        self.set_config(
            {"front_days": 9, "open_days": 9, "claude": {"lead_days": 8}, "lead_days": 0.5}
        )
        config = usage.read_config(self.root)
        self.assertEqual(config.lead_days, 0.5)
        self.assertEqual(config.warning, "ignoring unsupported usage keys")
        actual = usage.usage_start("claude", "sonnet", "S", False, NOW, GOOD, lead_days=0.5)
        self.assertEqual(actual.verdict, "FRONT")
        for invalid in (True, -1, "3", float("inf"), float("nan"), 10**350):
            self.set_config({"lead_days": invalid})
            self.assertEqual(usage.read_config(self.root).lead_days, 1)

    def test_readers(self):
        codex = usage.read_meters("codex", NOW, FIXTURES)
        self.assertEqual(
            {name: meter.used for name, meter in codex.items()}, {"codex.week": 20, "codex.5h": 80}
        )
        self.assertEqual(codex["codex.5h"].resets, datetime.fromtimestamp(1795671660, UTC))
        late_year = datetime(2026, 12, 31, 23, 20, tzinfo=PST)
        claude = usage.read_meters("claude", late_year, FIXTURES)
        self.assertEqual(
            {name: meter.used for name, meter in claude.items()},
            {"claude.5h": 25, "claude.week": 80, "claude.fable": 30},
        )
        self.assertEqual(claude["claude.5h"].resets, late_year.replace(minute=45))
        self.assertEqual(claude["claude.week"].resets, datetime(2027, 1, 3, 13, tzinfo=PST))
        agy = usage.read_meters("agy", NOW, FIXTURES)
        self.assertEqual(
            {name: meter.used for name, meter in agy.items()},
            {"agy.gemini.week": 86, "agy.gemini.5h": 31, "agy.cg.week": 0, "agy.cg.5h": 0},
        )
        self.assertEqual(agy["agy.cg.week"].resets, datetime.fromtimestamp(0, UTC))
        self.assertEqual(
            agy["agy.gemini.week"].resets, datetime(2026, 12, 1, 9, 27, 13, tzinfo=UTC)
        )

    def test_expired_full(self):
        old = usage.Meter(100, NOW - timedelta(minutes=1))
        fresh = usage.Meter(1, NOW + timedelta(days=7))
        for short_used, second, verdict in (
            (70, old, "unknown"),
            (99, old, "NOFIT"),
            (70, fresh, "ALLOW"),
            (70, None, "unknown"),
        ):
            with self.subTest(short_used=short_used, second=second, verdict=verdict):
                short = usage.Meter(short_used, HOURS)
                first_read = {"codex.5h": short, "codex.week": old}
                second_read = {"codex.week": second} if second else {}
                with patch.object(
                    usage, "read_meters", side_effect=[first_read, second_read]
                ) as reader:
                    result = usage.assess_usage(
                        "codex", None, "M", None, DEFAULTS, now=NOW, reader=reader
                    )
                self.assertEqual(reader.call_count, 2)
                self.assertEqual(result.verdict, verdict)
                self.assertEqual(result.retry_at, HOURS if verdict == "NOFIT" else None)
                self.assertEqual(result.windows[1].band, "OPEN" if second == fresh else "UNKNOWN")

    def test_epoch_zero(self):
        agy = usage.read_meters("agy", NOW, FIXTURES)
        with patch.object(usage, "read_meters", return_value=agy) as reader:
            result = usage.assess_usage(
                "antigravity-native-ui", "gpt-6.2-sol", "L", None, DEFAULTS, now=NOW, reader=reader
            )
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(result.verdict, "ALLOW")
        self.assertEqual(
            [window.window for window in result.windows], ["agy.cg.5h", "agy.cg.week"]
        )

    def test_unknown_and_log(self):
        self.set_config({})
        (self.fixture / "codex.json").write_text('{"rate_limit":', encoding="utf-8")
        (self.fixture / "claude.txt").write_text("Current session: 23% used", encoding="utf-8")
        (self.fixture / "agy.txt").write_text(
            "Gemini Models\tWeekly Limit Remaining\t5%", encoding="utf-8"
        )
        command = self.cli("--json")
        self.assertEqual(command.returncode, 0, command.stderr)
        rows = [json.loads(line) for line in self.ledger.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(json.loads(command.stdout), rows)
        self.assertEqual(len(rows), 11)
        self.assertEqual({(row["verdict"], row["band"]) for row in rows}, {("unknown", "unknown")})
        text = self.cli("--harness", "codex")
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertIn("Usage verdict  unknown", text.stdout)
        self.assertIn("warning", text.stdout)
        self.assertNotIn("OPEN", text.stdout)
        self.assertEqual(len(self.ledger.read_text(encoding="utf-8").splitlines()), 13)

    def test_cli_readable_refusal(self):
        self.set_config({"open_days": 9, "front": ["display name"]})
        now = datetime.now(UTC)
        resets = now + timedelta(hours=4, seconds=30)
        limits = {
            "rate_limit": {
                "primary_window": {
                    "limit_window_seconds": 18000,
                    "used_percent": 80,
                    "reset_at": int(resets.timestamp()),
                },
            },
        }
        (self.fixture / "codex.json").write_text(json.dumps(limits), encoding="utf-8")
        command = self.cli("--harness", "codex", "--size", "M")
        self.assertEqual(command.returncode, 0, command.stderr)
        self.assertEqual(len(command.stderr.splitlines()), 1)
        self.assertIn("Usage verdict  NOFIT", command.stdout)
        self.assertIn("if usage stays here", command.stdout)
        self.assertIn("one or more windows could not be read", command.stdout)
        rows = [json.loads(line) for line in self.ledger.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["band"] for row in rows], ["NOFIT", "unknown"])
        self.assertEqual({row["verdict"] for row in rows}, {"NOFIT"})
        expected = usage._ceil_minute(resets.replace(microsecond=0)).isoformat(timespec="seconds")
        self.assertEqual({row["retry_at"] for row in rows}, {expected})

    def test_fable(self):
        def verdict(model, readings):
            return usage.usage_start("claude-native-ui", model, "M", False, NOW, readings).verdict

        self.assertEqual(verdict("claude-sonnet-5-5", GOOD), "FRONT")
        self.assertEqual(verdict("claude-fable-5-2", GOOD), "ALLOW")
        self.assertEqual(
            verdict("claude-fable-5-2", dict(GOOD, **{"claude.fable": (97, WEEK)})), "HOLD"
        )
        self.assertEqual(
            verdict("claude-fable-5-2", dict(GOOD, **{"claude.week": (100, WEEK)})), "DRY"
        )

    def test_no_secret(self):
        self.set_config({})
        sentinel = "SENTINEL-55"
        (self.fixture / "auth.json").write_text(
            json.dumps({"tokens": {"access_token": sentinel}}), encoding="utf-8"
        )
        raw = (FIXTURES / "codex.json").read_text(encoding="utf-8")
        response = json.dumps(dict(json.loads(raw), ignored=sentinel)).encode()

        def fake_fetch(request, timeout):
            self.assertEqual(timeout, 15)
            self.assertEqual(request.get_header("Authorization"), f"Bearer {sentinel}")
            self.assertNotIn("Authorization", request.headers)
            return io.BytesIO(response)

        stdout, stderr = io.StringIO(), io.StringIO()
        self.addCleanup(stdout.close)
        self.addCleanup(stderr.close)
        env_get = os.environ.get

        def lookup(name, default=None):
            if name == "CODEX_HOME":
                return str(self.fixture)
            if name == "SWARM_USAGE_FIXTURE":
                return None
            if name == "SWARM_SHARED_ROOT":
                return str(self.root)
            return env_get(name, default)

        for fetch in (fake_fetch, OSError(sentinel)):
            with (
                patch.object(usage.os.environ, "get", side_effect=lookup),
                patch.object(usage, "urlopen", side_effect=fetch),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                self.assertEqual(usage.main(["usage", "--harness", "codex", "--json"]), 0)
            self.assertNotIn(sentinel, stdout.getvalue())
            self.assertNotIn(sentinel, stderr.getvalue())
            self.assertNotIn(sentinel, self.ledger.read_text(encoding="utf-8"))

    def test_live_root_guard(self):
        live = Path.home() / "agent-skills"
        link = self.root / "live"
        link.symlink_to(live)
        for variable in ("SWARM_SHARED_ROOT", "SWARM_GOV_ROOT"):
            env = dict(os.environ, SWARM_SHARED_ROOT=str(self.root), SWARM_GOV_ROOT=str(self.root))
            env[variable] = str(link)
            command = subprocess.run(
                [sys.executable, "-B", str(Path(__file__))],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(command.returncode, 0)
            self.assertIn(f"Refusing to test with {variable}", command.stderr)


if __name__ == "__main__":
    program = unittest.main(verbosity=2, exit=False)
    result = program.result
    failed = len(result.failures) + len(result.errors)
    print(f"RESULT {result.testsRun - failed} passed, {failed} failed")
    sys.exit(not result.wasSuccessful())
