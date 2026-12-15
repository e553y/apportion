#!/usr/bin/env python3
"""Check that the coordinator bundle prompt, protocol skills, and README carry the
one-call dispatch, purpose guard, latch-basis, and wake-notice wording, and do not
tell a coordinator to create-then-send.

Usage: python3 -I test_coordinator_bundle_text.py [workdir] [bundle_dir]"""
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BUNDLE = ROOT / "coordinator"


def run(bundle_dir, workdir):
    bundle = Path(bundle_dir).resolve()
    if not (bundle / "config.yaml").is_file():
        print("SKIPPED: coordinator bundle not present at %s" % bundle)
        return 77
    work = Path(workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    cfg = (bundle / "config.yaml").read_text(encoding="utf-8")
    prompt = cfg.split("prompt: |", 1)[1].split("\nasync:", 1)[0]
    proto = (bundle / "skills/swarm-protocol/SKILL.md").read_text(encoding="utf-8")
    lts = (bundle / "skills/long-task-swarm/SKILL.md").read_text(encoding="utf-8")
    readme = (bundle / "README.md").read_text(encoding="utf-8")
    flat = lambda t: re.sub(r"\s+", " ", t)
    results = []

    def check(name, cond):
        results.append({"check": name, "pass": bool(cond)})
        print(("PASS " if cond else "FAIL ") + name)

    P, S, L, R = flat(prompt), flat(proto), flat(lts), flat(readme)
    check("prompt: dispatch is ONE sys_session_create call with message=<briefing pointer>",
          "Dispatch with ONE call" in P and 'message="Read and follow' in P)
    check("prompt: no create-then-send instruction remains",
          "then send the rendered briefing" not in P and "Do not follow it with a sys_session_send" in P)
    check("prompt: sys_session_send needs args={input, purpose} with the 4 allowed purposes",
          '"purpose": "implement|review|explore|search"' in P and "is DENIED" in P)
    check("prompt: --choice-basis latch with --requested-by-user",
          "--choice-basis latch --requested-by-user" in P)
    check("prompt: wake-notice one-line reply",
          "[System: sub-agent … finished]" in P and "one-line reply" in P)
    check("protocol skill: one-call create with message, purpose on later sends",
          "message=" in S and '"purpose": "implement|review|explore|search"' in S and "do not add a sys_session_send" in S)
    check("protocol skill: wake notice one-line reply", "one-line reply" in S)
    check("protocol skill: latch basis", "--choice-basis latch --requested-by-user" in S)
    check("long-task-swarm: message pointer + purpose + latch basis",
          "whose `message` points at the rendered briefing" in L and "args.purpose" in L and "--choice-basis latch" in L)
    check("README: no stale 'omnigent server --agent' re-registration advice",
          "omnigent server --agent" not in R)
    check("README: dispatch step describes the one-call create",
          "ONE `sys_session_create` call" in R and "args.purpose" in R)
    check("README: probe runs use swarmctl run scratch", "swarmctl run scratch" in R)
    loop = (ROOT / "skills/swarm-loop/PROTOCOL.md").read_text(encoding="utf-8")
    wakes = [re.findall(r"(?ms)^## External wakes$.*?(?=^## |\Z)", t) for t in (proto, loop)]
    check("External wakes: same text in swarm-protocol and swarm-loop/PROTOCOL.md",
          len(wakes[0]) == 1 and wakes[0] == wakes[1])
    check("no bundle file references gpt-5.6",
          not any("gpt-5.6" in p.read_text(encoding="utf-8") for p in bundle.rglob("*") if p.is_file()))
    (work / "bundle-text-results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    fails = [r for r in results if not r["pass"]]
    print("\n%d checks, %d failed" % (len(results), len(fails)))
    return 1 if fails else 0


def main():
    bundle = Path(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_BUNDLE
    if len(sys.argv) > 1:
        return run(bundle, Path(sys.argv[1]))
    with tempfile.TemporaryDirectory(prefix="swarmctl-bundle-text-") as td:
        return run(bundle, Path(td))


if __name__ == "__main__":
    sys.exit(main())
