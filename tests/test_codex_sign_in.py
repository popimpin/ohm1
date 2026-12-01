"""Checks Codex sign-in detection, messaging, and error pass-through behavior."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from alnoe.server import AlnoeServer

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "fake_codex_appserver.py"
RAW_401 = ("unexpected status 401 Unauthorized: Missing bearer or basic authentication in header, url: "
           "https://api.openai.com/v1/responses, cf-ray: 0000-XXX, request id: req_0000")


class _Base(unittest.TestCase):
    def setUp(self):
        self.srv = AlnoeServer(host="127.0.0.1", port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.root = Path(tempfile.mkdtemp(prefix="cx_signin_"))
        self.ws = self.root / "ws"
        self.ws.mkdir()

    def texts(self):
        return [str(m.get("text")) for m in self.srv.stream.list_messages() if m.get("agent") == "codex"]

    def bridge(self, **kw):
        from alnoe.bridge.codex_appserver import CodexBridge
        b = CodexBridge(self.srv, cwd=str(self.ws), **kw)
        self.addCleanup(b.stop)
        return b


class TestSignedOut(_Base):
    def test_signed_out_codex_is_not_started_and_says_so_once(self):
        marker = self.root / "spawned"
        spy = [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('x')"]
        b = self.bridge(command=spy, login_check=lambda: False)
        st = b.start()
        self.assertEqual(st["state"], "needs_login")
        self.assertFalse(marker.exists(), "codex app-server must not be started while signed out")
        from alnoe.bridge.codex_appserver import SIGN_IN_LINE
        self.assertIn("codex login", SIGN_IN_LINE)
        self.assertEqual(self.texts().count(SIGN_IN_LINE), 1)

    def test_a_message_while_signed_out_gets_the_line_not_a_turn(self):
        from alnoe.bridge.codex_appserver import SIGN_IN_LINE
        b = self.bridge(command=[sys.executable, "-c", "pass"], login_check=lambda: False)
        b.start()
        b.send("do something")
        self.assertEqual(self.texts().count(SIGN_IN_LINE), 2)
        self.assertEqual(b.status()["state"], "needs_login")

    def test_signed_in_starts_normally(self):
        sc, rec = self.root / "s.json", self.root / "r.json"
        sc.write_text(json.dumps({"thread_id": "t", "turns": []}), encoding="utf-8")
        b = self.bridge(command=[sys.executable, str(FIXTURE), str(sc), str(rec)], login_check=lambda: True)
        self.assertEqual(b.start()["state"], "ready")

    def test_no_login_check_given_with_a_custom_command_means_no_check(self):
        # existing callers (tests, fake app-servers) pass `command` and must behave as before
        sc, rec = self.root / "s.json", self.root / "r.json"
        sc.write_text(json.dumps({"thread_id": "t", "turns": []}), encoding="utf-8")
        b = self.bridge(command=[sys.executable, str(FIXTURE), str(sc), str(rec)])
        self.assertEqual(b.start()["state"], "ready")


class TestErrorsDuringATurn(_Base):
    def _b(self):
        return self.bridge(command=[sys.executable, "-c", "pass"], login_check=lambda: True)

    def test_401_becomes_the_sign_in_line_without_server_noise(self):
        from alnoe.bridge.codex_appserver import SIGN_IN_LINE
        b = self._b()
        b._handle_notification({"method": "error", "params": {"error": {"message": RAW_401}}})
        b._handle_notification({"method": "error", "params": {"error": {"message": RAW_401}}})
        joined = "\n".join(self.texts())
        self.assertEqual(self.texts().count(SIGN_IN_LINE), 1, "say it once, not per retry")
        for noise in ("401", "api.openai.com", "request id", "cf-ray", "bearer"):
            self.assertNotIn(noise, joined)

    def test_reconnecting_is_shown_once_per_turn(self):
        b = self._b()
        for i in range(1, 6):
            b._handle_notification({"method": "error", "params": {"error": {"message": f"Reconnecting... {i}/5"}}})
        self.assertEqual(sum(1 for t in self.texts() if t.startswith("Reconnecting")), 1)
        b._handle_notification({"method": "turn/completed", "params": {}})
        b._handle_notification({"method": "error", "params": {"error": {"message": "Reconnecting... 1/5"}}})
        self.assertEqual(sum(1 for t in self.texts() if t.startswith("Reconnecting")), 2, "a new turn may say it again")

    def test_other_errors_still_pass_through(self):
        b = self._b()
        b._handle_notification({"method": "error", "params": {"error": {"message": "Disk is full"}}})
        self.assertIn("Disk is full", self.texts())


if __name__ == "__main__":
    unittest.main()
