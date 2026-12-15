#!/usr/bin/python3
"""Stage the decision inbox's launchd job under _shared/desk. Run install.sh first."""

import argparse
import os
import plistlib
import pwd
import sys
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
LABEL = "com.swarm.desk"
MARKER = "__SWARM_HOME__"


def job_bytes(swarm_home):
    job = plistlib.loads((SOURCE / (LABEL + ".plist.template")).read_bytes())
    for key in ("WorkingDirectory", "StandardOutPath", "StandardErrorPath"):
        job[key] = job[key].replace(MARKER, str(swarm_home))
    job["ProgramArguments"] = [
        argument.replace(MARKER, str(swarm_home)) for argument in job["ProgramArguments"]
    ]
    job["EnvironmentVariables"]["SWARM_SHARED_ROOT"] = job["WorkingDirectory"]
    return plistlib.dumps(job)


def install_file(path, content, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as staged:
        staged_path = Path(staged.name)
        try:
            staged.write(content)
            staged.close()
            staged_path.chmod(mode)
            staged_path.replace(path)
        finally:
            staged_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="show destinations")
    parser.add_argument("--live", action="store_true", help="allow the live swarm home")
    args = parser.parse_args()
    default_home = Path.home() / "agent-skills"
    swarm_home = Path(os.environ.get("SWARM_HOME") or default_home)
    if not swarm_home.is_absolute():
        parser.error("SWARM_HOME must be absolute")
    try:
        swarm_home = swarm_home.resolve()
        job = swarm_home / "_shared/desk" / (LABEL + ".plist")
        live_homes = (
            default_home.resolve(),
            (Path(pwd.getpwuid(os.getuid()).pw_dir) / "agent-skills").resolve(),
        )
        if not args.live and any(
            path.resolve().is_relative_to(live)
            for live in live_homes
            for path in (swarm_home, job)
        ):
            print("install-desk: the live swarm home requires --live", file=sys.stderr)
            return 6
        content = job_bytes(swarm_home)
        if args.dry_run:
            print("Would install " + str(job))
            return 0
        if not (swarm_home / "_shared/bin/deskctl").is_file():
            print("install-desk: deskctl is not installed: run install.sh first", file=sys.stderr)
            return 6
        install_file(job, content, 0o644)
        print("Installed " + str(job))
    except (OSError, RuntimeError, ValueError) as error:
        print("install-desk: " + str(error), file=sys.stderr)
        return 6
    return 0


if __name__ == "__main__":
    sys.exit(main())
