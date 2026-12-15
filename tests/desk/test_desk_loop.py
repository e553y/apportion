#!/usr/bin/env python3
"""Decision desk integration tests with a loopback HTTP stub."""

import ast
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
BIN = HERE.parents[1] / "skills/_shared/bin"
D60 = (HERE / "fixtures/D60.md").read_text(encoding="utf-8")
D10 = (HERE / "fixtures/D10.md").read_text(encoding="utf-8")
D60_VERDICT = {
    "action": "accept",
    "content": {
        "q1": "a",
        "q2": ["kitchen", "lobby", "reports too, but only on weekends"],
    },
}
D10_VERDICT = {"action": "accept", "content": {"q1": "b"}}


def load_desk(path):
    loader = importlib.machinery.SourceFileLoader("deskctl", str(path))
    spec = importlib.util.spec_from_loader("deskctl", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def wait_for(predicate, timeout=6):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = predicate()
        if result:
            return result
        time.sleep(0.05)
    raise AssertionError("timed out waiting for " + predicate.__name__)


def mutate(original, old, new):
    changed = original.replace(old, new, 1)
    assert changed != original, "mutation did not change its input"
    return changed


def approve_d60():
    _, _, sources = D60.partition("\n## Sources\n")
    controls = D60.partition("## Controls")[0]
    return controls + "## Controls\n- approve: Start with reminders?\n\n## Sources\n" + sources


def scratch_env(root, api):
    assert not root.resolve().is_relative_to((Path.home() / "agent-skills").resolve())
    target = urlsplit(api)
    assert target.hostname == "127.0.0.1" and target.port not in (None, 6767)
    env = dict(os.environ, SWARM_SHARED_ROOT=str(root), DESK_API=api, PYTHONDONTWRITEBYTECODE="1")
    env.pop("OMNIGENT_SESSION_ID", None)
    env.pop("_DESK_TEST_EXIT_AFTER_SAVE", None)
    return env


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value) + "\n", encoding="utf-8")


def append_json_line(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(value) + "\n")


def register(root, run, source=True):
    append_json_line(root / "wake/runs.jsonl", {"run_dir": str(run), "action": "add"})
    if source:
        write_json(
            run / "wake/sources/decisions.json", {"name": "decisions", "notes": "scratch only"}
        )


def write_card(run, cid, text):
    path = run / "decisions" / (cid + ".md")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        text.replace("run: /tmp/decision-desk-fixture", "run: " + str(run)), encoding="utf-8"
    )
    todo = run / "todo.md"
    if not todo.exists():
        todo.write_text("# Scratch todo\n", encoding="utf-8")
    return path


