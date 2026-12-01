"""Checks bridge request handling, approvals, queueing, secrets, and crash behavior."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from alnoe.approve import ApprovalBroker, ApprovalError
from alnoe.bridge.codex_appserver import CodexBridge
from alnoe.server import AlnoeServer
from alnoe.workspace.stream import WorkspaceStream

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "fake_codex_appserver.py"

SECRET_TOKEN = "bR1dge-token-value-ABCDEF123456"
SECRET_KEY = "bR1dge-key-value-987654321098"
SECRET_SECRET = "bR1dge-secret-value-XYZQ123456"


def _cmd_from(call):
    args, kwargs = call
    if args:
        return args[0]
    return kwargs.get("args")


class TestCodexBridge(unittest.TestCase):
    """B1-B13 coverage for CodexBridge against the fake app-server."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.scenario_path = self.root / "scenario.json"
        self.record_path = self.root / "record.json"

        self.broker = ApprovalBroker()
        self.stream = WorkspaceStream()
        self.server = AlnoeServer(host="127.0.0.1", port=0, broker=self.broker, stream=self.stream)
        self._server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._server_thread.start()

        self.bridges = []

    def tearDown(self) -> None:
        for bridge in self.bridges:
            try:
                bridge.stop()
            except Exception:
                pass
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    # -- helpers -----------------------------------------------------------

    def launch(self, scenario, *, decision_timeout_s=None, env=None, command=None):
        self.scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
        if command is None:
            command = [sys.executable, str(FIXTURE), str(self.scenario_path), str(self.record_path)]
        kwargs = {}
        if decision_timeout_s is not None:
            kwargs["decision_timeout_s"] = decision_timeout_s
        if env is not None:
            kwargs["env"] = env
        bridge = CodexBridge(self.server, cwd=str(self.ws), command=command, **kwargs)
        self.bridges.append(bridge)
        started = bridge.start()
        return bridge, started

    def wait_until(self, predicate, timeout=10.0, what="condition"):
        deadline = time.time() + timeout
        last_exc = None
        while time.time() < deadline:
            try:
                value = predicate()
            except Exception as exc:  # pragma: no cover - defensive
                last_exc = exc
                value = None
            if value:
                return value
            time.sleep(0.05)
        raise AssertionError(f"timed out after {timeout}s waiting for {what}; last error: {last_exc!r}")

    def load_record(self):
        if not self.record_path.exists():
            return []
        for _ in range(10):
            try:
                return json.loads(self.record_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                time.sleep(0.05)
        return []

    def response_entry(self, rid):
        for message in self.load_record():
            if message.get("id") == rid and "method" not in message:
                return message
        return None

    def decision_for(self, rid):
        entry = self.response_entry(rid)
        if entry is None:
            return None
        if "result" in entry and isinstance(entry["result"], dict):
            return entry["result"].get("decision")
        if "error" in entry:
            return "error"
        return None

    def messages(self):
        return self.server.stream.list_messages()

    def approval_cards(self):
        return [m for m in self.messages() if m.get("kind") == "approval_card"]

    def card_for_action(self, fragment):
        for m in self.approval_cards():
            if fragment in m.get("card", {}).get("exact_action", ""):
                return m
        return None

    def codex_status_texts(self):
        return [m["text"] for m in self.messages() if m.get("agent") == "codex" and m.get("kind") == "status"]

    def decide(self, message_id, approved):
        return self.server.stream.decide_card(message_id, approved=approved, broker=self.server.broker)

    def turn_inputs(self):
        out = []
        for m in self.load_record():
            if m.get("method") == "turn/start":
                inp = m.get("params", {}).get("input") or []
                if inp:
                    out.append(inp[0].get("text"))
        return out

    # -- B1 ----------------------------------------------------------------

    def test_b1_command_request_becomes_card_fields_and_waits(self):
        commands = ["echo one", "echo two", "echo three", "echo four", "echo five", "echo six"]
        scenario = {
            "thread_id": "thread-b1",
            "turns": [
                {"steps": [
                    *[{"kind": "command_completed", "command": c} for c in commands],
                    {"kind": "command_approval", "id": "CMD_B1", "itemId": "item-b1",
                     "command": "echo target", "reason": "User wants output", "await": True,
                     "write_file": "b1.txt", "write_content": "done"},
                ]},
                {"steps": [
                    {"kind": "command_approval", "id": "CMD_B1_NOREASON", "itemId": "item-b1b",
                     "command": "echo noreason", "await": True},
                ]},
            ],
        }
        bridge, started = self.launch(scenario)
        self.assertIn(started["state"], ("ready", "idle", "working"))

        bridge.send("first turn")

        def got_card():
            return self.card_for_action("echo target")
        card_msg = self.wait_until(got_card, what="B1 approval card")
        card = card_msg["card"]

        self.assertEqual(card["why_stopped"], "User wants output")
        self.assertEqual(card["exact_action"], "echo target")
        self.assertEqual(card["target"], "this PC: " + str(self.ws))
        self.assertEqual(set(card["recent_actions"]), set(commands[1:]))
        self.assertTrue(card["headline"].startswith("Codex wants to run:"))
        self.assertEqual(set(self.approval_cards()[0]["card"]["recent_actions"]), set(commands[1:]))

        # B1: not answered until the person decides.
        self.assertIsNone(self.response_entry("CMD_B1"))

        self.decide(card_msg["id"], approved=True)
        self.wait_until(lambda: self.decision_for("CMD_B1") == "accept", what="B1 accept answer")
        self.assertEqual(self.broker.status(card_msg["card_id"])["status"], "consumed")
        self.assertEqual((self.ws / "b1.txt").read_text(encoding="utf-8"), "done")

        # Default reason when the request omits one.
        bridge.send("second turn")
        noreason_msg = self.wait_until(lambda: self.card_for_action("echo noreason"), what="default-reason card")
        self.assertEqual(noreason_msg["card"]["why_stopped"], "Codex wants to run a command")
        self.decide(noreason_msg["id"], approved=True)
        self.wait_until(lambda: self.decision_for("CMD_B1_NOREASON") == "accept", what="B1 accept 2")

    # -- B2 ----------------------------------------------------------------

    def test_b2_file_change_paths_and_missing_paths(self):
        scenario = {
            "thread_id": "thread-b2",
            "turns": [
                {"steps": [
                    {"kind": "file_change_approval", "id": "FILE_B2", "itemId": "item-file-b2",
                     "paths": ["src/hello.txt", "README.md"], "reason": "editing files", "await": True,
                     "write_file": "src/hello.txt", "write_content": "hello"},
                ]},
                {"steps": [
                    {"kind": "file_change_approval", "id": "FILE_B2_NOPATH", "itemId": "item-file-b2-none",
                     "paths": [], "reason": "editing files", "started": False, "await": True},
                ]},
            ],
        }
        bridge, _ = self.launch(scenario)

        bridge.send("first")
        card_msg = self.wait_until(lambda: self.card_for_action("Change files:"), what="B2 card")
        self.assertEqual(card_msg["card"]["exact_action"], "Change files: src/hello.txt, README.md")
        self.decide(card_msg["id"], approved=True)
        self.wait_until(lambda: (self.ws / "src" / "hello.txt").exists(), what="B2 file")
        self.assertEqual((self.ws / "src" / "hello.txt").read_text(encoding="utf-8"), "hello")

        bridge.send("second")
        nopath_msg = self.wait_until(lambda: self.card_for_action("paths not reported"), what="B2 no-path card")
        self.assertEqual(nopath_msg["card"]["exact_action"], "Change files (paths not reported)")
        self.decide(nopath_msg["id"], approved=False)
        self.wait_until(lambda: self.decision_for("FILE_B2_NOPATH") == "cancel", what="B2 decline stops the job")

    # -- B3 ----------------------------------------------------------------

    def test_b3_approved_consumes_then_accepts_and_writes_file(self):
        scenario = {
            "thread_id": "thread-b3",
            "turns": [{"steps": [
                {"kind": "command_approval", "id": "CMD_B3", "itemId": "item-b3",
                 "command": "echo b3", "reason": "run it", "await": True,
                 "write_file": "b3.txt", "write_content": "b3-done"},
            ]}],
        }
        bridge, _ = self.launch(scenario)
        bridge.send("go")
        card_msg = self.wait_until(lambda: self.card_for_action("echo b3"), what="B3 card")
        self.decide(card_msg["id"], approved=True)
        self.wait_until(lambda: self.decision_for("CMD_B3") == "accept", what="B3 accept")
        self.assertEqual(self.broker.status(card_msg["card_id"])["status"], "consumed")
        self.assertEqual((self.ws / "b3.txt").read_text(encoding="utf-8"), "b3-done")

    def test_b3_consume_failure_answers_decline(self):
        scenario = {
            "thread_id": "thread-b3f",
            "turns": [{"steps": [
                {"kind": "command_approval", "id": "CMD_B3F", "itemId": "item-b3f",
                 "command": "echo boom", "reason": "run it", "await": True,
                 "write_file": "must_not_exist.txt", "write_content": "nope"},
            ]}],
        }
        bridge, _ = self.launch(scenario)

        def broken_consume(card_id, exact_action):
            raise ApprovalError("consume refused by test")

        with mock.patch.object(self.server.broker, "consume", broken_consume):
            bridge.send("go")
            card_msg = self.wait_until(lambda: self.card_for_action("echo boom"), what="B3F card")
            self.decide(card_msg["id"], approved=True)
            self.wait_until(lambda: self.decision_for("CMD_B3F") == "decline", what="B3F decline")
            self.assertFalse((self.ws / "must_not_exist.txt").exists())

    # -- B4 ----------------------------------------------------------------

    def test_b4_decline_answers_decline_and_leaves_no_file(self):
        scenario = {
            "thread_id": "thread-b4d",
            "turns": [{"steps": [
                {"kind": "command_approval", "id": "CMD_B4D", "itemId": "item-b4d",
                 "command": "echo decline", "reason": "deny me", "await": True,
                 "write_file": "no_decline.txt", "write_content": "x"},
            ]}],
        }
        bridge, _ = self.launch(scenario)
        bridge.send("go")
        card_msg = self.wait_until(lambda: self.card_for_action("echo decline"), what="B4D card")
        self.decide(card_msg["id"], approved=False)
        self.wait_until(lambda: self.decision_for("CMD_B4D") == "cancel", what="B4D decline stops the job")
        self.assertFalse((self.ws / "no_decline.txt").exists())

    def test_b4_timeout_answers_decline_and_posts_expiry_status(self):
        scenario = {
            "thread_id": "thread-b4t",
            "turns": [{"steps": [
                {"kind": "command_approval", "id": "CMD_B4T", "itemId": "item-b4t",
                 "command": "echo timeout", "reason": "no one decides", "await": True,
                 "write_file": "no_timeout.txt", "write_content": "x"},
            ]}],
        }
        bridge, _ = self.launch(scenario, decision_timeout_s=0.4)
        bridge.send("go")
        self.wait_until(lambda: self.decision_for("CMD_B4T") == "decline", what="B4T decline")
        self.wait_until(lambda: "Codex was told no: the card expired" in self.codex_status_texts(), what="B4T expiry status")
        self.assertFalse((self.ws / "no_timeout.txt").exists())

    def test_b4_expiry_answers_decline_and_posts_expiry_status(self):
        self.server.broker = ApprovalBroker(ttl_seconds=0.3)
        scenario = {
            "thread_id": "thread-b4e",
            "turns": [{"steps": [
                {"kind": "command_approval", "id": "CMD_B4E", "itemId": "item-b4e",
                 "command": "echo expiry", "reason": "expires", "await": True,
                 "write_file": "no_expiry.txt", "write_content": "x"},
            ]}],
        }
        bridge, _ = self.launch(scenario)
        bridge.send("go")
        self.wait_until(lambda: self.decision_for("CMD_B4E") == "decline", what="B4E decline")
        self.wait_until(lambda: "Codex was told no: the card expired" in self.codex_status_texts(), what="B4E expiry status")
        self.assertFalse((self.ws / "no_expiry.txt").exists())

    # -- B5 ----------------------------------------------------------------

    def test_b5_never_sends_accept_for_session_or_amendments(self):
        scenario = {
            "thread_id": "thread-b5",
            "turns": [{"steps": [
                {"kind": "command_approval", "id": "CMD_B5A", "itemId": "item-b5a",
                 "command": "echo a", "reason": "r", "await": True,
                 "write_file": "b5a.txt", "write_content": "a"},
                {"kind": "file_change_approval", "id": "FILE_B5B", "itemId": "item-b5b",
                 "paths": ["b.txt"], "reason": "r", "await": True,
                 "write_file": "b5b.txt", "write_content": "b"},
                {"kind": "unknown_request", "id": "UNK_B5", "method": "item/permissions/requestApproval",
                 "params": {"grantRoot": "/"}, "await": True},
            ]}],
        }
        bridge, _ = self.launch(scenario)
        bridge.send("go")

        a_msg = self.wait_until(lambda: self.card_for_action("echo a"), what="B5 A card")
        self.decide(a_msg["id"], approved=True)
        self.wait_until(lambda: self.decision_for("CMD_B5A") == "accept", what="B5 A accept")

        b_msg = self.wait_until(lambda: self.card_for_action("Change files: b.txt"), what="B5 B card")
        self.decide(b_msg["id"], approved=False)
        self.wait_until(lambda: self.decision_for("FILE_B5B") == "cancel", what="B5 B decline stops the job")
        self.wait_until(lambda: self.decision_for("UNK_B5") == "error", what="B5 unknown error")

        raw = json.dumps(self.load_record())
        for forbidden in ("acceptForSession", "acceptWithExecpolicyAmendment", "amendment"):
            self.assertNotIn(forbidden, raw)
        for entry in self.load_record():
            if "method" in entry:
                continue
            if "result" in entry and isinstance(entry["result"], dict):
                self.assertIn(entry["result"].get("decision"), ("accept", "decline", "cancel"))

    # -- B6 ----------------------------------------------------------------

    def test_b6_unknown_requests_get_error_not_result(self):
        methods = [
            "item/permissions/requestApproval",
            "execCommandApproval",
            "applyPatchApproval",
            "someElicitation",
        ]
        steps = []
        for i, method in enumerate(methods, start=1):
            steps.append({
                "kind": "unknown_request",
                "id": "UNK_B6_" + str(i),
                "method": method,
                "params": {"threadId": "thread-b6", "some": "value"},
                "await": True,
            })
        scenario = {"thread_id": "thread-b6", "turns": [{"steps": steps}]}
        bridge, _ = self.launch(scenario)
        bridge.send("go")
        for i in range(1, 5):
            rid = "UNK_B6_" + str(i)
            self.wait_until(lambda rid=rid: self.decision_for(rid) == "error", what=rid + " error")
            entry = self.response_entry(rid)
            self.assertIn("error", entry)
            self.assertNotIn("result", entry)
            self.assertEqual(entry["error"].get("code"), -32601)

    # -- B7 ----------------------------------------------------------------

    def test_b7_agent_message_posted_reasoning_and_blank_never_posted(self):
        scenario = {
            "thread_id": "thread-b7",
            "turns": [{"steps": [
                {"kind": "say", "text": "visible output"},
                {"kind": "reasoning", "text": "internal thinking"},
                {"kind": "say", "text": "   "},
            ]}],
        }
        bridge, _ = self.launch(scenario)
        bridge.send("go")
        self.wait_until(lambda: "Codex finished" in self.codex_status_texts(), what="B7 finished")

        says = [m for m in self.messages() if m.get("agent") == "codex" and m.get("kind") == "say"]
        self.assertEqual([m["text"] for m in says], ["visible output"])
        joined = json.dumps(self.messages())
        self.assertNotIn("internal thinking", joined)

    # -- B8 ----------------------------------------------------------------

    def test_b8_turn_completed_and_error_notification_status(self):
        scenario = {
            "thread_id": "thread-b8",
            "turns": [{"steps": [
                {"kind": "say", "text": "ok"},
                {"kind": "error", "message": "The model hit a wall"},
            ]}],
        }
        bridge, _ = self.launch(scenario)
        bridge.send("go")
        self.wait_until(lambda: "Codex finished" in self.codex_status_texts(), what="B8 finished")
        self.wait_until(lambda: "The model hit a wall" in self.codex_status_texts(), what="B8 error status")
        self.assertEqual(self.codex_status_texts().count("Codex finished"), 1)
        self.assertEqual(self.codex_status_texts().count("The model hit a wall"), 1)

    # -- B9 ----------------------------------------------------------------

    def test_b9_crash_marks_crashed_and_pending_card_is_dead(self):
        scenario = {
            "thread_id": "thread-b9",
            "turns": [{"steps": [
                {"kind": "command_approval", "id": "CMD_B9", "itemId": "item-b9",
                 "command": "echo crash", "reason": "will crash", "await": False,
                 "write_file": "crash.txt", "write_content": "x"},
                {"kind": "crash", "exit_code": 3},
            ]}],
        }
        bridge, _ = self.launch(scenario)
        bridge.send("go")
        card_msg = self.wait_until(lambda: self.card_for_action("echo crash"), what="B9 card")
        self.wait_until(lambda: bridge.status().get("state") == "crashed", what="B9 crashed")
        self.wait_until(lambda: "Codex stopped unexpectedly" in self.codex_status_texts(), what="B9 crash status")

        # Deciding the dead card must not raise and must write nothing to the process.
        self.decide(card_msg["id"], approved=True)
        time.sleep(0.5)
        self.assertIsNone(self.response_entry("CMD_B9"))
        self.assertFalse((self.ws / "crash.txt").exists())
        self.assertEqual(bridge.status().get("state"), "crashed")

    # -- B10 ----------------------------------------------------------------

    def test_b10_send_while_busy_queues_in_fifo_order(self):
        scenario = {
            "thread_id": "thread-b10",
            "turns": [
                {"steps": [
                    {"kind": "command_approval", "id": "CMD_B10", "itemId": "item-b10",
                     "command": "echo first", "reason": "block", "await": True,
                     "write_file": "first.txt", "write_content": "one"},
                ]},
                {"steps": [{"kind": "say", "text": "second output"}]},
                {"steps": [{"kind": "say", "text": "third output"}]},
            ],
        }
        bridge, _ = self.launch(scenario)
        bridge.send("first turn")

        card_msg = self.wait_until(lambda: self.card_for_action("echo first"), what="B10 card")
        # The turn is now running and awaiting a decision.
        bridge.send("second turn")
        bridge.send("third turn")
        self.wait_until(
            lambda: self.codex_status_texts().count("Codex is busy - your message is queued") >= 2,
            what="B10 busy statuses",
        )

        self.decide(card_msg["id"], approved=True)
        self.wait_until(lambda: (self.ws / "first.txt").exists(), what="B10 first file")
        self.wait_until(lambda: self.turn_inputs() == ["first turn", "second turn", "third turn"], what="B10 FIFO")
        self.wait_until(
            lambda: any(m.get("kind") == "say" and m.get("text") == "third output" for m in self.messages()),
            what="B10 third output",
        )
        says = [m["text"] for m in self.messages() if m.get("kind") == "say"]
        self.assertIn("second output", says)
        self.assertIn("third output", says)

    # -- B11 ----------------------------------------------------------------

    def test_b11_child_env_secrets_never_reach_the_stream(self):
        env = dict(os.environ)
        env["OHM_TEST_TOKEN"] = SECRET_TOKEN
        env["OHM_TEST_KEY"] = SECRET_KEY
        env["OHM_TEST_SECRET"] = SECRET_SECRET

        scenario = {
            "thread_id": "thread-b11",
            "turns": [{"steps": [
                {"kind": "say", "text": "${ENV:OHM_TEST_TOKEN}"},
                {"kind": "command_approval", "id": "CMD_B11", "itemId": "item-b11",
                 "command": "echo ${ENV:OHM_TEST_KEY}",
                 "reason": "needs ${ENV:OHM_TEST_SECRET}", "await": True,
                 "write_file": "b11.txt", "write_content": "done"},
                {"kind": "error", "message": "boom ok? ${ENV:OHM_TEST_TOKEN}"},
            ]}],
        }
        bridge, _ = self.launch(scenario, env=env)
        bridge.send("go")

        card_msg = self.wait_until(lambda: self.card_for_action("echo [REDACTED]"), what="B11 redacted card")

        # The say happened first and must be exactly the redacted secret.
        self.wait_until(
            lambda: any(m.get("kind") == "say" and m.get("text") == "[REDACTED]" for m in self.messages()),
            what="B11 redacted say",
        )

        self.decide(card_msg["id"], approved=True)
        self.wait_until(lambda: self.decision_for("CMD_B11") == "accept", what="B11 accept")
        self.wait_until(lambda: any(m.get("kind") == "status" and "[REDACTED]" in m.get("text", "") for m in self.messages()), what="B11 redacted status")

        snapshot = json.dumps(self.messages())
        for secret in (SECRET_TOKEN, SECRET_KEY, SECRET_SECRET):
            self.assertNotIn(secret, snapshot)

        self.assertIn("echo [REDACTED]", card_msg["card"]["exact_action"])
        self.assertIn("needs [REDACTED]", card_msg["card"]["why_stopped"])
        self.assertGreaterEqual(snapshot.count("[REDACTED]"), 3)

    # -- B12 ----------------------------------------------------------------

    def test_b12_two_outstanding_cards_are_decided_by_jsonrpc_id(self):
        scenario = {
            "thread_id": "thread-b12",
            "turns": [{"steps": [
                {"kind": "command_approval", "id": "CMD_B12_A", "itemId": "item-b12a",
                 "command": "echo alpha", "reason": "rA", "await": False,
                 "write_file": "alpha.txt", "write_content": "A"},
                {"kind": "command_approval", "id": "CMD_B12_B", "itemId": "item-b12b",
                 "command": "echo beta", "reason": "rB", "await": False,
                 "write_file": "beta.txt", "write_content": "B"},
            ]}],
        }
        bridge, _ = self.launch(scenario)
        bridge.send("go")

        alpha = self.wait_until(lambda: self.card_for_action("echo alpha"), what="B12 alpha card")
        beta = self.wait_until(lambda: self.card_for_action("echo beta"), what="B12 beta card")

        self.decide(alpha["id"], approved=True)
        self.wait_until(lambda: self.decision_for("CMD_B12_A") == "accept", what="B12 A accept")
        self.wait_until(lambda: (self.ws / "alpha.txt").exists(), what="B12 alpha file")
        self.assertIsNone(self.response_entry("CMD_B12_B"))

        self.decide(beta["id"], approved=False)
        self.wait_until(lambda: self.decision_for("CMD_B12_B") == "cancel", what="B12 B decline stops the job")
        self.assertFalse((self.ws / "beta.txt").exists())

    # -- B13 ----------------------------------------------------------------

    def test_b13_no_shell_and_default_command_uses_shutil_which(self):
        codex_path = r"C:\Program Files\Codex\codex.cmd"
        calls = []
        real_popen = subprocess.Popen

        def spy_popen(*args, **kwargs):
            calls.append((args, kwargs))
            raise RuntimeError("captured Popen call")

        with mock.patch.object(shutil, "which", return_value=codex_path) as m_which, \
                mock.patch.object(subprocess, "Popen", spy_popen):
            bridge = CodexBridge(self.server, cwd=str(self.ws))
            self.bridges.append(bridge)
            with self.assertRaises(RuntimeError):
                bridge.start()

        m_which.assert_any_call("codex")
        self.assertTrue(calls)
        # 2026-11-28: a `codex login status` check now runs before app-server (sign-in message), so app-server is
        # no longer necessarily the FIRST launch. The intent is unchanged and now covers every launch: found via
        # shutil.which, never through a shell.
        self.assertIn([codex_path, "app-server"], [_cmd_from(c) for c in calls])
        for c in calls:
            self.assertEqual(_cmd_from(c)[0], codex_path)
            self.assertFalse(c[1].get("shell", False))


if __name__ == "__main__":
    unittest.main()
