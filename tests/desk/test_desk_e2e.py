#!/usr/bin/env python3
"""Run the real decision desk against a temporary Omnigent server on port 6791."""

import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from omnigent_bin import find_omnigent
from test_desk_loop import (
    BIN,
    D10,
    D10_VERDICT,
    D60,
    D60_VERDICT,
    HERE,
    approve_d60,
    execute,
    hashes,
    load_desk,
    output_files,
    register,
    run_tests,
    scratch_env,
    stop_process,
    wait_for,
    write_card,
)

API = "http://127.0.0.1:6791"
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def request(path, value=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    headers = {"Content-Type": "application/json"}
    body = json.dumps(value).encode() if value is not None else None
    with opener.open(urllib.request.Request(API + path, body, headers), timeout=5) as reply:
        return json.load(reply)


def resolve(session, eid, verdict):
    return request(f"/v1/sessions/{session}/elicitations/{eid}/resolve", verdict)


class RealDeskTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="desk-e2e-")
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name).resolve()
        self.root = self.home / "shared"
        self.env = scratch_env(self.root, API)
        assert API == "http://127.0.0.1:6791"
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 6791))

        self.artifacts = Path(os.environ.get("DESK_TEST_ARTIFACTS", self.home))
        self.artifacts.mkdir(parents=True, exist_ok=True)
        self.bin = find_omnigent()
        self.assertTrue(self.bin, "Omnigent needed: OMNIGENT_BIN, PATH or ~/.local/bin")
        self.agent = self.home / "agent"
        self.agent.mkdir()
        (self.agent / "config.yaml").write_text(
            "spec_version: 1\nname: swarm\nexecutor:\n  type: omnigent\n"
            "  config:\n    harness: codex-native\n",
            encoding="utf-8",
        )
        self.run_a = self.home / "alpha"
        self.run_b = self.home / "bravo"
        register(self.root, self.run_a)
        register(self.root, self.run_b)
        self.path60 = write_card(self.run_a, "D60", D60)
        self.path10 = write_card(self.run_b, "D10", D10)
        self.desk_module = load_desk(BIN / "deskctl")
        self.before = hashes(self.home)
        self.addCleanup(lambda: self.assertEqual(hashes(self.home), self.before))
        self.server = self.start_server()

    def start_server(self):
        data = self.home / "server-data"
        config = self.home / "server-config"
        server_home = self.home / "server-home"  # never the caller's own HOME
        server_home.mkdir(exist_ok=True)
        data.mkdir(exist_ok=True)
        config.mkdir(exist_ok=True)
        log_name = f"{self._testMethodName}-server.log"
        with (self.artifacts / log_name).open("a") as log:
            process = subprocess.Popen(
                [
                    "/usr/bin/env",
                    "-i",
                    "HOME=" + str(server_home),
                    "PATH=/usr/bin:/bin:" + os.path.dirname(os.path.abspath(self.bin)),
                    "OMNIGENT_DATA_DIR=" + str(data),
                    "OMNIGENT_CONFIG_HOME=" + str(config),
                    self.bin,
                    "server",
                    "--port",
                    "6791",
                    "--database-uri",
                    "sqlite:///" + str(data / "chat.db"),
                    "--artifact-location",
                    str(data / "artifacts"),
                    "--no-open",
                    "--agent",
                    str(self.agent),
                ],
                stdout=log,
                stderr=log,
            )
        self.addCleanup(stop_process, process)

        def ready():
            self.assertIsNone(process.poll(), f"Omnigent exited. See {log_name}")
            with contextlib.suppress(OSError):
                return any(row["name"] == "swarm" for row in request("/v1/agents")["data"])
            return False

        wait_for(ready, timeout=15)
        print(f"Scratch server pid={process.pid} ready on {API}", flush=True)
        return process

    def start_desk(self):
        with (self.artifacts / f"{self._testMethodName}-desk.log").open("a") as log:
            process = subprocess.Popen(
                [sys.executable, "-I", str(BIN / "deskctl"), "run"],
                env=self.env,
                stdout=log,
                stderr=log,
            )
        self.addCleanup(stop_process, process)
        return process

    def sessions(self):
        return {
            row["labels"]["swarm.desk"]: row
            for row in request("/v1/sessions?agent_name=swarm&kind=any&limit=1000")["data"]
            if "swarm.desk" in (row.get("labels") or {})
        }

    def holders(self, count=1, timeout=15):
        def matching():
            rows = self.sessions()
            if len(rows) == 2 and all(
                row["pending_elicitations_count"] == count for row in rows.values()
            ):
                return [
                    rows[self.desk_module.cards.run_key(run)]["id"]
                    for run in (self.run_a, self.run_b)
                ]
            return None

        holders = wait_for(matching, timeout=timeout)
        for holder in holders:
            detail = self.details(holder)
            self.assertEqual(detail["items"], [])
            self.assertIsNone(detail["runner_id"])
            self.assertIsNone(detail["host_id"])
            self.assertIsNone(detail["parent_session_id"])
        return holders

    def details(self, sid):
        return request(f"/v1/sessions/{sid}?include_items=false")

    def pending(self, sid):
        return [item["elicitation_id"] for item in self.details(sid)["pending_elicitations"]]

    def status(self):
        status = execute(BIN / "deskctl", "status", env=self.env)
        self.assertEqual(status.returncode, 0, status.stderr)
        return status.stdout

    def test_11_delivery_process_gap_and_server_restart(self):
        process = self.start_desk()
        alpha, bravo = self.holders()
        (eid60,) = self.pending(alpha)
        (eid10,) = self.pending(bravo)
        print(
            f"Holder sessions {alpha} and {bravo}. Initial inbox IDs {eid60}, {eid10}", flush=True
        )
        self.assertEqual(resolve(alpha, eid60, D60_VERDICT), {"queued": False})
        (saved,) = wait_for(lambda: output_files(self.run_a))
        (wake,) = wait_for(lambda: output_files(self.run_a, "events"))
        fingerprint = self.desk_module.cards.sha8(self.path60.read_text())
        header, words = saved.read_text().split("\n\n", 1)
        stamp = next(line for line in header.splitlines() if line.startswith("answered: "))
        self.assertIsNotNone(self.desk_module.cards.ts(stamp.split(": ", 1)[1]))
        reference = (
            f"decision: D60\ncard_sha: {fingerprint}\nshown_as: inbox\n{stamp}\n"
            f"via: omnigent inbox ({eid60})\nverified_human: no"
        )
        self.assertEqual(header, reference)
        self.assertEqual(
            words,
            "Which option? -> a\nWhich rooms go first (only with a or b)? -> "
            "kitchen; lobby; typed: reports too, but only on weekends\n",
        )
        print(f"First wake {wake.stem} delivered", flush=True)

        process.kill()
        process.wait(timeout=5)
        samples = []
        for _ in range(3):
            samples.append(len(self.pending(bravo)))
            time.sleep(1)
        self.assertEqual(samples, [1, 1, 1])
        self.assertEqual(resolve(bravo, eid10, D10_VERDICT), {"queued": False})
        self.assertEqual(output_files(self.run_b), [])
        process = self.start_desk()
        (gap_wake,) = wait_for(lambda: output_files(self.run_b, "events"))
        (gap_answer,) = output_files(self.run_b)
        self.assertIn(f"via: omnigent inbox ({eid10})", gap_answer.read_text())
        self.assertIn("Which option? -> b\n", gap_answer.read_text())
        print(f"Gap pending samples {samples}. Gap wake {gap_wake.stem} delivered", flush=True)

        # New fingerprints are open and expected to re-park after the restart.
        for path in (self.path60, self.path10):
            original = path.read_text()
            path.write_text(original + "\n- Scratch revision after first answer\n")
            self.assertNotEqual(original, path.read_text())
        self.before = hashes(self.home)
        self.assertIsNone(process.poll())
        self.assertEqual(self.holders(timeout=38), [alpha, bravo])
        open_ids = self.pending(alpha), self.pending(bravo)
        stop_process(self.server)
        self.server = self.start_server()
        self.assertEqual(self.holders(timeout=60), [alpha, bravo])
        self.assertEqual((self.pending(alpha), self.pending(bravo)), open_ids)
        self.assertEqual(output_files(self.run_a, "events"), [wake])
        self.assertEqual(output_files(self.run_b, "events"), [gap_wake])
        print(f"Same revised inbox IDs after server restart {open_ids}", flush=True)

    def test_12_wrong_holder_and_invalid_verdict(self):
        self.start_desk()
        alpha, bravo = self.holders()
        (eid60,) = self.pending(alpha)
        (eid10,) = self.pending(bravo)
        self.assertNotEqual(alpha, bravo)
        self.assertNotEqual(eid60, eid10)
        self.assertEqual(resolve(bravo, eid60, D60_VERDICT), {"queued": False})
        self.assertEqual(self.pending(alpha), [eid60])
        self.assertEqual(self.pending(bravo), [eid10])
        self.assertFalse(output_files(self.run_a))
        changed = {"action": "accept", "content": {"q1": "a"}}
        self.assertNotEqual(changed, D60_VERDICT)
        self.assertEqual(resolve(alpha, eid60, changed), {"queued": False})
        new = eid60[:-1] + "2"
        wait_for(lambda: self.pending(alpha) == [new])
        self.assertIn("do not match the card's controls", self.status())
        self.assertFalse(output_files(self.run_a))
        self.assertFalse(output_files(self.run_a, "events"))
        print(
            f"Wrong holder kept both prompts. Missing question refused. New ID {new}", flush=True
        )

    def test_ui_desktop_and_phone(self):
        chrome = os.environ.get("DESK_TEST_CHROME", str(CHROME))
        node = shutil.which("node")
        self.assertTrue(
            Path(chrome).is_file(), "Set DESK_TEST_CHROME to the headless Chrome executable"
        )
        self.assertTrue(node, "Node.js with fetch and WebSocket is required")
        text = (
            D10.replace("# D10 ", "# QTEXT ") + "\n## Controls\n- text: What should we record?\n"
        )
        approve = approve_d60().replace("# D60 ", "# QAPPROVE ")
        write_card(self.run_a, "QTEXT", text)
        write_card(self.run_b, "QAPPROVE", approve)
        self.before = hashes(self.home)
        self.start_desk()
        self.holders(count=2)
        profile = self.home / "chrome"
        with (self.artifacts / "chrome.log").open("w") as log:
            browser = subprocess.Popen(
                [
                    chrome,
                    "--headless",
                    "--use-mock-keychain",  # a scratch HOME has no keychain
                    f"--user-data-dir={profile}",
                    "--remote-debugging-port=0",
                    "--disable-background-networking",
                    "about:blank",
                ],
                stdout=log,
                stderr=log,
            )
        self.addCleanup(stop_process, browser)
        self.assertIsNone(browser.poll())
        port_file = profile / "DevToolsActivePort"
        wait_for(port_file.is_file, timeout=15)
        port = port_file.read_text().splitlines()[0]
        result = subprocess.run(
            [node, str(HERE / "check_inbox.mjs"), port, API + "/inbox", str(self.artifacts)],
            capture_output=True,
            text=True,
            timeout=50,
            check=False,
        )
        (self.artifacts / "browser-validation.log").write_text(
            result.stdout + result.stderr, encoding="utf-8"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        print(result.stdout, end="", flush=True)
        (saved,) = wait_for(lambda: output_files(self.run_a))
        self.assertIn("What should we record? -> typed: Scratch answer — café", saved.read_text())
        self.assertEqual(len(wait_for(lambda: output_files(self.run_a, "events"))), 1)


if __name__ == "__main__":
    sys.exit(run_tests(RealDeskTests))
