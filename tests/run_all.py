#!/usr/bin/env python3
"""Run every test suite under tests/ in an isolated scratch environment.

Each suite gets a fresh empty HOME, scratch SWARM_SHARED_ROOT and
SWARM_GOV_ROOT, and a clean environment so nothing reaches a live server or
host state. Suites whose optional host dependencies (Omnigent, macOS launchd/
plutil, Node.js, Chrome) are absent are reported as SKIPPED with the reason,
never as passed.

Usage:
    python3 -I tests/run_all.py [relative_suite_path ...]
"""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))  # -I leaves the script folder out
from omnigent_bin import find_omnigent  # noqa: E402

REPO_ROOT = TESTS_DIR.parent
DEFAULT_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
CHROME_DEFAULT = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _clean_path():
    py_dir = str(Path(sys.executable).resolve().parent)
    parts = [py_dir] + [p for p in DEFAULT_PATH.split(os.pathsep) if p != py_dir]
    return os.pathsep.join(parts)


def _has_omnigent_pkg():
    return importlib.util.find_spec("omnigent") is not None


def _check_desk_e2e(path_str):
    if not find_omnigent():
        return "omnigent CLI not found (OMNIGENT_BIN, PATH, ~/.local/bin)"
    if not shutil.which("node", path=path_str):
        return "node not on PATH"
    chrome = Path(os.environ.get("DESK_TEST_CHROME") or str(CHROME_DEFAULT))
    if not chrome.is_file():
        return "Chrome executable not found"
    return None


def _check_macos_plutil(_path_str):
    if sys.platform != "darwin":
        return "requires macOS (darwin)"
    if not Path("/usr/bin/plutil").is_file():
        return "/usr/bin/plutil not found"
    return None


def _check_macos_launchd(_path_str):
    if sys.platform != "darwin":
        return "requires macOS launchd (darwin)"
    return None


def _check_omnigent_pkg(_path_str):
    if not _has_omnigent_pkg():
        return "omnigent package not installed"
    return None


# Optional pre-flight dependency checks by path relative to tests/.
# Unknown suites are discovered and run automatically with no table entry needed.
REQUIREMENTS = {
    "swarmctl/test_cel_guard.py": _check_omnigent_pkg,
    "swarmctl/test_cel_guard_malformed.py": _check_omnigent_pkg,
    "desk/test_desk_e2e.py": _check_desk_e2e,
    "desk/test_desk_install.py": _check_macos_plutil,
    "restart/test_restart_chunk3.py": _check_macos_launchd,
}


def discover_suites(filters):
    all_suites = sorted(
        p for p in TESTS_DIR.rglob("test_*.py")
        if p.is_file() and not any(part.startswith(".") or part == "__pycache__" for part in p.relative_to(TESTS_DIR).parts)
    )
    if not filters:
        return all_suites
    want = [f.rstrip("/") for f in filters]
    selected = []
    for p in all_suites:
        rel = p.relative_to(TESTS_DIR).as_posix()
        if any(rel == w or rel.startswith(w + "/") or p.name == w for w in want):
            selected.append(p)
    return selected


def _skip_reason_from_output(output):
    for line in output.splitlines():
        if line.startswith("SKIPPED:"):
            return line.split(":", 1)[1].strip() or "skipped by suite"
    return "skipped by suite"


def _unittest_summary(output):
    ran_m = re.search(r"Ran (\d+) tests? in", output)
    skip_m = re.search(r"OK \(skipped=(\d+)\)", output)
    if ran_m and skip_m:
        ran = int(ran_m.group(1))
        skipped = int(skip_m.group(1))
        if ran > 0 and skipped == ran:
            return ("SKIPPED", "all %d unittest cases skipped" % ran)
        return ("PASS", "%d passed, %d skipped" % (ran - skipped, skipped))
    counts = re.findall(r"^(?:RESULT )?(\d+) (?:checks|cases|passed), (\d+) failed", output, re.M)
    failed = sum(int(f) for _, f in counts)
    total = sum(int(n) for n, _ in counts) or (int(ran_m.group(1)) if ran_m else 0)
    if failed:
        return ("FAIL", "%d failed, exit 0" % failed)
    if not total:
        return ("FAIL", "no checks reported")
    return ("PASS", "%d checks" % total)


