"""Checks replies when target agent is absent, running, or misconfigured."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from alnoe.server import AlnoeServer, _sign_key
from tests.test_sessions_http_usage import _signed_request


class _Base(unittest.TestCase):
    def setUp(self, project_dir=None):
        self.state = Path(tempfile.mkdtemp(prefix="absent_"))
        self.srv = AlnoeServer(host="127.0.0.1", port=0, devices_path=self.state / "devices.json",
                               project_dir=project_dir)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        qr = json.loads(self.srv.qr_store.issue_qr_payload(f"http://127.0.0.1:{self.srv.server_port}"))
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_port}/pair/claim", method="POST",
                                     headers={"Content-Type": "application/json"},
                                     data=json.dumps({"bootstrap_nonce": qr["bootstrap_nonce"],
                                                      "device_name": "Phone"}).encode())
        with urllib.request.urlopen(req, timeout=10) as r:
            p = json.loads(r.read())
        self.dev, self.key = p["device_id"], _sign_key(p["device_key"])

    def reply(self, agent, text="create hello.txt"):
        return _signed_request(self.srv, "POST", "/reply", self.dev, self.key, {"text": text, "target_agent": agent})

    def from_agent(self, agent):
        return [m for m in self.srv.stream.list_messages() if m.get("agent") == agent and m.get("sender") != "person"]


class TestNoBridge(_Base):
    def test_codex_without_a_project_folder_explains_itself(self):
        st, _ = self.reply("codex")
        self.assertEqual(st, 200)
        got = [str(m.get("text")) for m in self.from_agent("codex")]
        self.assertEqual(len(got), 1, got)
        self.assertIn("isn't running", got[0])
        self.assertIn("project folder", got[0])

    def test_another_absent_agent_gets_a_plain_not_running_line(self):
        self.reply("agy")
        got = [str(m.get("text")) for m in self.from_agent("agy")]
        self.assertEqual(len(got), 1, got)
        self.assertIn("isn't running on this PC", got[0])

    def test_running_agent_gets_the_message_and_no_warning(self):
        sent = []

        class Fake:
            def send(self, text):
                sent.append(text)

        self.srv.register_bridge("codex", Fake())
        self.reply("codex", "hello")
        deadline = time.time() + 5
        while not sent and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(sent, ["hello"])
        self.assertFalse(any("isn't running" in str(m.get("text")) for m in self.from_agent("codex")))


class TestCodexWithFolderButNotStarted(_Base):
    def setUp(self):
        super().setUp(project_dir=tempfile.mkdtemp(prefix="absent_proj_"))

    def test_codex_with_a_folder_but_no_bridge_does_not_blame_the_folder(self):
        self.reply("codex")
        got = [str(m.get("text")) for m in self.from_agent("codex")]
        self.assertEqual(len(got), 1, got)
        self.assertIn("isn't running", got[0])
        self.assertNotIn("project folder", got[0])


if __name__ == "__main__":
    unittest.main()
