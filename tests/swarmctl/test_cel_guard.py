#!/usr/bin/env python3
"""Evaluate the rendered model-latch CEL guard using Omnigent's cel_policy factory
(no server involved). Skips cleanly (exit 77) when the omnigent package is absent.

Usage: python3 -I test_cel_guard.py [guard.cel] [out.json]"""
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
    policy = cel_policy(expression=expr, reason="model-guard")

    def call(args, name="sys_session_create", typ="tool_call"):
        return policy({"type": typ, "target": name, "data": {"name": name, "arguments": args},
                       "context": {}, "session_state": {}})

    cases = [
        ("older terra denied", {"agent_id": "ag_x", "model": "gpt-5.6-terra"}, "DENY"),
        ("old sonnet denied", {"agent_id": "ag_x", "model": "claude-sonnet-5"}, "DENY"),
        ("old haiku denied", {"agent_id": "ag_x", "model": "claude-haiku-4-5"}, "DENY"),
        ("new sonnet allowed", {"agent_id": "ag_x", "model": "claude-sonnet-5-5"}, "ALLOW"),
        ("new haiku allowed", {"agent_id": "ag_x", "model": "claude-haiku-5-5"}, "ALLOW"),
        ("new terra allowed", {"agent_id": "ag_x", "model": "gpt-6.1-terra"}, "ALLOW"),
        ("astra allowed", {"agent_id": "ag_x", "model": "gpt-6-astra"}, "ALLOW"),
        ("luna 6 allowed", {"agent_id": "ag_x", "model": "gpt-6-luna"}, "ALLOW"),
        ("luna 5.6 denied", {"agent_id": "ag_x", "model": "gpt-5.6-luna"}, "DENY"),
        ("luna 5.6 effort suffix denied", {"agent_id": "ag_x", "model": "gpt-5.6-luna-high"}, "DENY"),
        ("provider-prefixed sol 5.6 denied", {"agent_id": "ag_x", "model": "openai/gpt-5.6-sol"}, "DENY"),
        ("upper-case luna 5.6 denied", {"agent_id": "ag_x", "model": "GPT-5.6-Luna"}, "DENY"),
        ("sol 6.1 allowed", {"agent_id": "ag_x", "model": "gpt-6.1-sol"}, "ALLOW"),
        ("sol 6 denied (latched)", {"agent_id": "ag_x", "model": "gpt-6-sol"}, "DENY"),
        ("opus 5 denied", {"agent_id": "ag_x", "model": "claude-opus-5"}, "DENY"),
        ("opus 4-8 denied", {"agent_id": "ag_x", "model": "claude-opus-4-8"}, "DENY"),
        ("opus 5-2 denied", {"agent_id": "ag_x", "model": "claude-opus-5-2"}, "DENY"),
        ("opus 5-5 allowed", {"agent_id": "ag_x", "model": "claude-opus-5-5"}, "ALLOW"),
        ("opus 5-5[1m] allowed", {"agent_id": "ag_x", "model": "claude-opus-5-5[1m]"}, "ALLOW"),
        ("fable allowed", {"agent_id": "ag_x", "model": "claude-fable-5-2"}, "ALLOW"),
        ("null model with agent_id denied", {"agent_id": "ag_x", "title": "t"}, "DENY"),
        ("empty model with agent_id denied", {"agent_id": "ag_x", "model": ""}, "DENY"),
        ("config_path mode without model allowed", {"config_path": "coordinator/workers/deepseek-flash"}, "ALLOW"),
        ("config_path mode with latched model denied", {"config_path": "x", "model": "gpt-5.6-luna"}, "DENY"),
    ]
    out, fails = [], 0
    for name, args, want in cases:
        r = call(args)
        got = (r or {}).get("result", "ABSTAIN(None)")
        ok = got == want
        fails += not ok
        out.append({"case": name, "want": want, "got": got, "reason": (r or {}).get("reason"), "pass": ok})
        print(("PASS " if ok else "FAIL ") + name + " -> " + got)
    for name, ev in [("other tool ignored", call({"command": "echo gpt-5.6-luna"}, name="sys_os_shell")),
                     ("non tool_call ignored", call({}, typ="llm_response"))]:
        got = (ev or {}).get("result", "ABSTAIN(None)")
        ok = got == "ALLOW"
        fails += not ok
        out.append({"case": name, "want": "ALLOW", "got": got, "pass": ok})
        print(("PASS " if ok else "FAIL ") + name + " -> " + got)
    if out_path is not None:
        Path(out_path).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print("%d cases, %d failed" % (len(out), fails))
    return 1 if fails else 0


def main():
    if len(sys.argv) > 1:
        expr = Path(sys.argv[1]).read_text(encoding="utf-8")
        out_path = Path(sys.argv[2]) if len(sys.argv) > 2 else None
        return run(expr, out_path)
    with tempfile.TemporaryDirectory(prefix="swarmctl-cel-") as td:
        expr = render_guard(Path(td))
        return run(expr, Path(td) / "cel-guard-results.json")


if __name__ == "__main__":
    sys.exit(main())