def run_suite(suite_path, path_str):
    rel = suite_path.relative_to(TESTS_DIR).as_posix()
    req = REQUIREMENTS.get(rel)
    if req is not None:
        reason = req(path_str)
        if reason:
            return ("SKIPPED", reason, 0.0, "")

    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="apportion-suite-") as td:
        tmp = Path(td).resolve()
        home = tmp / "home"
        shared = tmp / "shared"
        gov = tmp / "gov"
        tmpdir = tmp / "tmp"
        for d in (home, shared, gov, tmpdir):
            d.mkdir(parents=True)
        env = {
            "PATH": path_str,
            "HOME": str(home),
            "TMPDIR": str(tmpdir),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "SWARM_SHARED_ROOT": str(shared),
            "SWARM_GOV_ROOT": str(gov),
            "DESK_API": "http://127.0.0.1:1",
        }
        for passthrough in ("SWARMCTL_TEST_BIN", "RESTARTCTL_TEST_BIN", "SWARM_KB_REVIEW_BIN",
                            "DESK_TEST_CHROME", "OMNIGENT_VENV_PYTHON"):
            if os.environ.get(passthrough):
                env[passthrough] = os.environ[passthrough]
        # Suites in subdirectories (e.g. desk) may import sibling helpers from their own dir.
        env["PYTHONPATH"] = str(suite_path.parent)
        # The suite's HOME is scratch: hand it the CLI found with the caller's.
        if find_omnigent():
            env["OMNIGENT_BIN"] = os.path.abspath(find_omnigent())
        proc = subprocess.run(
            [sys.executable, "-B", str(suite_path)],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        elapsed = time.monotonic() - t0
        combined = proc.stdout + (("\n" + proc.stderr) if proc.stderr else "")
        if proc.returncode == 77:
            return ("SKIPPED", _skip_reason_from_output(combined), elapsed, combined)
        if proc.returncode != 0:
            return ("FAIL", "exit %d" % proc.returncode, elapsed, combined)
        status, detail = _unittest_summary(combined)
        return (status, detail, elapsed, combined)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    suites = discover_suites(args)
    if not suites:
        print("FAIL     no test suites found under %s" % TESTS_DIR)
        return 1
    path_str = _clean_path()
    passed = failed = skipped = 0
    t_start = time.monotonic()
    for suite in suites:
        rel = suite.relative_to(TESTS_DIR).as_posix()
        status, detail, elapsed, output = run_suite(suite, path_str)
        if status == "PASS":
            passed += 1
            print("PASS     %-44s (%s, %.1fs)" % (rel, detail, elapsed), flush=True)
        elif status == "SKIPPED":
            skipped += 1
            print("SKIPPED  %-44s (%s)" % (rel, detail), flush=True)
        else:
            failed += 1
            print("FAIL     %-44s (%s, %.1fs)" % (rel, detail, elapsed), flush=True)
            lines = output.splitlines()
            if any("Traceback" in l for l in lines):
                tail = lines[-20:]
            else:
                fail_lines = [l for l in lines if l.startswith(("FAIL ", "AssertionError", "ERROR:"))]
                tail = fail_lines[:15] if fail_lines else lines[-20:]
            for line in tail:
                print("         " + line, flush=True)
    total_time = time.monotonic() - t_start
    print("\nSummary: %d passed, %d skipped, %d failed (%.1fs)" % (passed, skipped, failed, total_time))
    if failed:
        return 1
    if passed == 0:
        print("FAIL: zero suites passed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
