"""Checks say messages attach diffs only when requested and advance the diff base."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from alnoe.agent_door import AgentDoor
from alnoe.server import AlnoeServer

HAVE_GIT = shutil.which("git") is not None


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    ).stdout


def _make_repo() -> Path:
    root = Path(tempfile.mkdtemp(prefix="s24_door_"))
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "t")
    _git(root, "config", "core.autocrlf", "false")
    (root / "notes.txt").write_text("alpha\nbeta\n", encoding="utf-8", newline="\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _door_post(door: AgentDoor, path: str, body: dict, token: str):
    req = urllib.request.Request(
        f"http://127.0.0.1:{door.port}{path}",
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        data=json.dumps(body).encode("utf-8"),
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


@unittest.skipUnless(HAVE_GIT, "git not on PATH")
class TestDoorSayDiff(unittest.TestCase):
    def setUp(self):
        self.repo = _make_repo()
        self.state = Path(tempfile.mkdtemp(prefix="s24_door_state_"))
        self.srv = AlnoeServer(host="127.0.0.1", port=0, project_dir=str(self.repo))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.door = AgentDoor(self.srv, self.state, port=0)
        self.door.start()
        self.addCleanup(self.door.stop)
        self.token = self.door.token_path.read_text(encoding="utf-8").strip()

    def test_w4_say_with_diff_true_attaches_diff_and_advances_base(self):
        self.srv.mark_turn_start("claude")
        (self.repo / "notes.txt").write_text("alpha\nBETA\ngamma\n", encoding="utf-8", newline="\n")

        status, resp = _door_post(
            self.door,
            "/agent/say",
            {"agent": "claude", "text": "Updated notes", "diff": True},
            self.token,
        )
        self.assertEqual(status, 200, resp)
        msg = next(m for m in self.srv.stream.list_messages() if m["id"] == resp["id"])
        self.assertEqual(msg["text"], "Updated notes")
        self.assertIn("diff", msg)
        self.assertEqual([f["path"] for f in msg["diff"]["files"]], ["notes.txt"])
        self.assertEqual((msg["diff"]["added"], msg["diff"]["removed"]), (2, 1))

        # Base moved: a second diff=True with no new edits attaches no diff
        status2, resp2 = _door_post(
            self.door,
            "/agent/say",
            {"agent": "claude", "text": "No further edits", "diff": True},
            self.token,
        )
        self.assertEqual(status2, 200, resp2)
        msg2 = next(m for m in self.srv.stream.list_messages() if m["id"] == resp2["id"])
        self.assertNotIn("diff", msg2)

    def test_w4_say_without_diff_flag_never_attaches_diff(self):
        self.srv.mark_turn_start("agy")
        (self.repo / "notes.txt").write_text("changed\n", encoding="utf-8", newline="\n")

        status, resp = _door_post(
            self.door,
            "/agent/say",
            {"agent": "agy", "text": "Just checking in"},
            self.token,
        )
        self.assertEqual(status, 200, resp)
        msg = next(m for m in self.srv.stream.list_messages() if m["id"] == resp["id"])
        self.assertNotIn("diff", msg)


if __name__ == "__main__":
    unittest.main()
