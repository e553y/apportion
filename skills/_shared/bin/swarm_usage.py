#!/usr/bin/env python3
"""Read provider usage and report pace and fit verdicts. Requires Python 3.9."""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from typing import NamedTuple, Optional
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc
WEEK_SECONDS = 7 * 24 * 60 * 60
FRONT_EXTRA = 1.0
DEFAULT_LEAD = 1.0
EPSILON = 1e-9
FIT = {"S": 10, "M": 25, "L": 50}
REFUSAL_ORDER = ("FRONT", "NOFIT", "HOLD", "DRY")

CLAUDE_LABELS = {
    "current session": "claude.5h",
    "current week (all models)": "claude.week",
    "current week (fable)": "claude.fable",
}
AGY_POOLS = {"gemini models": "agy.gemini", "claude and gpt models": "agy.cg"}
AGY_WINDOWS = {"five hour limit remaining": "5h", "weekly limit remaining": "week"}
FIXTURES = {"codex": "codex.json", "claude": "claude.txt", "agy": "agy.txt"}


class Meter(NamedTuple):
    used: float
    resets: datetime


class WindowVerdict(NamedTuple):
    window: str
    band: str
    meter: Optional[Meter]
    days_ahead: Optional[float]
    detail: str


class UsageVerdict(NamedTuple):
    now: datetime
    verdict: str
    windows: tuple
    in_front: bool
    retry_at: Optional[datetime]


class UsageConfig(NamedTuple):
    front: frozenset
    lead_days: float
    warning: Optional[str] = None


def _number(value):
    return type(value) in (int, float) and abs(value) <= sys.float_info.max


def _percent(value):
    return _number(value) and 0 <= value <= 100


def _epoch(value):
    if _number(value):
        try:
            return datetime.fromtimestamp(value, UTC)
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _iso_reset(text):
    if text == "0":
        return _epoch(0)
    try:
        reset = datetime.fromisoformat(text.removesuffix("Z").removesuffix(" UTC"))
    except ValueError:
        return None
    return reset.replace(tzinfo=UTC) if reset.tzinfo is None else reset


def _claude_reset(text, now):
    match = re.fullmatch(
        r"([A-Za-z]{3} \d{1,2}) at (\d{1,2})(?::(\d{2}))?([ap]m) \(([^)]+)\)", text
    )
    if not match:
        return None
    month_day, hour, minute, am_pm, zone = match.groups()
    try:
        tz = ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError):
        return None
    local = now.astimezone(tz)
    candidates = []
    for year in (local.year - 1, local.year, local.year + 1):
        try:
            stamp = datetime.strptime(
                f"{year} {month_day} {hour}:{minute or '00'}{am_pm}", "%Y %b %d %I:%M%p"
            )
            candidates.append(stamp.replace(tzinfo=tz))
        except ValueError:
            continue
    candidates = [stamp.astimezone(UTC) for stamp in candidates]
    return min(candidates, key=lambda stamp: abs(stamp - now), default=None)


def parse_codex(raw):
    try:
        limits = json.loads(raw)["rate_limit"]
        windows = (limits.get("primary_window"), limits.get("secondary_window"))
    except (AttributeError, KeyError, TypeError, ValueError):
        return {}
    meters = {}
    for window in windows:
        if not isinstance(window, dict):
            continue
        duration = window.get("limit_window_seconds")
        used = window.get("used_percent")
        reset = _epoch(window.get("reset_at"))
        if duration == 18000 and _percent(used) and reset is not None:
            meters["codex.5h"] = Meter(used, reset)
        if duration == WEEK_SECONDS and _percent(used) and reset is not None:
            meters["codex.week"] = Meter(used, reset)
    return meters


def parse_claude(raw, now):
    meters = {}
    for line in raw.splitlines():
        match = re.fullmatch(r"\s*([^:]+):\s*(\d{1,3})% used\s*·\s*resets (.+?)\s*", line)
        if not match:
            continue
        label, used, reset_text = match.groups()
        window = CLAUDE_LABELS.get(label.casefold())
        reset = _claude_reset(reset_text, now) if window else None
        if reset is not None and _percent(int(used)):
            meters[window] = Meter(int(used), reset)
    return meters


def parse_agy(raw):
    meters = {}
    for line in raw.splitlines():
        fields = [field.strip() for field in line.split("\t")]
        if len(fields) != 4:
            continue
        pool, label, remaining, reset_text = fields
        prefix = AGY_POOLS.get(pool.casefold())
        suffix = AGY_WINDOWS.get(label.casefold())
        match = re.fullmatch(r"(\d{1,3}(?:\.\d+)?)\s*%(?:\s+(?:left|remaining))?", remaining)
        if not (prefix and suffix and match):
            continue
        left = float(match[1])
        reset = _iso_reset(reset_text)
        if _percent(left) and reset is not None:
            meters[f"{prefix}.{suffix}"] = Meter(100 - left, reset)
    return meters


