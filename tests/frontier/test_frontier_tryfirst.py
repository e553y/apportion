#!/usr/bin/env python3
"""Scratch CLI tests for the frontier table and the try-first readout."""

import contextlib
import hashlib
import io
import json
import os
import re
import runpy
import shutil
import statistics
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

for variable in ("SWARM_SHARED_ROOT", "SWARM_GOV_ROOT"):
    configured = os.environ.get(variable)
    live = (Path.home() / "agent-skills").resolve()
    if configured and Path(configured).expanduser().resolve().is_relative_to(live):
        raise SystemExit(f"Refusing to test with {variable} under ~/agent-skills")

HERE = Path(__file__).resolve().parent
BIN = Path(os.environ.get("SWARMCTL_TEST_BIN") or HERE.parents[1] / "skills/_shared/bin/swarmctl")
REPORTS = Path(os.environ.get("SWARM_FRONTIER_REPORTS") or os.devnull)
PROBE = REPORTS / "027/scratch"
FROZEN = PROBE / "frozen"
TRY_FIRST = REPORTS / "061a/fixtures"
MONTH = "attempts-2026-11.jsonl"


def json_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def cell_map(report):
    return {(cell["role"], cell["size"]): cell for cell in report["cells"]}


def candidate_map(cell):
    return {(tuple(c["first"]), tuple(c["fallback"])): c for c in cell["candidates"]}


def frozen_try_first_pair(events):
    starts = [r for r in events if r["event"] == "start"]
    retry, = [r for r in starts if (r.get("requested") or "").startswith("try-first retry")]
    first, = [r for r in starts if r["run_slug"] == retry["run_slug"]
              and r["item"] == retry["item"] and r["attempt_no"] == 1]
    return first["attempt_id"], retry["attempt_id"]


class FrontierTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.shared = self.root / "shared"
        self.outcomes = self.shared / "outcomes"
        self.outcomes.mkdir(parents=True)
        self.env = dict(os.environ, SWARM_SHARED_ROOT=str(self.shared), SWARM_GOV_ROOT=str(self.root / "gov"))
        self.env.pop("SWARM_SCRATCH", None)
        self.mirror = self.outcomes / MONTH
        self.usage = self.outcomes / "usage.jsonl"
        self.costs = self.outcomes / "costs.jsonl"
        self.out = self.root / "frontier.json"

    def require_fixtures(self, *paths):
        missing = [str(p.relative_to(REPORTS)) for p in paths if not p.is_file()]
        if missing:
            self.skipTest(f"missing external frontier fixtures (SWARM_FRONTIER_REPORTS): {', '.join(missing)}")

    def seed(self, with_try_first=False):
        self.require_fixtures(FROZEN / "model-registry.json", FROZEN / "outcomes" / MONTH,
                              FROZEN / "outcomes/costs.jsonl")
        if with_try_first:
            self.require_fixtures(TRY_FIRST / MONTH, TRY_FIRST / "usage.jsonl")
        shutil.copytree(FROZEN, self.shared, dirs_exist_ok=True)
        if with_try_first:
            shutil.copyfile(TRY_FIRST / MONTH, self.mirror)
            shutil.copyfile(TRY_FIRST / "usage.jsonl", self.usage)

    def frontier(self, min_n=5):
        # Exercise the production entry point under the same isolation as the test runner.
        flags = ["-I"] if sys.flags.isolated else ["-B"]
        result = subprocess.run(
            [sys.executable, *flags, str(BIN), "frontier", "--out", str(self.out), "--min-n", str(min_n)],
            env=self.env, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stdout, self.out.with_suffix(".md").read_bytes())
        return json.loads(self.out.read_bytes()), result.stdout.decode()

    def put_rows(self, path, rows):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def synthetic_arm(self, model, n, cost=None):
        events, costs = [], []
        for i in range(n):
            aid = f"test:{model}-{i}:a1"
            events.extend([
                {"attempt_id": aid, "event": "start", "ts": "2026-11-01T00:00:00Z",
                 "run_slug": "test", "item": f"{model}-{i}", "attempt_no": 1,
                 "role": "implementation", "size": "S", "harness": "codex", "model": model},
                {"attempt_id": aid, "event": "link", "session": aid},
                {"attempt_id": aid, "event": "close", "ts": "2026-11-01T00:01:00Z", "outcome": "accepted"},
            ])
            if cost is not None:
                costs.append({"attempt_id": aid, "cost_usd": cost})
        return events, costs

    def seed_metered_try_first(self, percent=int):
        aid = "test:metered:a1"
        start = {"attempt_id": aid, "event": "start", "ts": "2026-11-01T00:00:00Z",
                 "run_slug": "test", "item": "metered", "attempt_no": 1, "role": "implementation",
                 "size": "S", "harness": "antigravity-native-ui", "model": "gemini-4-argon",
                 "requested": "try-first: argon"}
        close = {"attempt_id": aid, "event": "close", "ts": "2026-11-01T00:01:00Z", "outcome": "rejected"}
        retry = dict(start, attempt_id="test:metered:a2", attempt_no=2, ts="2026-11-01T00:02:00Z",
                     requested="try-first retry: neon", model="gemini-4-neon")
        self.put_rows(self.mirror, [start, close, retry])
        self.put_rows(self.costs, [{"attempt_id": aid, "cost_usd": 1}])
        self.put_rows(self.usage, [
            {"attempt_id": aid, "event": event["event"], "ts": event["ts"], "window": window, "used": percent(used),
             "resets": "2026-11-01T01:00:00Z"}
            for window, before, after in (("agy.gemini.5h", 20.0, 25.0), ("agy.gemini.week", 10.0, 12.0))
            for event, used in ((start, before), (close, after))
        ])
        return start, close, retry

    def test_t1_frozen_table_and_candidate_block_match_probe(self):
        self.require_fixtures(PROBE / "probe.py", PROBE / "probe.out.txt",
                              REPORTS / "027F/scratch/probe.rerun.out.txt", REPORTS / "027F/PLAN-DELTA.md")
        self.seed()
        report, markdown = self.frontier()
        probe_stdout = io.StringIO()
        with patch.object(sys, "argv", [str(PROBE / "probe.py"), str(FROZEN / "outcomes")]):
            with contextlib.redirect_stdout(probe_stdout), warnings.catch_warnings():
                warnings.simplefilter("ignore", ResourceWarning)
                probe = runpy.run_path(str(PROBE / "probe.py"))
        probe_text = probe_stdout.getvalue().splitlines()[1:]
        self.assertEqual(probe_text, (PROBE / "probe.out.txt").read_text().splitlines()[1:])
        self.assertEqual(probe_text, (REPORTS / "027F/scratch/probe.rerun.out.txt").read_text().splitlines()[1:])

        # Section 9 rows are the oracle for the displayed figures.
        arms = {}
        row_pattern = re.compile(
            r"^    (.+?)\s+n=(\d+)\s+clean (\d+)/\d+ = \d+% \[(\d+), (\d+)\]\s+"
            r"\$ ([\d.]+|-)\s+\((\d+) known\)\s+(\d+)s\s+user-named (\d+)"
        )
        section9 = "\n".join(probe_text).split("== 9.")[1].split("== 9b.")[0]
        for line in section9.splitlines():
            if " (default model:" in line:
                cell = tuple(line.split("  (default model:")[0].strip().split(" / "))
            match = row_pattern.match(line)
            if match:
                arm, n, k, low, high, cost, cost_n, secs, user = match.groups()
                arms[cell, arm.replace(".", "-")] = (n, k, low, high, cost, cost_n, secs, user)
        self.assertEqual(len(arms), 35)
        actual = {}
        for cell, value in cell_map(report).items():
            for row in value["rows"]:
                low, high = row["clean_ci95"]
                price = row["median_cost"]
                actual[cell, " / ".join(row["arm"]).replace(".", "-")] = (
                    str(row["n"]), str(row["clean"]), f"{100 * low:.0f}", f"{100 * high:.0f}",
                    "-" if price is None else f"{price:.2f}", str(row["cost_n"]),
                    f"{row['median_secs']:.0f}", str(row["user_named"]),
                )
        self.assertEqual(actual, arms)

        # The probe prints only the ten largest headrooms. Compare all 24 pairs from its section 9b data.
        expected = {}
        for headroom, role, size, first, fallback, limit, at_limit in probe["ladder"]:
            if headroom > 0:
                pair = tuple(tuple(r["arm"].replace(".", "-").split(" / ")) for r in (first, fallback))
                observed = first["usd"] + (first["n"] - first["k"]) / first["n"] * fallback["usd"]
                expected[(role, size), pair] = (limit, observed, at_limit, headroom, first["secs"], fallback["secs"])
        actual = {}
        for cell, value in cell_map(report).items():
            for pair, c in candidate_map(value).items():
                names = tuple(tuple(v.replace(".", "-") for v in arm) for arm in pair)
                actual[cell, names] = tuple(c[k] for k in
                                            ("limit", "observed", "at_limit", "headroom", "first_seconds", "fallback_seconds"))
        self.assertEqual((len(report["cells"]), sum(c["pairs"] for c in report["cells"]), len(actual)), (11, 24, 19))
        self.assertEqual(actual, expected)
        plan = (REPORTS / "027F/PLAN-DELTA.md").read_text()
        example = plan.split("\n```\ncandidate: ", 1)[1].split("\n```", 1)[0]
        self.assertEqual(markdown.count("\n### Trial candidates\n"), sum(bool(c["candidates"]) for c in report["cells"]))
        self.assertIn("\n```text\ncandidate: " + example + "\n```\n", markdown)
        for word in ("CHEAPEST", "DEARER", "BETTER", "CARD", "Registry comparison signals", "First pass"):
            self.assertNotIn(word, markdown)
        self.assertIn("took longer than the next grade's median", markdown)
        durations = {}
        for attempt in probe["J"]:
            durations.setdefault((attempt["role"], attempt["size"]), []).append(attempt["secs"])
        self.assertEqual(len(report["grade_check"]), len(durations))
        for grade in report["grade_check"]:
            role, size = grade["role"], grade["size"]
            same = durations[(role, size)]
            above = durations.get((role, {"S": "M", "M": "L"}.get(size)))
            self.assertEqual(grade["median_secs"], statistics.median(same))
            self.assertEqual(grade["longer"], sum(s > statistics.median(above) for s in same) if above else None)

    def test_t2_all_26_clean_retries_count_for_their_arms(self):
        self.seed()
        source = json_lines(self.mirror)
        retry_ids = {r["attempt_id"] for r in source if r["event"] == "start" and r["attempt_no"] > 1}
        accepted = {r["attempt_id"] for r in source if r["event"] == "close" and r["outcome"] == "accepted"}
        defective = {r["attempt_id"] for r in source if r.get("late_defect")}
        retry_ids &= accepted - defective
        self.assertEqual(len(retry_ids), 26)
        self.put_rows(self.mirror, [r for r in source if r["attempt_id"] in retry_ids])
        report, _ = self.frontier(min_n=1)
        rows = [r for cell in report["cells"] for r in cell["rows"]]
        self.assertEqual(sum(r["n"] for r in rows), 26)
        self.assertEqual(sum(r["clean"] for r in rows), 26, "clean retries must count for their own arms")

    def test_t3_four_cost_rows_from_reused_session_contribute_no_cost(self):
        self.seed()
        source = json_lines(self.mirror)
        sessions = {}
        for row in source:
            if row["event"] == "link" and row.get("session"):
                sessions.setdefault(row["session"], set()).add(row["attempt_id"])
        prices = {row["attempt_id"]: row["cost_usd"] for row in json_lines(self.costs)}
        priced_ids = {aid for aid, price in prices.items() if price is not None and round(price, 2) == 25.34}
        reused = [aids for aids in sessions.values() if len(aids) == 4 and aids <= priced_ids]
        self.assertEqual(len(reused), 1, "expected one four-attempt session with identical $25.34 prices")
        aids, = reused
        self.put_rows(self.mirror, [r for r in source if r["attempt_id"] in aids])
        report, markdown = self.frontier(min_n=1)
        rows = [r for cell in report["cells"] for r in cell["rows"]]
        self.assertEqual(sum(r["n"] for r in rows), 4)
        self.assertTrue(all(r["cost_n"] == 0 and r["median_cost"] is None for r in rows))
        self.assertIn("NO COST", markdown)

    def test_t4_unpriced_cell_has_no_candidate(self):
        first, _ = self.synthetic_arm("first", 5)
        second, _ = self.synthetic_arm("second", 5)
        self.put_rows(self.mirror, first + second)
        report, markdown = self.frontier()
        self.assertEqual(markdown.count("NO COST"), 2)
        self.assertNotIn("candidate:", markdown)
        self.assertEqual(report["cells"][0]["pairs"], 0)

    def test_t5_same_inputs_produce_identical_bytes(self):
        self.seed_metered_try_first()
        report, text = self.frontier(min_n=1)
        raw = self.out.read_bytes()
        _, repeat = self.frontier(min_n=1)
        self.assertNotIn("generated_at", report)
        self.assertEqual(raw, self.out.read_bytes())
        self.assertEqual(text.encode(), repeat.encode())

    def test_t6_try_first_counts_tasks_and_loss_and_credits_the_rescue(self):
        self.seed(with_try_first=True)
        source = json_lines(self.mirror)
        report, markdown = self.frontier()
        self.assertEqual(report["try_first"], [
            {"arm": ["codex", "gpt-6.1-terra", "medium"], "n": 3, "clean": 2, "failed": 1,
             "loss": {"seconds": 385.0, "five_hour": 5, "week": 1}},
        ])
        self.assertIn("3 tasks, 2 clean first tries, 1 failed; loss 6.4 min, 5 / 1 points (5-hour / week)", markdown)
        self.assertEqual(markdown.count("whole percents of a meter shared by all swarms"), 1)
        pair = frozen_try_first_pair(source)
        self.put_rows(self.mirror, [r for r in source if r["attempt_id"] in pair])
        rescue, _ = self.frontier(min_n=1)
        sol, = [r for cell in rescue["cells"] for r in cell["rows"] if "gpt-6.2-sol" in r["arm"]]
        self.assertEqual(sol["clean"], 1, "the try-first rescue counts as clean for Sol")

    def test_t7_missing_or_unreadable_usage_prevents_partial_loss(self):
        self.seed(with_try_first=True)
        source = json_lines(self.mirror)
        first_id, retry_id = frozen_try_first_pair(source)
        # A second run can reuse the same item ID. Keep its failed first try unmetered.
        pair = [dict(r, run_slug="other", attempt_id=r["attempt_id"].replace(r["run_slug"] + ":", "other:", 1))
                for r in source if r["attempt_id"] in (first_id, retry_id)]
        self.put_rows(self.mirror, source + pair)
        report, markdown = self.frontier()
        self.assertEqual(report["try_first"][0]["n"], 4)
        self.assertEqual(report["try_first"][0]["failed"], 2)
        self.assertIsNone(report["try_first"][0]["loss"])
        self.assertIn("loss NO READING", markdown)
        self.assertNotIn("5 / 1 points", markdown)
        self.put_rows(self.mirror, source)
        readings = json_lines(self.usage)
        target = next(r for r in readings if r["attempt_id"] == first_id
                      and r["event"] == "close" and r["window"] == "codex.week")
        for keep, used in ((False, None), (True, "unreadable"), (True, 0)):
            with self.subTest(keep=keep, used=used):
                target["used"] = used
                self.put_rows(self.usage, readings if keep else [r for r in readings if r is not target])
                report, markdown = self.frontier()
                self.assertIsNone(report["try_first"][0]["loss"])
                self.assertIn("loss NO READING", markdown)

    def test_t8_antigravity_float_readings_produce_window_points(self):
        self.seed_metered_try_first(percent=float)
        report, markdown = self.frontier()
        loss = report["try_first"][0]["loss"]
        self.assertEqual(loss, {"seconds": 120, "five_hour": 5, "week": 2})
        self.assertIn("loss 2.0 min, 5 / 2 points (5-hour / week)", markdown)
        self.assertNotIn("NO READING", markdown)

    def test_t9_handover_uses_first_of_two_retries(self):
        start, close, first_retry = self.seed_metered_try_first()
        second_retry = dict(first_retry, attempt_id="test:metered:a3", attempt_no=3, ts="2026-11-01T00:05:00Z")
        for retries in ((first_retry, second_retry), (second_retry, first_retry)):
            with self.subTest(retry_order=[r["attempt_no"] for r in retries]):
                self.put_rows(self.mirror, [start, close, *retries])
                report, _ = self.frontier()
                self.assertEqual(report["try_first"][0]["loss"]["seconds"], 120)

    def test_t10_unjudged_first_tries_do_not_count_or_hide_loss(self):
        start, close, retry = self.seed_metered_try_first()
        events = [start, close, retry]
        for item, outcome in (("cancelled", "cancelled"), ("infra", "infra_failed"), ("open", None)):
            aid = f"test:{item}:a1"
            events.append(dict(start, attempt_id=aid, item=item))
            if outcome:
                events.append(dict(close, attempt_id=aid, outcome=outcome))
        self.put_rows(self.mirror, events)
        report, markdown = self.frontier()
        row, = report["try_first"]
        self.assertEqual((row["n"], row["clean"], row["failed"]), (1, 0, 1))
        self.assertEqual(row["loss"], {"seconds": 120, "five_hour": 5, "week": 2})
        self.assertNotIn("NO READING", markdown)

    def test_c1_frontier_writes_only_its_outputs(self):
        self.seed_metered_try_first()
        (self.shared / "model-registry.json").write_text('{"models": []}\n')
        latch = self.shared / "model-latch.json"
        latch.write_text('{"latched": []}\n')

        def snapshot():
            return {p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
                    for p in self.root.rglob("*") if p.is_file() and p not in (self.out, self.out.with_suffix(".md"))}

        before = snapshot()
        self.frontier(min_n=1)
        self.assertEqual(snapshot(), before, "frontier changed an input or wrote an extra file")

    def test_c2_contradictory_run_ledger_is_ignored(self):
        first, costs = self.synthetic_arm("first", 5, 5)
        run = self.root / "run"
        run.mkdir()
        for row in first:
            row["run"] = str(run)
        self.put_rows(self.mirror, first)
        self.put_rows(self.costs, costs)
        before, before_text = self.frontier()
        for row in first:
            if row["event"] == "close":
                row["outcome"] = "rejected"
        self.put_rows(run / "attempts.jsonl", first)
        (self.outcomes / "runs.txt").write_text(str(run) + "\n")
        after, after_text = self.frontier()
        self.assertEqual(after, before, "the contradictory run ledger changed the mirror table")
        self.assertEqual(after_text, before_text)

    def test_c3_rejection_crosses_break_even_and_removes_candidate(self):
        first, first_costs = self.synthetic_arm("first", 5, 5)
        second, second_costs = self.synthetic_arm("second", 5, 10)
        self.put_rows(self.mirror, first + second)
        self.put_rows(self.costs, first_costs + second_costs)
        before, markdown = self.frontier()
        self.assertIn("candidate: first default first, second default on trouble", markdown)
        first[2]["outcome"] = "rejected"
        self.put_rows(self.mirror, first + second)
        after, markdown = self.frontier()
        a, b = before["cells"][0], after["cells"][0]
        self.assertLess(b["rows"][0]["clean_ci95"][0], a["rows"][0]["clean_ci95"][0],
                        "rejection must change the Wilson interval")
        self.assertEqual((a["pairs"], b["pairs"]), (1, 1))
        self.assertEqual(b["candidates"], [], "candidate must disappear at break-even")
        self.assertNotIn("candidate:", markdown)

    def test_c4_minimum_five_omits_four_attempt_arm(self):
        first, first_costs = self.synthetic_arm("four", 4, 1)
        second, second_costs = self.synthetic_arm("five", 5, 10)
        self.put_rows(self.mirror, first + second)
        self.put_rows(self.costs, first_costs + second_costs)
        report, text = self.frontier(min_n=5)
        self.assertEqual([r["n"] for r in report["cells"][0]["rows"]], [5],
                         "--min-n 5 must omit the four-attempt arm")
        self.assertNotIn("four", text)
        self.assertEqual(report["cells"][0]["pairs"], 0)
        _, text = self.frontier(min_n=4)
        self.assertIn("candidate: four default first, five default on trouble", text)


if __name__ == "__main__":
    unittest.main()
