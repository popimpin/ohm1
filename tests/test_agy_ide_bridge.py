"""Checks the agy IDE bridge: transcript watching, redaction, replay and phone-to-agy typing."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from alnoe.server import AlnoeServer


def _wait(pred, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    return pred()


class _Case(unittest.TestCase):
    def setUp(self):
        self.brain = Path(tempfile.mkdtemp(prefix="agy_brain_"))
        self.conv = self.brain / "conv-a" / ".system_generated" / "logs"
        self.conv.mkdir(parents=True)
        self.transcript = self.conv / "transcript.jsonl"
        # old history of a kind that WOULD be posted if replayed (an agy reply), not a USER_INPUT that is never posted
        # anyway (Claude's mutant run: the USER_INPUT version passed even when the watcher replayed from byte 0)
        self.transcript.write_text(json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "step_index": 0,
                                               "content": "OLD HISTORY - must not be replayed", "tool_calls": []})
                                   + "\n", encoding="utf-8")
        self.srv = AlnoeServer(host="127.0.0.1", port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.typed = []
        from alnoe.bridge.agy import AgyBridge
        self.bridge = AgyBridge(self.srv, self.brain, injector=self.typed.append, poll_s=0.1)
        self.bridge.start()
        self.addCleanup(self.bridge.stop)

    def append(self, *steps, path=None):
        with open(path or self.transcript, "a", encoding="utf-8") as f:
            for s in steps:
                f.write(json.dumps(s) + "\n")

    def msgs(self, kind=None):
        return [m for m in self.srv.stream.list_messages() if m.get("agent") == "agy" and (kind is None or m.get("kind") == kind)]


class TestWatch(_Case):
    def test_says_once_that_approvals_are_not_available_for_agy(self):
        notes = _wait(lambda: [m for m in self.msgs("status") if "approval" in m["text"].lower()])
        self.assertEqual(len(notes), 1)
        self.assertIn("agy runs its own commands", notes[0]["text"])

    def test_old_history_is_not_replayed(self):
        time.sleep(0.6)
        self.assertNotIn("OLD HISTORY", json.dumps(self.srv.stream.list_messages()))

    def test_agy_text_reply_reaches_the_phone(self):
        self.append({"type": "PLANNER_RESPONSE", "status": "DONE", "step_index": 1, "content": "I fixed the router.",
                     "tool_calls": []})
        says = _wait(lambda: self.msgs("say"))
        self.assertEqual([m["text"] for m in says], ["I fixed the router."])

    def test_commands_become_result_lines_with_their_outcome(self):
        self.append(
            {"type": "PLANNER_RESPONSE", "status": "DONE", "step_index": 2, "content": None,
             "tool_calls": [{"name": "run_command", "args": {"CommandLine": "python -m unittest", "toolSummary": "t"}}]},
            {"type": "GENERIC", "status": "DONE", "step_index": 3, "content": "....\nRan 4 tests\nOK"},
            {"type": "PLANNER_RESPONSE", "status": "DONE", "step_index": 4, "content": None,
             "tool_calls": [{"name": "run_command", "args": {"CommandLine": "git push origin main"}}]},
            {"type": "GENERIC", "status": "ERROR", "step_index": 5, "content": "rejected: non-fast-forward"},
        )
        results = _wait(lambda: len(self.msgs("result")) >= 2 and self.msgs("result"))
        self.assertEqual([m["text"].split(" · ")[0] for m in results],
                         ["Ran: python -m unittest", "Failed: git push origin main"])
        self.assertEqual(results[0]["result"]["tail"], ["....", "Ran 4 tests", "OK"])

    def test_file_edits_become_file_lines_without_their_content(self):
        self.append({"type": "PLANNER_RESPONSE", "status": "DONE", "step_index": 6, "content": None, "tool_calls": [
            {"name": "edit_file", "args": {"Path": "C:\\proj\\a.py", "Target": "x", "Replacement": "SECRET_EDIT_BODY"}},
            {"name": "write_file", "args": {"Path": "C:\\proj\\new.txt", "Content": "SECRET_NEW_BODY", "Append": False}},
            {"name": "write_file", "args": {"Path": "C:\\proj\\log.txt", "Content": "more", "Append": True}},
        ]})
        texts = [m["text"] for m in _wait(lambda: len(self.msgs("result")) >= 3 and self.msgs("result"))]
        self.assertEqual(texts, ["Changed: C:\\proj\\a.py", "Added: C:\\proj\\new.txt", "Changed: C:\\proj\\log.txt"])
        snap = json.dumps(self.srv.stream.list_messages())
        self.assertNotIn("SECRET_EDIT_BODY", snap)
        self.assertNotIn("SECRET_NEW_BODY", snap)

    def test_reads_and_internal_steps_stay_quiet(self):
        self.append({"type": "PLANNER_RESPONSE", "status": "DONE", "step_index": 7, "content": None,
                     "tool_calls": [{"name": "read_file", "args": {"Path": "a.py"}},
                                    {"name": "update_focus", "args": {}}]},
                    {"type": "EPHEMERAL_MESSAGE", "status": "DONE", "step_index": 8, "content": "thinking..."},
                    {"type": "SYSTEM_MESSAGE", "status": "DONE", "step_index": 9, "content": "system"})
        time.sleep(0.6)
        self.assertEqual(self.msgs("result") + self.msgs("say"), [])

    def test_text_is_redacted(self):
        self.append({"type": "PLANNER_RESPONSE", "status": "DONE", "step_index": 10,
                     "content": "token is Bearer abcdefghijklmnopqrstuvwxyz123456", "tool_calls": []})
        says = _wait(lambda: self.msgs("say"))
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz123456", says[0]["text"])

    def test_follows_the_newest_conversation(self):
        newer = self.brain / "conv-b" / ".system_generated" / "logs"
        newer.mkdir(parents=True)
        time.sleep(0.05)
        self.append({"type": "USER_INPUT", "status": "DONE", "step_index": 0, "content": "start"},
                    path=newer / "transcript.jsonl")
        time.sleep(0.5)
        self.append({"type": "PLANNER_RESPONSE", "status": "DONE", "step_index": 1, "content": "from conversation b",
                     "tool_calls": []}, path=newer / "transcript.jsonl")
        says = _wait(lambda: self.msgs("say"))
        self.assertEqual([m["text"] for m in says], ["from conversation b"])

    def test_a_half_written_line_is_not_lost(self):
        line = json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "step_index": 11, "content": "whole line",
                           "tool_calls": []})
        with open(self.transcript, "a", encoding="utf-8") as f:
            f.write(line[:20]); f.flush()
            time.sleep(0.4)
            f.write(line[20:] + "\n")
        says = _wait(lambda: self.msgs("say"))
        self.assertEqual([m["text"] for m in says], ["whole line"])


class TestTalk(_Case):
    def test_phone_reply_to_agy_is_typed_into_agy(self):
        self.srv.register_bridge("agy", self.bridge)
        self.srv._send_bridge_async("agy", self.bridge, "please run the tests")
        _wait(lambda: self.typed)
        self.assertEqual(self.typed, ["please run the tests"])

    def test_typing_failure_is_reported_on_the_phone(self):
        from alnoe.bridge.agy import AgyBridge

        def broken(text):
            raise RuntimeError("agy window not found")
        b = AgyBridge(self.srv, self.brain, injector=broken, poll_s=0.1)
        b.start()
        self.addCleanup(b.stop)
        self.srv._send_bridge_async("agy", b, "hello")
        notes = _wait(lambda: [m for m in self.msgs("status") if "agy window not found" in m["text"]])
        self.assertTrue(notes)

    def test_default_injector_uses_only_the_standard_library(self):
        import alnoe.bridge.agy as agy
        src = Path(agy.__file__).read_text(encoding="utf-8")
        for third_party in ("pyautogui", "pywinauto", "win32gui", "win32api", "pyperclip"):
            self.assertNotIn(third_party, src)


if __name__ == "__main__":
    unittest.main()
