"""Checks result lines, file-change summaries, plan updates, and redaction."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from alnoe.server import AlnoeServer

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "fake_codex_appserver.py"
PS = '"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command "Get-Content notes.txt"'


def _wait(pred, timeout=10.0, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out waiting for " + what)


class _Case(unittest.TestCase):
    def setUp(self):
        self.srv = AlnoeServer(host="127.0.0.1", port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.root = Path(tempfile.mkdtemp())
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.bridges = []
        self.addCleanup(lambda: [b.stop() for b in self.bridges])

    def run_turns(self, *turns, env=None):
        from alnoe.bridge.codex_appserver import CodexBridge
        sc, rec = self.root / "s.json", self.root / "r.json"
        sc.write_text(json.dumps({"thread_id": "t", "turns": [{"steps": t} for t in turns]}), encoding="utf-8")
        kw = {"env": env} if env else {}
        b = CodexBridge(self.srv, cwd=str(self.ws), command=[sys.executable, str(FIXTURE), str(sc), str(rec)], **kw)
        self.bridges.append(b)
        b.start()
        for i in range(len(turns)):
            b.send(f"turn {i}")
            _wait(lambda i=i: self.texts("status").count("Codex finished") >= i + 1, what=f"turn {i} finished")
        return b

    def msgs(self, kind):
        return [m for m in self.srv.stream.list_messages() if m.get("kind") == kind]

    def texts(self, kind):
        return [m["text"] for m in self.msgs(kind)]


class TestCommandResults(_Case):
    def test_success_line_tail_and_full(self):
        out = "\n".join(f"line {i}" for i in range(1, 61)) + "\n\n"
        self.run_turns([{"kind": "command_completed", "command": PS, "output": out, "exit_code": 0,
                         "duration_ms": 1234, "status": "completed",
                         "commandActions": [{"type": "read", "command": "Get-Content notes.txt", "name": "notes.txt",
                                             "path": "notes.txt"}]}])
        (m,) = self.msgs("result")
        self.assertEqual(m["agent"], "codex")
        self.assertEqual(m["text"], "Ran: Get-Content notes.txt · exit 0 · 1.2 s")
        r = m["result"]
        self.assertEqual(r["type"], "command")
        self.assertEqual(r["tail"], ["line 58", "line 59", "line 60"])
        self.assertEqual(len(r["full"]), 40)
        self.assertEqual(r["full"][-1], "line 60")
        self.assertEqual((r["exit_code"], r["duration_ms"]), (0, 1234))

    def test_failed_and_nonzero_exit_say_failed(self):
        self.run_turns([{"kind": "command_completed", "command": "git push", "output": "rejected\n", "exit_code": 1,
                         "duration_ms": 500, "status": "failed"}])
        self.assertEqual(self.texts("result"), ["Failed: git push · exit 1 · 0.5 s"])

    def test_completed_with_nonzero_exit_says_failed(self):
        self.run_turns([{"kind": "command_completed", "command": "python t.py", "output": "x", "exit_code": 2,
                         "duration_ms": 100, "status": "completed"}])
        self.assertTrue(self.texts("result")[0].startswith("Failed: python t.py · exit 2"))

    def test_declined_and_in_progress_get_no_result(self):
        self.run_turns([{"kind": "command_completed", "command": "rm x", "status": "declined"},
                        {"kind": "command_completed", "command": "sleep 9", "status": "inProgress"}])
        self.assertEqual(self.msgs("result"), [])

    def test_unwraps_without_command_actions_and_cuts_long_commands(self):
        long_cmd = "echo " + "a" * 200
        self.run_turns([{"kind": "command_completed", "command": PS, "output": "", "exit_code": 0, "duration_ms": 0,
                         "status": "completed"},
                        {"kind": "command_completed", "command": long_cmd, "output": "", "exit_code": 0,
                         "duration_ms": 0, "status": "completed"}])
        first, second = self.msgs("result")
        self.assertEqual(first["result"]["command"], "Get-Content notes.txt")
        self.assertLessEqual(len(second["result"]["command"]), 80)
        self.assertTrue(second["result"]["command"].endswith("..."))

    def test_line_and_total_limits(self):
        out = "\n".join("z" * 500 for _ in range(40))
        self.run_turns([{"kind": "command_completed", "command": "dump", "output": out, "exit_code": 0,
                         "duration_ms": 1, "status": "completed"}])
        r = self.msgs("result")[0]["result"]
        self.assertTrue(all(len(line) <= 200 for line in r["full"] + r["tail"]))
        self.assertLessEqual(sum(len(line) for line in r["full"]), 4000)

    def test_output_is_redacted(self):
        secret = "s3cret-token-value-1234567890"
        env = dict(os.environ, OHM_PROBE_TOKEN=secret)
        self.run_turns([{"kind": "command_completed", "command": "echo ${ENV:OHM_PROBE_TOKEN}",
                         "output": "key is ${ENV:OHM_PROBE_TOKEN}\n", "exit_code": 0, "duration_ms": 1,
                         "status": "completed"}], env=env)
        snap = json.dumps(self.srv.stream.list_messages())
        self.assertNotIn(secret, snap)
        self.assertIn("[REDACTED]", self.msgs("result")[0]["result"]["tail"][0])


class TestFileResults(_Case):
    DIFF = "--- a/notes.txt\n+++ b/notes.txt\n@@ -1,2 +1,3 @@\n line\n-old\n+new\n+UNIQUE_DIFF_MARKER\n"

    def test_changed_added_deleted_counts_and_no_diff_text(self):
        changes = [{"path": str(self.ws / "notes.txt"), "kind": {"type": "update"}, "diff": self.DIFF},
                   {"path": str(self.ws / "new.txt"), "kind": {"type": "add"}, "diff": "+a\n+b\n"},
                   {"path": str(self.ws / "old.txt"), "kind": {"type": "delete"}, "diff": "-gone\n"}]
        self.run_turns([{"kind": "file_completed", "changes": changes, "status": "completed"}])
        (m,) = self.msgs("result")
        self.assertEqual(m["text"], "Changed: notes.txt (+2 \u22121); Added: new.txt (+2); Deleted: old.txt")
        files = m["result"]["files"]
        self.assertEqual([(f["path"], f["kind"], f["added"], f["removed"]) for f in files],
                         [("notes.txt", "update", 2, 1), ("new.txt", "add", 2, 0), ("old.txt", "delete", 0, 1)])
        self.assertNotIn("UNIQUE_DIFF_MARKER", json.dumps(self.srv.stream.list_messages()))

    def test_more_than_five_files_are_summarised(self):
        changes = [{"path": str(self.ws / f"f{i}.txt"), "kind": {"type": "add"}, "diff": "+x\n"} for i in range(7)]
        self.run_turns([{"kind": "file_completed", "changes": changes}])
        text = self.texts("result")[0]
        self.assertEqual(text.count("Added:"), 5)
        self.assertTrue(text.endswith("; +2 more"))
        self.assertEqual(len(self.msgs("result")[0]["result"]["files"]), 7)


class TestPlan(_Case):
    def test_plan_updates_in_place_within_a_turn_and_redraws(self):
        steps1 = [{"step": "Read notes", "status": "inProgress"}, {"step": "Write file", "status": "pending"}]
        steps2 = [{"step": "Read notes", "status": "completed"}, {"step": "Write file", "status": "inProgress"}]
        seq_before = self.srv.seq
        self.run_turns([{"kind": "plan_update", "plan": steps1, "explanation": "Two steps"},
                        {"kind": "plan_update", "plan": steps2}])
        plans = self.msgs("plan")
        self.assertEqual(len(plans), 1)                                   # one message, updated in place
        self.assertEqual(plans[0]["plan"], steps2)
        self.assertGreater(self.srv.seq, seq_before)

    def test_a_new_turn_gets_a_new_plan(self):
        self.run_turns([{"kind": "plan_update", "plan": [{"step": "A", "status": "completed"}]}],
                       [{"kind": "plan_update", "plan": [{"step": "B", "status": "pending"}]}])
        self.assertEqual([p["plan"][0]["step"] for p in self.msgs("plan")], ["A", "B"])

    def test_plan_is_redacted(self):
        secret = "s3cret-token-value-0987654321"
        env = dict(os.environ, OHM_PROBE_TOKEN=secret)
        self.run_turns([{"kind": "plan_update", "plan": [{"step": "use ${ENV:OHM_PROBE_TOKEN}", "status": "pending"}]}],
                       env=env)
        self.assertNotIn(secret, json.dumps(self.srv.stream.list_messages()))


class TestStreamKinds(unittest.TestCase):
    def test_unknown_kind_still_refused(self):
        from alnoe.workspace.stream import WorkspaceStream
        s = WorkspaceStream()
        with self.assertRaises(ValueError):
            s.post_agent("codex", kind="terminal", text="x", sender="codex")


if __name__ == "__main__":
    unittest.main()


class TestMultiLineCommands(_Case):
    """Claude's probe against the real Codex: it sends multi-line commands (PowerShell here-strings, patches), and the
    one-line result text and the card headline kept the line breaks. Readable forms collapse all whitespace."""
    ML = "$patch = @'\n*** Begin Patch\n*** Add File: notes.txt\n+alpha\n'@\napply_patch $patch"

    def test_result_line_is_one_line(self):
        self.run_turns([{"kind": "command_completed", "command": self.ML, "output": "ok\n", "exit_code": 0,
                         "duration_ms": 10, "status": "completed"}])
        m = self.msgs("result")[0]
        self.assertNotIn("\n", m["text"])
        self.assertNotIn("\n", m["result"]["command"])
        self.assertTrue(m["text"].startswith("Ran: $patch = @' *** Begin Patch"))

    def test_card_headline_is_one_line_but_exact_action_is_untouched(self):
        self.run_turns([{"kind": "command_approval", "id": "ML1", "itemId": "ml1", "command": self.ML, "await": False}])
        card = [m for m in self.srv.stream.list_messages() if m.get("kind") == "approval_card"][0]["card"]
        self.assertNotIn("\n", card["headline"])
        self.assertNotIn("\n", card["readable_action"])
        self.assertEqual(card["exact_action"], self.ML)                 # approval still covers the exact command
