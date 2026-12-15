#!/usr/bin/env python3
"""Check the kb_review.py user-origin verification gate.
Never launches a model: SWARM_REVIEW_MODELS is an invalid id, so any launch
attempt fails loudly.

Usage: python3 -I test_kb_review_user_origin.py [workdir]"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CTL = Path(os.environ.get("SWARMCTL_TEST_BIN") or (ROOT / "skills/_shared/bin/swarmctl"))
KB_REVIEW = Path(os.environ.get("SWARM_KB_REVIEW_BIN") or (ROOT / "skills/_governance/bin/kb_review.py"))
LATCH = ROOT / "skills/_shared/model-latch.json"
AUTHORITY = ROOT / "skills/_governance/authority.json"

LEGACY_CTL_STUB = """#!%(py)s
import json, os, subprocess, sys
from pathlib import Path

REAL = %(real)r
args = sys.argv[1:]
if args[:2] == ["kb", "propose"]:
    # Legacy swarmctl accepted --origin user without --session and did not stamp verification.
    gov = Path(os.environ["SWARM_GOV_ROOT"])
    inbox = gov / "swarm-knowledge" / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    quote = args[args.index("--quote") + 1] if "--quote" in args else ""
    lesson = args[args.index("--lesson") + 1] if "--lesson" in args else "x."
    rec = {
        "id": "P-legacy-user-1",
        "ts": "2026-11-12T00:00:00Z",
        "kind": "lesson",
        "lesson": lesson,
        "scope": "s",
        "evidence": "e",
        "origin": {"kind": "user", "quote": quote},
    }
    with (inbox / "legacy.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\\n")
    print("PROPOSED P-legacy-user-1")
    sys.exit(0)
p = subprocess.run([sys.executable, REAL] + args, capture_output=True, text=True)
if args[:2] == ["kb", "review-prepare"] and p.returncode == 0:
    gov = Path(os.environ["SWARM_GOV_ROOT"])
    for word in p.stdout.split():
        if word.startswith("REVIEW_ID="):
            rid = word.split("=", 1)[1]
            inp = gov / "swarm-knowledge" / "reviews" / rid / "input.json"
            data = json.loads(inp.read_text(encoding="utf-8"))
            for prop in data.get("proposals", []):
                (prop.get("origin") or {}).pop("verification", None)
            inp.write_text(json.dumps(data, indent=1), encoding="utf-8")
