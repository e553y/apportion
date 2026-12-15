#!/usr/bin/env python3
"""install.sh into a scratch HOME: --check, the two skill links, and the installed swarmctl."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name)
    if not cond and detail:
        print(detail)


def main():
    with tempfile.TemporaryDirectory(prefix="apportion-install-") as td:
        base = Path(td).resolve()
        home = base / "home"
        (home / ".claude").mkdir(parents=True)
        dest = home / "agent-skills"
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(home),
            "SWARM_HOME": str(dest),
            "SWARM_SHARED_ROOT": str(dest / "_shared"),
            "SWARM_GOV_ROOT": str(dest / "_governance"),
            "DESK_API": "http://127.0.0.1:1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

        def run(*argv):
            return subprocess.run(
                [str(a) for a in argv], env=env, cwd=str(base), capture_output=True, text=True, timeout=60
            )

        done = run(ROOT / "install.sh")
        check("install.sh succeeds", done.returncode == 0, done.stdout + done.stderr)
        done = run(ROOT / "install.sh", "--check")
        check("--check is clean after install", done.returncode == 0, done.stdout + done.stderr)

        bare = base / "bare"
        bare.mkdir()
        done = subprocess.run(
            [str(ROOT / "install.sh")],
            env=dict(env, HOME=str(bare), SWARM_HOME=str(bare / "agent-skills")),
            cwd=str(base), capture_output=True, text=True, timeout=60,
        )
        check(
            "without ~/.claude it says the skills were not linked",
            done.returncode == 0 and "not linked" in done.stdout and not (bare / ".claude").exists(),
            done.stdout + done.stderr,
        )

        for name in ("swarm-loop", "long-task-swarm"):
            link = home / ".claude/skills" / name
            check(
                "skill link " + name,
                link.is_symlink() and os.readlink(link) == str(dest / name) and (link / "SKILL.md").is_file(),
            )

        tool = dest / "_shared/bin/swarmctl"
        with tool.open("a") as handle:
            handle.write("# local change\n")
        done = run(ROOT / "install.sh", "--check")
        check(
            "--check catches a changed file",
            done.returncode == 1 and "differs  " + str(tool) in done.stdout,
            done.stdout + done.stderr,
        )
        done = run(ROOT / "install.sh")
        check("a second run repairs it", done.returncode == 0 and run(ROOT / "install.sh", "--check").returncode == 0)

        run_dir = base / "run"
        run_dir.mkdir()
        (run_dir / "GOAL.md").write_text("# GOAL\nscratch\n")
        (run_dir / "todo.md").write_text("# TODO\n\n## [ ] A1 - scratch item\nrole: implementation\nsize: S\n")
        done = run(sys.executable, "-I", tool, "run", "scratch", "--run", run_dir)
        check("installed swarmctl starts a scratch run", done.returncode == 0, done.stdout + done.stderr)
        done = run(sys.executable, "-I", tool, "state-pack", "--run", run_dir)
        check(
            "installed state pack holds the core protocol",
            done.returncode == 0 and "## 0. Core protocol" in done.stdout,
            done.stderr,
        )

    print("\n%d checks, %d failed" % (len(results), results.count(False)))
    return 1 if results.count(False) else 0


if __name__ == "__main__":
    sys.exit(main())