def hashes(root):
    paths = [*root.rglob("todo.md"), *root.glob("*/decisions/*.md")]
    return {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def output_files(run, kind="answers"):
    directory = run / ("decisions/answers" if kind == "answers" else "wake/" + kind + "/decisions")
    return sorted(directory.glob("a-*"))


def execute(*argv, env):
    return subprocess.run(
        [sys.executable, "-I", *map(str, argv)],
        env=env,
        text=True,
        capture_output=True,
        timeout=12,
        check=False,
    )


class Stub(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.requests = queue.Queue()
        self.created = []
        self.sessions = {}
        self.paged = False
        self.redirect = False
        self.paths = []

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, data=None, code=200):
        raw = b"" if data is None else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(raw)

    def do_GET(self):
        route = urlsplit(self.path)
        self.server.paths.append(self.path)
        if route.path == "/v1/agents":
            self.respond({"data": [{"id": "agent", "name": "swarm"}], "has_more": False})
        elif route.path == "/v1/sessions":
            if self.server.paged and "after" not in parse_qs(route.query):
                self.respond(
                    {
                        "data": [{"id": "irrelevant", "labels": {}}],
                        "has_more": True,
                        "last_id": "irrelevant",
                    }
                )
            else:
                self.respond({"data": list(self.server.sessions.values()), "has_more": False})
        else:
            row = self.server.sessions.get(route.path.rsplit("/", 1)[-1])
            self.respond({"pending_elicitations": [], **row} if row else None, 200 if row else 404)

    def do_POST(self):
        value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.paths.append(self.path)
        if self.path == "/v1/sessions":
            if self.server.redirect:
                self.send_response(307)
                self.send_header("Location", self.server.url + "/redirected")
                self.end_headers()
                return
            self.server.created.append(value)
            sid = f"holder_{len(self.server.created)}"
            row = {"id": sid, "labels": value["labels"]}
            self.server.sessions[sid] = row
            self.respond(row, 201)
        elif self.path.endswith("/hooks/native-permission-request"):
            reply = queue.Queue()
            self.server.requests.put((self.path.split("/")[3], value, reply, self.connection))
            try:
                code, data = reply.get(timeout=12)
            except queue.Empty:
                return
            if code:
                self.respond(data, code)


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="desk-loop-")
        self.addCleanup(self.scratch.cleanup)
        self.home = Path(self.scratch.name).resolve()
        self.root = self.home / "shared"
        self.server = Stub()
        self.env = scratch_env(self.root, self.server.url)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.env_patch = patch.dict(os.environ, self.env)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        for name in ("deskctl", "swarm_cards.py", "swarmctl"):
            shutil.copyfile(BIN / name, self.bin / name)
        self.module = load_desk(self.bin / "deskctl")
        self.desk = self.module.Desk()
        self.desk.counters_path.parent.mkdir(parents=True)
        self.addCleanup(lambda: [pending.close() for pending in self.desk.pending.values()])
        self.run_a = self.home / "run-a"
        self.path = write_card(self.run_a, "D60", D60)
        register(self.root, self.run_a)
        self.before = hashes(self.home)
        self.addCleanup(self.check_hashes)

    def check_hashes(self):
        self.assertEqual(hashes(self.home), self.before)

    def remember_hashes(self):
        # Test mutations represent edits from the asking run.
        self.before = hashes(self.home)

    def step(self):
        self.desk.reconcile(self.module.participating_runs(self.root))

    def parked(self):
        holder, request, reply, connection = self.server.requests.get(timeout=5)
        return holder, request, reply, connection

    def verdict(self, reply, value, path=None, code=200):
        reply.put((code, value))
        path = path or self.path
        wait_for(lambda: self.desk.pending[path].done)
        self.step()

    def status(self):
        result = execute(self.bin / "deskctl", "status", env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_01_opt_in_and_removal(self):
        other = self.home / "run-b"
        excluded = self.home / "run-c"
        other_path = write_card(other, "D10", D10)
        excluded_path = write_card(excluded, "D10", D10)
        register(self.root, other)
        register(self.root, excluded, source=False)
        self.remember_hashes()
        self.step()
        self.assertEqual(set(self.desk.pending), {self.path, other_path})
        self.assertNotIn(excluded_path, self.desk.pending)
        self.parked()
        self.parked()
        source = other / "wake/sources/decisions.json"
        self.assertTrue(source.is_file())
        source.unlink()
        self.step()
        self.assertEqual(set(self.desk.pending), {self.path})
        self.assertNotIn("run-b", self.status())
        self.assertEqual(len(self.server.created), 2)
        self.assertTrue(self.server.requests.empty())

    def test_02_deliver_and_duplicate(self):
        self.step()
        _, request, reply, _ = self.parked()
        self.verdict(reply, D60_VERDICT)
        (saved,) = output_files(self.run_a)
        content = saved.read_text(encoding="utf-8")
        self.assertIn("Which option? -> a\n", content)
        self.assertIn(
            "Which rooms go first (only with a or b)? -> "
            "kitchen; lobby; typed: reports too, but only on weekends\n",
            content,
        )
        result = execute(
            BIN / "swarmctl", "wake", "pending", "--run", self.run_a, "--json", env=self.env
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        (pending,) = json.loads(result.stdout)["pending"]
        event = pending["event"]["data"]
        self.assertEqual(event, self.module.cards.answer_event(saved))
        self.assertEqual(event["kind"], "answer")
        self.assertEqual(event["decision"], "D60")
        self.assertEqual(event["card_sha"], request["elicitation_id"].rsplit("-", 2)[-2])
        self.assertEqual(event["shown_as"], "inbox")
        self.assertEqual(event["file"], str(saved))
        self.assertIn("Which option? -> a", event["user_quote"])
        self.assertIn(saved.stem + " delivered", self.status())
        (wake,) = output_files(self.run_a, "events")
        write_json(self.module.wake_record(self.run_a, saved.stem, "acks"), {"key": saved.stem})
        self.assertIn(saved.stem + " acked", self.status())
        original = saved.read_bytes(), wake.read_bytes()
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            _, record = self.module.cards.payload(self.path, self.module.cards.run_key(self.run_a))
            duplicate = SimpleNamespace(record=record, verdict=D60_VERDICT)
            self.assertIsNone(self.desk.finish(self.path, duplicate))
        self.assertIn("DUPLICATE", stream.getvalue())
        self.assertEqual(original, (saved.read_bytes(), wake.read_bytes()))
        self.assertEqual(output_files(self.run_a), [saved])
        self.assertEqual(output_files(self.run_a, "events"), [wake])
        self.assertTrue(self.server.requests.empty())

    def test_03_form_decline(self):
        self.step()
        _, request, reply, _ = self.parked()
        self.verdict(reply, {"action": "decline"})
        self.assertFalse(output_files(self.run_a))
        self.assertFalse(output_files(self.run_a, "events"))
        self.assertIn("form cancelled: not an answer", self.status())
        state = json.loads(self.desk.counters_path.read_text())
        self.assertEqual(next(iter(state.values()))["n"], 2)
        self.assertEqual(self.parked()[1]["elicitation_id"], request["elicitation_id"][:-1] + "2")

    def test_03_approve_decline(self):
        changed = approve_d60()
        self.assertNotEqual(D60, changed)
        path = write_card(self.run_a, "D60", changed)
        self.assertEqual(path, self.path)
        self.remember_hashes()
        self.step()
        _, request, reply, _ = self.parked()
        self.assertNotIn("ask_user_question", request)
        self.verdict(reply, {"action": "decline"})
        (answer,) = output_files(self.run_a)
        self.assertIn("Start with reminders? -> deny\n", answer.read_text())
        self.assertEqual(len(output_files(self.run_a, "events")), 1)

    def test_04_retry_same_id(self):
        self.module.RETRY_SECONDS = 0.05
        self.step()
        _, request, reply, _ = self.parked()
        for code, expected in (
            (None, "closed connection"),
            (500, "Omnigent HTTP 500"),
            (200, "empty reply"),
        ):
            with self.subTest(code=code):
                self.verdict(reply, None, code=code)
                self.assertFalse(output_files(self.run_a))
                self.assertIn(expected, self.status())
                time.sleep(0.08)
                self.step()
                _, new, reply, _ = self.parked()
                self.assertEqual(new["elicitation_id"], request["elicitation_id"])

    def test_05_close_changed_connection_and_terminal_card(self):
        self.step()
        _, request, reply, connection = self.parked()
        original = self.path.read_text()
        self.path.write_text(mutate(original, "reminders first", "start on Monday"))
        self.remember_hashes()
        connection.settimeout(2)
        self.step()
        self.assertEqual(connection.recv(1), b"")
        reply.put((200, D60_VERDICT))
        holder, replacement, _, _ = self.parked()
        self.assertNotEqual(request["elicitation_id"], replacement["elicitation_id"])
        self.server.sessions[holder]["pending_elicitations"] = [replacement]
        status = self.status()
        self.assertIn("  D60 parked\n", status)
        self.assertNotIn("last refusal: " + self.module.cards.CHANGED, status)
        self.assertFalse(self.module.read_counters(self.desk.counters_path))
        updated = self.path.read_text()
        self.path.write_text(updated + "\n## Answer\nB\n")
        self.assertNotEqual(updated, self.path.read_text())
        self.remember_hashes()
        self.step()
        self.assertFalse(self.desk.pending)
        self.assertFalse(output_files(self.run_a))
        self.assertIn("card not parked: ANSWERED", self.status())
        self.assertFalse(self.module.read_counters(self.desk.counters_path))

    def test_06_recovery_first_and_pending_status(self):
        failing = self.bin / "swarmctl"
        original = failing.read_bytes()
        failing.write_text(
            'import sys\nprint("fixture emit failure", file=sys.stderr)\nsys.exit(7)\n'
        )
        self.assertNotEqual(failing.read_bytes(), original)
        self.step()
        self.verdict(self.parked()[2], D60_VERDICT)
        (saved,) = output_files(self.run_a)
        self.assertIn(saved.stem + " saved, not yet on the wake queue", self.status())
        self.assertEqual(output_files(self.run_a, "events"), [])
        failing.write_bytes(original)
        catalog = self.module.catalog

        def check_first(*args):
            self.assertTrue(output_files(self.run_a, "events"))
            return catalog(*args)

        with patch.object(self.module, "catalog", side_effect=check_first):
            self.step()
        self.step()
        self.assertEqual(len(output_files(self.run_a, "events")), 1)
        self.assertTrue(self.server.requests.empty())

    def test_07_clip_event_keep_file(self):
        self.step()
        words = "界" * 1500
        changed = {**D60_VERDICT, "content": {**D60_VERDICT["content"], "q1": words}}
        self.assertNotEqual(changed, D60_VERDICT)
        self.verdict(self.parked()[2], changed)
        (saved,) = output_files(self.run_a)
        (wake,) = output_files(self.run_a, "events")
        event = json.loads(wake.read_text())["data"]
        self.assertIn(words, saved.read_text())
        self.assertTrue(event["clipped"])
        self.assertLessEqual(len(json.dumps(event, sort_keys=True).encode()), 900)

    def test_08_holder_label_and_pagination(self):
        self.step()
        holder, _, _, _ = self.parked()
        self.assertEqual(
            self.server.created,
            [
                {
                    "agent_id": "agent",
                    "title": "Decisions · run-a",
                    "initial_items": [],
                    "labels": {"swarm.desk": self.module.cards.run_key(self.run_a)},
                }
            ],
        )
        self.server.paged = True
        self.desk.pending.pop(self.path).close()
        self.step()
        self.assertEqual(self.parked()[0], holder)
        self.assertEqual(len(self.server.created), 1)
        self.assertTrue(any("after=irrelevant" in path for path in self.server.paths))

    def test_08_non_loopback_and_removed_once(self):
        target = self.env["DESK_API"].replace("127.0.0.1", "192.0.2.10")
        self.assertNotEqual(target, self.env["DESK_API"])
        result = execute(self.bin / "deskctl", "run", env={**self.env, "DESK_API": target})
        self.assertEqual(result.returncode, 6)
        self.assertIn("DESK_API must be an HTTP loopback origin", result.stderr)
        result = execute(self.bin / "deskctl", "run", "--once", env=self.env)
        self.assertEqual(result.returncode, 2)
        self.assertIn("unrecognized arguments: --once", result.stderr)
        self.assertFalse(self.server.paths)

    def test_08_no_redirect_or_proxy(self):
        self.server.redirect = True
        with patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.step()
        self.assertIn("Omnigent HTTP 307", output.getvalue())
        self.assertTrue(self.server.requests.empty())
        self.assertNotIn("/redirected", self.server.paths)

    def test_09_17_http_write_surface(self):
        syntax = ast.parse((BIN / "deskctl").read_text())
        allowed = {"create_holder", "park"}
        excluded = {
            node
            for func in syntax.body
            if isinstance(func, ast.FunctionDef) and func.name in allowed
            for node in ast.walk(func)
        }
        forbidden = (
            "patch",
            "delete",
            "/events",
            "/resolve",
            "wake ack",
            "source add",
            "secretctl",
            "browserctl",
            "ssh",
            "ownergate",
        )
        post_count = 0
        for node in ast.walk(syntax):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                val = node.value
                self.assertFalse(any(word in val.lower() for word in forbidden), val)
                if val == "POST":
                    self.assertIn(node, excluded)
                    post_count += 1
            if isinstance(node, ast.Call) and node not in excluded:
                name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                if name in ("Request", "urlopen"):
                    self.assertLessEqual(len(node.args), 1)
                    self.assertFalse(any(arg.arg == "data" for arg in node.keywords))
                if name == "request":
                    self.assertLessEqual(len(node.args), 2)
                    self.assertEqual(node.args[0].value, "GET")
        self.assertEqual(post_count, 2)

    def test_13_never_target_bound_holder(self):
        holder = "bound-id"
        key = self.module.cards.run_key(self.run_a)
        self.server.sessions[holder] = {"id": holder, "labels": {"swarm.desk": key}}
        append_json_line(
            self.root / "outcomes/bindings.jsonl",
            {"session_id": holder, "run_dir": str(self.run_a)},
        )
        self.step()
        self.assertTrue(self.server.requests.empty())
        self.assertFalse(self.server.created)
        self.assertFalse(self.desk.pending)
        self.assertIn("holder is a bound coordinator session", self.status())

    def test_14_edit_keep_letters_and_reply_late(self):
        self.step()
        _, old, reply, _ = self.parked()
        original = self.path.read_text()
        self.path.write_text(
            mutate(
                original,
                "every visit goes on the chart, nothing is skipped",
                "visits are skipped from the first day",
            )
        )
        self.remember_hashes()
        self.verdict(reply, D60_VERDICT)
        self.assertEqual(output_files(self.run_a), [])
        self.assertEqual(output_files(self.run_a, "events"), [])
        counter, = self.module.read_counters(self.desk.counters_path).values()
        self.assertEqual(counter["reason"], self.module.cards.CHANGED)
        self.assertEqual(counter["base"], old["elicitation_id"].rsplit("-", 1)[0])
        self.assertNotIn("last refusal: " + self.module.cards.CHANGED, self.status())
        self.assertNotEqual(self.parked()[1]["elicitation_id"], old["elicitation_id"])

    def test_15_crash_between_save_and_emit(self):
        argv = [sys.executable, "-I", str(self.bin / "deskctl"), "run"]
        self.addCleanup(self.check_hashes)
        log_path = self.home / "crash.log"
        with log_path.open("w+") as log:
            first = subprocess.Popen(
                argv, env={**self.env, "_DESK_TEST_EXIT_AFTER_SAVE": "1"}, stdout=log, stderr=log
            )
            self.addCleanup(stop_process, first)
            self.parked()[2].put((200, D60_VERDICT))
            self.assertEqual(first.wait(timeout=8), 86)
            (saved,) = output_files(self.run_a)
            self.assertFalse(output_files(self.run_a, "events"))
            self.assertIn("saved, not yet on the wake queue", self.status())
            second = subprocess.Popen(argv, env=self.env, stdout=log, stderr=log)
            self.addCleanup(stop_process, second)
            (wake,) = wait_for(lambda: output_files(self.run_a, "events"))
            wait_for(lambda: "EMITTED" in log_path.read_text())
            stop_process(second)
            previous = wake.read_bytes()
            # A second open card proves the next process ran its first pass.
            other_path = write_card(self.run_a, "D10", D10)
            self.assertTrue(other_path.is_file())
            self.remember_hashes()
            third = subprocess.Popen(argv, env=self.env, stdout=log, stderr=log)
            self.addCleanup(stop_process, third)
            self.assertIn("-D10-", self.parked()[1]["elicitation_id"])
            stop_process(third)
            self.assertEqual(wake.read_bytes(), previous)
            self.assertEqual(output_files(self.run_a), [saved])
            self.assertEqual(output_files(self.run_a, "events"), [wake])
        self.assertEqual(log_path.read_text().count("EMITTED"), 1)

    def test_16_unverified_marker(self):
        self.step()
        self.verdict(self.parked()[2], D60_VERDICT)
        for saved in output_files(self.run_a):
            self.assertIn("\nverified_human: no\n\n", saved.read_text())
        (wake,) = output_files(self.run_a, "events")
        self.assertEqual(json.loads(wake.read_text())["data"]["verified_human"], "no")

    def test_capacity_oldest_first(self):
        for number in range(61):
            cid = f"Q{number:02d}"
            text = D10.replace("# D10 ", f"# {cid} ").replace(
                "2000-01-02T10:00:00Z", f"2000-01-01T00:{number % 60:02d}:{number // 60:02d}Z"
            )
            write_card(self.run_a, cid, text)
        self.remember_hashes()
        ready, skipped = self.module.catalog([self.run_a], {})
        self.assertEqual(len(ready), 60)
        self.assertEqual(next(iter(ready)).stem, "Q00")
        self.assertIn("60-card limit", skipped[self.path])
        self.assertIn("60-card limit", self.status())


def stop_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def run_tests(test_case):
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(test_case)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    failed = len(result.failures) + len(result.errors)
    print(f"RESULT {result.testsRun - failed} passed, {failed} failed")
    return int(not result.wasSuccessful())


if __name__ == "__main__":
    sys.exit(run_tests(LoopTests))