sys.stdout.write(p.stdout)
sys.stderr.write(p.stderr)
sys.exit(p.returncode)
"""


def run_suite(work):
    work = Path(work).resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    legacy_ctl = work / "legacy_swarmctl.py"
    legacy_ctl.write_text(LEGACY_CTL_STUB % {"py": sys.executable, "real": str(CTL.resolve())}, encoding="utf-8")
    legacy_ctl.chmod(0o755)
    results = {}

    def roots(name, ctl_path):
        r = work / name
        (r / "_shared").mkdir(parents=True)
        (r / "_governance" / "bin").mkdir(parents=True)
        (r / "run").mkdir()
        shutil.copy(LATCH, r / "_shared" / "model-latch.json")
        shutil.copy(AUTHORITY, r / "_governance" / "authority.json")
        shutil.copy(KB_REVIEW, r / "_governance" / "bin" / "kb_review.py")
        (r / "_governance" / "REVIEWER.md").write_text("fixture reviewer instructions {{REVIEW_DIR}}\n", encoding="utf-8")
        db = r / "chat.db"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE conversation_items (workspace_id INTEGER, conversation_id BLOB, position INTEGER, created_at INTEGER, type INTEGER, data TEXT)")
        con.execute("INSERT INTO conversation_items VALUES (0,?,1,1,1,?)",
                    (bytes.fromhex("ab" * 16), json.dumps({"role": "user", "user_authored": True,
                                                           "content": [{"type": "text", "text": "Keep sol latch please"}]})))
        con.commit()
        con.close()
        env = {k: v for k, v in os.environ.items() if not k.startswith("SWARM_")}
        env.update(
            SWARM_SHARED_ROOT=str(r / "_shared"),
            SWARM_GOV_ROOT=str(r / "_governance"),
            SWARM_REVIEW_CTL=str(ctl_path),
            SWARM_CHAT_DB=str(db),
            SWARM_REVIEW_MODELS="invalid-model-would-fail-if-launched",
            SWARM_REVIEW_TIMEOUT="5",
        )
        return r, env

    def run_cmd(cmd, env):
        return subprocess.run([sys.executable] + [str(c) for c in cmd], env=env, capture_output=True, text=True, timeout=60)

    # 1. Legacy swarmctl (no verification stamping) + a user-origin proposal -> driver refuses (exit 9), launches nothing
    r, env = roots("legacy", legacy_ctl)
    p = run_cmd([legacy_ctl, "kb", "propose", "--run", r / "run", "--origin", "user",
                 "--quote", "Keep sol latch", "--lesson", "x.", "--scope", "s", "--evidence", "e"], env)
    assert p.returncode == 0, p.stderr
    d = run_cmd([r / "_governance" / "bin" / "kb_review.py"], env)
    log = (r / "_governance" / "swarm-knowledge" / "review.log").read_text(encoding="utf-8")
    results["legacy_ctl_user_claim_refused_exit_9"] = d.returncode == 9 and "did not verify user-origin" in log
    results["legacy_ctl_no_model_prompt_written"] = not list((r / "_governance" / "swarm-knowledge" / "reviews").glob("*/prompt-*"))

    # 2. Current swarmctl: one verified + one paraphrase -> log names the unverified one; review proceeds to (failing) launch
    r, env = roots("current", CTL)
    ids = []
    for q in ("Keep sol latch", "the user wants all sol models kept forever"):
        p = run_cmd([CTL, "kb", "propose", "--run", r / "run", "--origin", "user", "--session", "ab" * 16,
                     "--coordinator", "claude-opus-5-5", "--quote", q,
                     "--lesson", "x.", "--scope", "s", "--evidence", "e"], env)
        assert p.returncode == 0, p.stderr
        ids.append([w for w in p.stdout.split() if w.startswith("P-")][0])
    d = run_cmd([r / "_governance" / "bin" / "kb_review.py"], env)
    log = (r / "_governance" / "swarm-knowledge" / "review.log").read_text(encoding="utf-8")
    line = [l for l in log.splitlines() if "NOT found verbatim" in l]
    results["current_ctl_logs_only_unverified_claim"] = len(line) == 1 and ids[1] in line[0] and ids[0] not in line[0]
    inp = json.loads(next((r / "_governance" / "swarm-knowledge" / "reviews").glob("*/input.json")).read_text(encoding="utf-8"))
    auth = {p["id"]: p["authority"] for p in inp["proposals"]}
    results["reviewer_bundle_authority_verified_100_unverified_50"] = auth == {ids[0]: 100, ids[1]: 50}
    results["review_not_applied_without_valid_reviewer"] = d.returncode == 1 and not list((r / "_governance" / "swarm-knowledge" / "reviews").glob("*/APPLIED"))

    (work / "results.json").write_text(json.dumps(results, indent=1) + "\n", encoding="utf-8")
    for k, ok in results.items():
        print(("PASS " if ok else "FAIL ") + k)
    fails = [k for k, ok in results.items() if not ok]
    print("\n%d checks, %d failed" % (len(results), len(fails)))
    return 0 if not fails else 1


def main():
    if len(sys.argv) > 1:
        return run_suite(Path(sys.argv[1]))
    with tempfile.TemporaryDirectory(prefix="swarmctl-kb-origin-") as td:
        return run_suite(Path(td))


if __name__ == "__main__":
    sys.exit(main())
