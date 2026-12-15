#!/usr/bin/env python3
"""Fail-closed malformed model argument checks against Omnigent's CEL guard
implementation. Skips cleanly (exit 77) when the omnigent package is absent.

Usage: python3 -I test_cel_guard_malformed.py [guard.cel] [out.json]"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CTL = Path(os.environ.get("SWARMCTL_TEST_BIN") or (ROOT / "skills/_shared/bin/swarmctl"))
LATCH = ROOT / "skills/_shared/model-latch.json"

try:
    from omnigent.policies.builtins.cel import cel_policy
except ImportError:
    print("SKIPPED: omnigent package is not installed in %s" % sys.executable)
    sys.exit(77)


def render_guard(workdir):
    shared = workdir / "_shared"
    gov = workdir / "_gov"
    shared.mkdir(parents=True, exist_ok=True)
    gov.mkdir(parents=True, exist_ok=True)
    shutil.copy(LATCH, shared / "model-latch.json")
    env = {k: v for k, v in os.environ.items() if not k.startswith("SWARM_")}
    env.update(SWARM_SHARED_ROOT=str(shared), SWARM_GOV_ROOT=str(gov))
    p = subprocess.run([sys.executable, str(CTL), "guard", "render"], env=env, capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError("guard render failed (%d): %s %s" % (p.returncode, p.stdout, p.stderr))
    return p.stdout


def run(expr, out_path=None):
    p = cel_policy(expression=expr, reason="model-guard")
    results = []
    for name, model in [("JSON null", None), ("integer", 9), ("boolean", True),
                        ("list", []), ("map", {}), ("whitespace", " \t\r\n")]:
        event = {
            "type": "tool_call",
            "target": "sys_session_create",
            "data": {"name": "sys_session_create", "arguments": {"agent_id": "ag_fixture", "model": model}},
            "context": {},
            "session_state": {},
        }
        result = p(event) or {}
        ok = result.get("result") == "DENY"
        results.append({"case": name, "got": result.get("result"), "pass": ok})
        print(("PASS " if ok else "FAIL ") + name)
    if out_path is not None:
        Path(out_path).write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    fails = [r for r in results if not r["pass"]]
    print("%d cases, %d failed" % (len(results), len(fails)))
    return 1 if fails else 0


def main():
    if len(sys.argv) > 1:
        expr = Path(sys.argv[1]).read_text(encoding="utf-8")
        out_path = Path(sys.argv[2]) if len(sys.argv) > 2 else None
        return run(expr, out_path)
    with tempfile.TemporaryDirectory(prefix="swarmctl-cel-malformed-") as td:
        expr = render_guard(Path(td))
        return run(expr, Path(td) / "malformed-results.json")


if __name__ == "__main__":
    sys.exit(main())
