"""Checks loopback agent door auth, messaging, approvals, and inbox polling."""
from __future__ import annotations

import json
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from alnoe.server import AlnoeServer


def _http(door, method, path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"http://127.0.0.1:{door.port}{path}", method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


class _Case(unittest.TestCase):
    def setUp(self):
        from alnoe.agent_door import AgentDoor
        self.state = Path(tempfile.mkdtemp(prefix="ohm1_door_"))
        self.srv = AlnoeServer(host="127.0.0.1", port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.door = AgentDoor(self.srv, self.state, port=0)
        self.door.start()
        self.addCleanup(self.door.stop)
        self.token = self.door.token_path.read_text(encoding="utf-8").strip()

    def card(self, **over):
        body = {"agent": "claude", "tool": "Bash", "readable_action": "Remove-Item build -Recurse",
                "exact_action": '{"tool":"Bash","input":{"command":"Remove-Item build -Recurse"}}',
                "why": "Claude wants to run a command", "target": "this PC: demo"}
        body.update(over)
        return _http(self.door, "POST", "/agent/card", body, self.token)


class TestDoorSecurity(_Case):
    def test_loopback_only(self):
        from alnoe.agent_door import AgentDoor
        for host in ("0.0.0.0", "192.168.1.10", "100.64.1.2"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                AgentDoor(self.srv, self.state, host=host, port=0)

    def test_token_file_is_long_and_private(self):
        self.assertGreaterEqual(len(self.token), 32)
        import os
        from alnoe.agent_door import AgentDoor
        fresh = Path(tempfile.mkdtemp(prefix="ohm1_door2_"))
        if os.name == "nt":
            # loosen the folder first, or a never-restricted file inherits the temp dir's privacy (vacuous pass)
            subprocess.run(["icacls", str(self.state), "/grant", "*S-1-5-32-545:(OI)(CI)R"], check=True, capture_output=True)
            subprocess.run(["icacls", str(fresh), "/grant", "*S-1-5-32-545:(OI)(CI)R"], check=True, capture_output=True)
            d = AgentDoor(self.srv, fresh, port=0)
            out = subprocess.run(["icacls", str(d.token_path)], capture_output=True, text=True, errors="replace").stdout
            for broad in ("Everyone", "BUILTIN\\Users", "Authenticated Users"):
                self.assertNotIn(broad, out)
        else:
            import stat
            old_umask = os.umask(0o022)
            self.addCleanup(os.umask, old_umask)
            d = AgentDoor(self.srv, fresh, port=0)
            self.assertEqual(stat.S_IMODE(d.token_path.stat().st_mode), 0o600)

    def test_token_survives_a_restart(self):
        from alnoe.agent_door import AgentDoor
        again = AgentDoor(self.srv, self.state, port=0)
        self.assertEqual(again.token_path.read_text(encoding="utf-8").strip(), self.token)

    def test_every_route_refuses_without_the_token(self):
        for method, path, body in (("POST", "/agent/say", {"agent": "claude", "text": "x"}),
                                   ("POST", "/agent/card", {"agent": "claude"}),
                                   ("GET", "/agent/decision?card_id=x", None),
                                   ("GET", "/agent/inbox?agent=claude", None)):
            for token in (None, "", "wrong-token-value-that-is-long-enough-1234"):
                with self.subTest(path=path, token=token):
                    self.assertEqual(_http(self.door, method, path, body, token)[0], 401)
        self.assertEqual(self.srv.stream.list_messages(), [])          # nothing got through

    def test_unknown_agent_is_refused(self):
        code, _ = _http(self.door, "POST", "/agent/say", {"agent": "not-an-agent", "text": "x"}, self.token)
        self.assertEqual(code, 400)


class TestSayAndCards(_Case):
    def test_say_posts_to_the_phone_thread_redacted(self):
        code, _ = _http(self.door, "POST", "/agent/say",
                        {"agent": "claude", "text": "Done. Bearer abcdefghijklmnopqrstuvwxyz123456"}, self.token)
        self.assertEqual(code, 200)
        (m,) = self.srv.stream.list_messages()
        self.assertEqual((m["agent"], m["kind"]), ("claude", "say"))
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz123456", m["text"])

    def test_card_is_readable_and_waits(self):
        code, body = self.card()
        self.assertEqual(code, 200, body)
        cards = [m for m in self.srv.stream.list_messages() if m.get("kind") == "approval_card"]
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["agent"], "claude")
        self.assertEqual(cards[0]["card"]["readable_action"], "Remove-Item build -Recurse")
        self.assertIn("Remove-Item build -Recurse", cards[0]["card"]["headline"])
        self.assertEqual(cards[0]["card"]["risk"], "high")                       # risk inferred from the readable action
        code, d = _http(self.door, "GET", f"/agent/decision?card_id={body['card_id']}&wait=0", None, self.token)
        self.assertEqual((code, d["status"]), (200, "pending"))

    def test_approved_once_then_used(self):
        _, body = self.card()
        msg = next(m for m in self.srv.stream.list_messages() if m.get("kind") == "approval_card")
        self.srv.stream.decide_card(msg["id"], approved=True, broker=self.srv.broker)
        first = _http(self.door, "GET", f"/agent/decision?card_id={body['card_id']}&wait=0", None, self.token)[1]
        second = _http(self.door, "GET", f"/agent/decision?card_id={body['card_id']}&wait=0", None, self.token)[1]
        self.assertEqual(first["status"], "approved")
        self.assertEqual(second["status"], "used")                               # single use: never approves twice

    def test_declined(self):
        _, body = self.card()
        msg = next(m for m in self.srv.stream.list_messages() if m.get("kind") == "approval_card")
        self.srv.stream.decide_card(msg["id"], approved=False, broker=self.srv.broker)
        d = _http(self.door, "GET", f"/agent/decision?card_id={body['card_id']}&wait=0", None, self.token)[1]
        self.assertEqual(d["status"], "declined")

    def test_decision_long_polls_until_the_person_decides(self):
        _, body = self.card()
        msg = next(m for m in self.srv.stream.list_messages() if m.get("kind") == "approval_card")
        threading.Timer(1.0, lambda: self.srv.stream.decide_card(msg["id"], approved=True, broker=self.srv.broker)).start()
        t0 = time.time()
        d = _http(self.door, "GET", f"/agent/decision?card_id={body['card_id']}&wait=10", None, self.token)[1]
        self.assertEqual(d["status"], "approved")
        self.assertLess(time.time() - t0, 5)

    def test_unknown_card_is_not_approved(self):
        d = _http(self.door, "GET", "/agent/decision?card_id=card_fabricated123&wait=0", None, self.token)
        self.assertIn(d[0], (200, 404))
        self.assertNotEqual(d[1].get("status"), "approved")

    def test_card_needs_an_action(self):
        code, _ = self.card(readable_action="", exact_action="")
        self.assertEqual(code, 400)


class TestInbox(_Case):
    def test_phone_replies_to_claude_arrive_once_in_order(self):
        s = self.srv.stream
        s.reply("@claude first", target_agent="claude", shown_target="claude")
        s.reply("@agy not for claude", target_agent="agy", shown_target="agy")
        s.reply("@claude second", target_agent="claude", shown_target="claude")
        code, first = _http(self.door, "GET", "/agent/inbox?agent=claude&wait=0", None, self.token)
        self.assertEqual(code, 200)
        self.assertEqual([m["text"] for m in first["messages"]], ["@claude first", "@claude second"])
        again = _http(self.door, "GET", "/agent/inbox?agent=claude&wait=0", None, self.token)[1]
        self.assertEqual(again["messages"], [])                                  # delivered once

    def test_inbox_long_polls(self):
        threading.Timer(1.0, lambda: self.srv.stream.reply("@claude later", target_agent="claude",
                                                           shown_target="claude")).start()
        t0 = time.time()
        got = _http(self.door, "GET", "/agent/inbox?agent=claude&wait=10", None, self.token)[1]
        self.assertEqual([m["text"] for m in got["messages"]], ["@claude later"])
        self.assertLess(time.time() - t0, 5)


class TestAppStartsTheDoor(unittest.TestCase):
    def test_app_controller_runs_the_door_with_the_server(self):
        from alnoe.app_core import AppController
        state = Path(tempfile.mkdtemp(prefix="ohm1_app_door_"))
        c = AppController(state, port=0)
        c.set_mode("local")
        c.start()
        self.addCleanup(c.stop)
        self.assertTrue((state / "agent_token").exists())
        # the mod runs in another process: it finds the door through this file while Ohm1 PC runs
        info = json.loads((state / "agent_door.json").read_text(encoding="utf-8"))
        self.assertIsInstance(info["port"], int)
        self.assertNotIn("token", json.dumps(info).lower())                     # the secret stays in its own file
        c.stop()
        self.assertFalse((state / "agent_door.json").exists())


if __name__ == "__main__":
    unittest.main()
