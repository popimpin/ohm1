"""Checks targeted agent-to-agent messages, redaction, delivery, and bridging."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

from alnoe.server import AlnoeServer
from tests.test_local_agent_door import _http


class _FakeBridge:
    def __init__(self):
        self.sent = []
        self.got = threading.Event()

    def send(self, text):
        self.sent.append(text)
        self.got.set()


class _Case(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp(prefix="ohm1_x22_"))
        self.srv = AlnoeServer(host="127.0.0.1", port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.door = self._door()
        self.token = self.door.token_path.read_text(encoding="utf-8").strip()

    def _door(self):
        from alnoe.agent_door import AgentDoor
        door = AgentDoor(self.srv, self.state, port=0)
        door.start()
        self.addCleanup(door.stop)
        return door

    def say(self, body, door=None):
        return _http(door or self.door, "POST", "/agent/say", body, self.token)

    def inbox(self, agent, wait=0, door=None):
        code, got = _http(door or self.door, "GET", f"/agent/inbox?agent={agent}&wait={wait}", None, self.token)
        self.assertEqual(code, 200)
        return got["messages"]


class TestAddressing(_Case):
    def test_say_to_another_agent_is_targeted_and_on_the_thread(self):
        code, got = self.say({"agent": "claude", "to": "agy", "text": "agy, run the tests"})
        self.assertEqual(code, 200)
        msg = next(m for m in self.srv.stream.list_messages() if m["id"] == got["id"])
        self.assertEqual((msg["agent"], msg["kind"], msg["target_agent"]), ("claude", "say", "agy"))
        self.assertEqual(msg["text"], "agy, run the tests")

    def test_unknown_or_self_target_is_refused(self):
        before = len(self.srv.stream.list_messages())
        for to in ("nobody", "claude"):
            with self.subTest(to=to):
                code, _ = self.say({"agent": "claude", "to": to, "text": "hello"})
                self.assertEqual(code, 400)
        self.assertEqual(len(self.srv.stream.list_messages()), before)       # nothing posted

    def test_say_without_to_is_unchanged(self):
        _, got = self.say({"agent": "claude", "text": "done"})
        msg = next(m for m in self.srv.stream.list_messages() if m["id"] == got["id"])
        self.assertIsNone(msg.get("target_agent"))
        self.assertEqual(self.inbox("agy"), [])                              # not delivered to anyone

    def test_targeted_text_is_redacted(self):
        secret = "sk-ant-" + "a" * 40
        _, got = self.say({"agent": "claude", "to": "agy", "text": f"key {secret}"})
        msg = next(m for m in self.srv.stream.list_messages() if m["id"] == got["id"])
        self.assertNotIn(secret, msg["text"])
        self.assertTrue(all(secret not in m["text"] for m in self.inbox("agy")))


class TestInbox(_Case):
    def test_agent_message_reaches_only_its_target_once_with_from(self):
        self.say({"agent": "claude", "to": "agy", "text": "for agy"})
        self.say({"agent": "claude", "to": "codex", "text": "for codex"})
        got = self.inbox("agy")
        self.assertEqual([(m["text"], m["from"]) for m in got], [("for agy", "claude")])
        self.assertEqual(self.inbox("agy"), [])                              # delivered once
        self.assertEqual([m["text"] for m in self.inbox("codex")], ["for codex"])
        self.assertEqual(self.inbox("claude"), [])                           # never its own

    def test_person_and_agent_messages_interleave_oldest_first(self):
        s = self.srv.stream
        s.reply("@agy from the person", target_agent="agy", shown_target="agy")
        self.say({"agent": "codex", "to": "agy", "text": "from codex"})
        s.reply("@agy person again", target_agent="agy", shown_target="agy")
        got = self.inbox("agy")
        self.assertEqual([(m["text"], m["from"]) for m in got],
                         [("@agy from the person", "person"), ("from codex", "codex"),
                          ("@agy person again", "person")])
        self.assertTrue(all({"id", "text", "ts", "from"} <= set(m) for m in got))

    def test_inbox_long_polls_for_an_agent_message(self):
        threading.Timer(1.0, lambda: self.say({"agent": "claude", "to": "codex", "text": "later"})).start()
        t0 = time.time()
        got = self.inbox("codex", wait=10)
        self.assertEqual([m["text"] for m in got], ["later"])
        self.assertLess(time.time() - t0, 5)

    def test_a_restarted_door_does_not_replay_old_agent_messages(self):
        self.say({"agent": "claude", "to": "agy", "text": "old"})
        self.door.stop()
        door2 = self._door()
        self.assertEqual(self.inbox("agy", door=door2), [])
        self.say({"agent": "claude", "to": "agy", "text": "new"}, door=door2)
        self.assertEqual([m["text"] for m in self.inbox("agy", door=door2)], ["new"])


class TestBridgeAndNoGate(_Case):
    def test_bridged_target_gets_the_message_with_its_sender(self):
        bridge = _FakeBridge()
        self.srv.register_bridge("agy", bridge)
        code, _ = self.say({"agent": "claude", "to": "agy", "text": "check the build"})
        self.assertEqual(code, 200)
        self.assertTrue(bridge.got.wait(5))
        self.assertEqual(bridge.sent, ["[from claude] check the build"])

    def test_untargeted_say_does_not_reach_the_bridge(self):
        bridge = _FakeBridge()
        self.srv.register_bridge("agy", bridge)
        self.say({"agent": "claude", "text": "just to the phone"})
        self.assertFalse(bridge.got.wait(1))

    def test_a_failing_bridge_does_not_fail_the_send(self):
        class Broken:
            def send(self, text):
                raise RuntimeError("agy window not found")
        self.srv.register_bridge("agy", Broken())
        code, _ = self.say({"agent": "claude", "to": "agy", "text": "hello"})
        self.assertEqual(code, 200)

    def test_the_exchange_creates_no_approval_card(self):
        self.say({"agent": "claude", "to": "agy", "text": "delete the build folder"})
        kinds = [m["kind"] for m in self.srv.stream.list_messages()]
        self.assertNotIn("approval_card", kinds)


if __name__ == "__main__":
    unittest.main()