def _read_codex():
    try:
        directory = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        token = json.loads((directory / "auth.json").read_text(encoding="utf-8"))["tokens"][
            "access_token"
        ]
        if not isinstance(token, str) or not token:
            return ""
        request = Request(
            "https://chatgpt.com/backend-api/wham/usage",
            headers={"Accept": "application/json"},
            method="GET",
        )
        request.add_unredirected_header("Authorization", "Bearer " + token)
        with urlopen(request, timeout=15) as response:
            return response.read().decode("utf-8")
    except (KeyError, TypeError, ValueError, OSError, HTTPException):
        return ""


def _read_command(provider):
    try:
        process = subprocess.run(
            [provider, "-p", "/usage"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
            check=True,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    return process.stdout


def read_meters(provider, now, fixture=None):
    """Return parsed meters only. An unreadable source yields missing windows."""
    if fixture is None:
        fixture = os.environ.get("SWARM_USAGE_FIXTURE")
    if fixture is not None:
        try:
            raw = (Path(fixture) / FIXTURES[provider]).read_text(encoding="utf-8")
        except (KeyError, OSError, ValueError):
            return {}
    else:
        raw = _read_codex() if provider == "codex" else _read_command(provider)
    if provider == "codex":
        return parse_codex(raw)
    if provider == "claude":
        return parse_claude(raw, now)
    return parse_agy(raw)


def usage_windows(harness, model):
    """Return (window, dry_only) pairs for the selected harness and model."""
    harness, model = (harness or "").casefold(), (model or "").casefold()
    if harness.startswith("claude"):
        if "fable" in model:
            return (("claude.5h", False), ("claude.fable", False), ("claude.week", True))
        return (("claude.5h", False), ("claude.week", False))
    if harness.startswith("codex"):
        return (("codex.5h", False), ("codex.week", False))
    if harness.startswith(("antigravity", "agy")):
        pool = "agy.cg" if model.startswith(("claude", "gpt")) else "agy.gemini"
        return ((pool + ".5h", False), (pool + ".week", False))
    return ()


def days_ahead(used, now, resets):
    elapsed = 100 * (1 - (resets - now).total_seconds() / WEEK_SECONDS)
    return (used - elapsed) * 7 / 100


def usage_judge(window, used, now, resets, size="S", lead_days=DEFAULT_LEAD, *, dry_only=False):
    """Judge one window using unrounded usage and elapsed time."""
    if not _percent(used) or resets is None:
        return WindowVerdict(window, "UNKNOWN", None, None, "not readable")
    meter = Meter(used, resets)
    if resets <= now:
        if used == 0:
            detail = f"100 left, window not started (reset {resets:%Y-%m-%d})"
            return WindowVerdict(window, "OPEN", meter, None, detail)
        detail = f"used {used:g}% but the reset has passed. Needs a fresh reading."
        return WindowVerdict(window, "UNKNOWN", meter, None, detail)
    if used >= 100:
        return WindowVerdict(window, "DRY", meter, None, "0% left")
    if window.endswith(".5h"):
        left = 100 - used
        need = FIT.get(size or "S", FIT["M"])
        if left < need:
            detail = f"{left:g}% left, about {need}% needed by size {size}"
            return WindowVerdict(window, "NOFIT", meter, None, detail)
        return WindowVerdict(window, "OPEN", meter, None, f"{left:g}% left")
    ahead = days_ahead(used, now, resets)
    band = "OPEN"
    if not dry_only and ahead > lead_days + EPSILON:
        band = "HOLD" if ahead > lead_days + FRONT_EXTRA + EPSILON else "FRONT"
    detail = f"used {used:g}%, even pace {used - ahead * 100 / 7:.1f}%, {ahead:+.2f} days ahead"
    if dry_only:
        detail += " (checked for exhaustion)"
    return WindowVerdict(window, band, meter, ahead, detail)


def _retry_time(window, in_front, lead_days):
    if window.band in ("DRY", "NOFIT"):
        return window.meter.resets
    limit = lead_days + (FRONT_EXTRA if in_front else 0)
    elapsed = window.meter.used - limit * 100 / 7
    return window.meter.resets - timedelta(seconds=WEEK_SECONDS * (1 - elapsed / 100))


def _ceil_minute(timestamp):
    utc_stamp = timestamp.astimezone(UTC)
    base = utc_stamp.replace(second=0, microsecond=0)
    return base if utc_stamp == base else base + timedelta(minutes=1)


def usage_start(harness, model, size, in_front, now, reading, *, lead_days=DEFAULT_LEAD):
    """Evaluate one start from a mapping of window names to (used, resets)."""
    windows = []
    for window, dry_only in usage_windows(harness, model):
        used, resets = reading.get(window) or (None, None)
        windows.append(usage_judge(window, used, now, resets, size, lead_days, dry_only=dry_only))
    if not windows:
        windows.append(WindowVerdict("provider", "UNKNOWN", None, None, "unsupported harness"))
    blocking = [
        window
        for window in windows
        if window.band in REFUSAL_ORDER and (window.band != "FRONT" or not in_front)
    ]
    if blocking:
        verdict = max(blocking, key=lambda window: REFUSAL_ORDER.index(window.band)).band
        retry = max(_retry_time(window, in_front, lead_days) for window in blocking)
        return UsageVerdict(now, verdict, tuple(windows), in_front, _ceil_minute(retry))
    verdict = "unknown" if any(window.band == "UNKNOWN" for window in windows) else "ALLOW"
    return UsageVerdict(now, verdict, tuple(windows), in_front, None)


def _measure(windows, now, reader):
    clock = datetime.now(UTC) if now is None else now
    if not windows:
        return clock, {}
    provider = windows[0].split(".")[0]
    meters = dict(reader(provider, clock))
    clock = datetime.now(UTC) if now is None else now
    expired = [
        window
        for window in windows
        if window in meters and meters[window].used > 0 and meters[window].resets <= clock
    ]
    if expired:
        refreshed = reader(provider, clock)
        for window in expired:
            meters.pop(window)
            if window in refreshed:
                meters[window] = refreshed[window]
        clock = datetime.now(UTC) if now is None else now
    return clock, meters


def assess_usage(harness, model, size, run, config, *, now=None, reader=read_meters):
    """Read the relevant provider. Re-read expired used windows at most once."""
    windows = [window for window, _ in usage_windows(harness, model)]
    clock, meters = _measure(windows, now, reader)
    in_front = run is not None and _canonical_path(run) in config.front
    return usage_start(harness, model, size, in_front, clock, meters, lead_days=config.lead_days)


def _canonical_path(path):
    try:
        return str(Path(path).expanduser().resolve())
    except (OSError, RuntimeError, ValueError):
        return None


def read_config(root):
    """Read the usage block and combine config issues in one warning."""
    try:
        usage = json.loads((Path(root) / "fleet" / "config.json").read_text(encoding="utf-8"))[
            "usage"
        ]
        if not isinstance(usage, dict):
            raise ValueError
    except FileNotFoundError:
        return UsageConfig(frozenset(), DEFAULT_LEAD, None)
    except (KeyError, OSError, TypeError, ValueError):
        return UsageConfig(
            frozenset(), DEFAULT_LEAD, "missing or invalid usage config; using defaults"
        )
    problems = []
    if usage.keys() - {"front", "lead_days"}:
        problems.append("ignoring unsupported usage keys")
    lead = usage.get("lead_days", DEFAULT_LEAD)
    if not _number(lead) or lead < 0:
        lead = DEFAULT_LEAD
        problems.append("invalid lead_days; using default")
    front = set()
    entries = usage.get("front", [])
    if not isinstance(entries, list):
        entries = []
        problems.append("invalid front list")
    for entry in entries:
        path = None
        if isinstance(entry, str) and Path(entry).is_absolute():
            path = _canonical_path(entry)
        if path is None:
            problems.append("ignoring invalid front entry")
        else:
            front.add(path)
    return UsageConfig(frozenset(front), lead, ", ".join(dict.fromkeys(problems)) or None)


def _stamp(timestamp):
    return timestamp.astimezone(UTC).isoformat(timespec="seconds") if timestamp else None


def usage_rows(result, harness, model, size, run, *, attempt=None, event="usage"):
    """Produce one log record per window, with the verdict for the whole check."""
    return [
        {
            "ts": _stamp(result.now),
            "run": _canonical_path(run) if run is not None else None,
            "attempt_id": attempt,
            "event": event,
            "harness": harness,
            "model": model,
            "size": size,
            "window": window.window,
            "used": window.meter.used if window.meter else None,
            "resets": _stamp(window.meter.resets) if window.meter else None,
            "band": "unknown" if window.band == "UNKNOWN" else window.band,
            "days_ahead": window.days_ahead,
            "verdict": result.verdict,
            "in_front": result.in_front,
            "retry_at": _stamp(result.retry_at),
        }
        for window in result.windows
    ]


def append_usage(root, rows):
    """Append a batch under a lock on the shared usage ledger."""
    path = Path(root) / "outcomes" / "usage.jsonl"
    batch = "".join(json.dumps(row, allow_nan=False) + "\n" for row in rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.write(batch)
        handle.flush()


def format_usage(result):
    lines = []
    for window in result.windows:
        band = "unknown" if window.band == "UNKNOWN" else window.band
        reset = f", reset {_stamp(window.meter.resets)}" if window.meter else ""
        lines.append(f"{window.window} {band}  {window.detail}{reset}")
    lines.append(f"Usage verdict  {format_verdict(result)}")
    return lines


def format_verdict(result):
    verdict = result.verdict
    if result.retry_at:
        verdict += f", retry {_stamp(result.retry_at)} if usage stays here"
    if any(window.band == "UNKNOWN" for window in result.windows):
        verdict += " (warning: one or more windows could not be read)"
    return verdict


def recent_start_counts(root, *, now=None):
    """Count one aggregate verdict per start in the past 24 hours."""
    now = datetime.now(UTC) if now is None else now
    cutoff = now - timedelta(hours=24)
    counts = dict(allowed=0, refused=0, unknown=0)
    seen = set()
    try:
        with (Path(root) / "outcomes" / "usage.jsonl").open("rb") as ledger:
            for line in ledger:
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict) or row.get("event") != "start":
                        continue
                    attempt = row.get("attempt_id")
                    verdict = row.get("verdict")
                    if not isinstance(attempt, str) or not attempt or attempt in seen:
                        continue
                    timestamp = row.get("ts")
                    stamp = _iso_reset(timestamp) if isinstance(timestamp, str) else None
                except ValueError:
                    continue
                if stamp is None or not cutoff <= stamp <= now:
                    continue
                seen.add(attempt)
                if verdict == "ALLOW":
                    counts["allowed"] += 1
                elif verdict in REFUSAL_ORDER:
                    counts["refused"] += 1
                else:
                    counts["unknown"] += 1
    except FileNotFoundError:
        pass
    return counts


def main(argv=None, *, root=None, ledger_root_for_run=None):
    parser = argparse.ArgumentParser(
        prog="swarmctl" if ledger_root_for_run else None, description=__doc__
    )
    commands = parser.add_subparsers(dest="command", required=True)
    usage = commands.add_parser("usage", help="show current usage and the pace verdict")
    usage.add_argument("--harness")
    usage.add_argument("--model")
    usage.add_argument("--size", type=str.upper, choices=FIT, default="S")
    usage.add_argument("--run")
    usage.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.model and not args.harness:
        usage.error("--model requires --harness")
    if root is None:
        root = Path(os.environ.get("SWARM_SHARED_ROOT") or Path.home() / "agent-skills/_shared")
    ledger_root = (
        ledger_root_for_run(Path(args.run).expanduser().resolve())
        if args.run and ledger_root_for_run
        else root
    )
    config = read_config(root)
    if config.warning:
        print(f"Warning: {config.warning}", file=sys.stderr)
    groups = (
        [[(args.harness, args.model)]]
        if args.harness
        else [
            [("codex", None)],
            [("claude", "fable"), ("claude", None)],
            [("agy", "gemini"), ("agy", "claude")],
        ]
    )
    rows = []
    reports = []
    in_front = args.run is not None and _canonical_path(args.run) in config.front
    for targets in groups:
        windows = dict.fromkeys(
            window for harness, model in targets for window, _ in usage_windows(harness, model)
        )
        now, meters = _measure(tuple(windows), None, read_meters)
        for harness, model in targets:
            result = usage_start(
                harness, model, args.size, in_front, now, meters, lead_days=config.lead_days
            )
            rows.extend(usage_rows(result, harness, model, args.size, args.run))
            reports.extend(format_usage(result))
    try:
        append_usage(ledger_root, rows)
    except OSError:
        print("Warning: could not append the usage ledger", file=sys.stderr)
    if args.json:
        print(json.dumps(rows, allow_nan=False))
    else:
        try:
            counts = recent_start_counts(ledger_root)
            reports.append(
                "Starts in the last 24 h  {allowed} allowed / {refused} refused / "
                "{unknown} unknown (watch-only verdicts)".format(**counts)
            )
        except OSError:
            print("Warning: could not read start counts from the usage ledger", file=sys.stderr)
        print("\n".join(reports))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
