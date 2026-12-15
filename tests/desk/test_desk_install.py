#!/usr/bin/env python3
"""Exercise the desk installer on macOS with a temporary home."""

import plistlib
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "skills"
INSTALLER = ROOT / "install-desk.py"
PYTHON = "/usr/bin/python3"
LABEL = "com.swarm.desk"


class DeskInstall(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name).resolve()
        self.swarm = self.home / "scratch & desk"
        self.shared = self.swarm / "_shared"
        self.job = self.shared / "desk" / (LABEL + ".plist")
        self.env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}

    def install(self, *options, swarm=None):
        env = self.env.copy()
        if swarm is not None:
            env["SWARM_HOME"] = str(swarm)
        return subprocess.run(
            [PYTHON, "-I", INSTALLER, *options],
            env=env,
            text=True,
            capture_output=True,
            timeout=10,
        )

    def install_files(self):
        """install.sh puts deskctl in place; install-desk.py only writes the job."""
        env = {**self.env, "SWARM_HOME": str(self.swarm)}
        self.require_success(
            subprocess.run([ROOT / "install.sh"], env=env, text=True, capture_output=True, timeout=30)
        )

    def require_success(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_dry_run(self):
        result = self.install("--dry-run", swarm=self.swarm)
        self.require_success(result)
        self.assertEqual(result.stdout.splitlines(), ["Would install " + str(self.job)])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_install_and_lint(self):
        self.install_files()
        self.require_success(self.install(swarm=self.swarm))
        for name, mode in (("deskctl", 0o755), ("swarm_cards.py", 0o644)):
            with self.subTest(file=name):
                path = self.shared / "bin" / name
                self.assertEqual(path.read_bytes(), (SOURCE / "_shared/bin" / name).read_bytes())
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
        self.assertFalse((self.home / "Library").exists())
        lint = subprocess.run(
            ["/usr/bin/plutil", "-lint", self.job], capture_output=True, text=True, timeout=10
        )
        self.require_success(lint)
        print(lint.stdout.strip())

        job = plistlib.loads(self.job.read_bytes())
        self.assertEqual(job["Label"], LABEL)
        self.assertIs(job["KeepAlive"], True)
        self.assertEqual(job["WorkingDirectory"], str(self.shared))
        self.assertEqual(job["EnvironmentVariables"]["SWARM_SHARED_ROOT"], str(self.shared))
        self.assertEqual(job["StandardOutPath"], str(self.job.parent / "launchd.out"))
        self.assertEqual(job["StandardErrorPath"], str(self.job.parent / "launchd.err"))
        argv = job["ProgramArguments"]
        self.assertEqual(argv, [PYTHON, "-I", str(self.shared / "bin/deskctl"), "run"])

        # Exercise the installed CLI and sibling import without contacting a server.
        env = {**self.env, **job["EnvironmentVariables"], "DESK_API": "http://127.0.0.1:6791"}
        result = subprocess.run(
            [*argv[:-1], "status"],
            cwd=job["WorkingDirectory"],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.require_success(result)

    def test_reinstall_preserves_state(self):
        self.install_files()
        self.require_success(self.install(swarm=self.swarm))
        counters = self.job.parent / "counters.json"
        counters.write_text('{"n": 1}\n', encoding="utf-8")
        self.require_success(self.install(swarm=self.swarm))
        self.assertEqual(counters.read_text(encoding="utf-8"), '{"n": 1}\n')

    def test_deskctl_absent_writes_nothing(self):
        result = self.install(swarm=self.swarm)
        self.assertEqual(result.returncode, 6)
        self.assertIn("run install.sh first", result.stderr)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_default_home_requires_live_flag(self):
        self.assertNotEqual(self.swarm, self.home / "agent-skills")
        result = self.install()
        self.assertEqual(result.returncode, 6)
        self.assertIn("live swarm home requires --live", result.stderr)
        self.require_success(self.install("--dry-run", "--live"))
        self.assertEqual(list(self.home.iterdir()), [])

    def test_alias_of_default_home_requires_live_flag(self):
        self.swarm.symlink_to(self.home / "agent-skills")
        self.assertNotEqual(self.swarm, self.swarm.resolve())
        result = self.install(swarm=self.swarm)
        self.assertEqual(result.returncode, 6)
        self.assertIn("live swarm home requires --live", result.stderr)
        self.assertFalse((self.home / "agent-skills").exists())

    def test_deskctl_has_no_host_path(self):
        self.assertNotIn("/Users/", (SOURCE / "_shared/bin/deskctl").read_text(encoding="utf-8"))


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(DeskInstall)
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
    failed = len(result.failures) + len(result.errors)
    print(f"RESULT {result.testsRun - failed} passed, {failed} failed")
    sys.exit(not result.wasSuccessful())
