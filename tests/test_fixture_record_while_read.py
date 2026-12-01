"""Checks messages sent during an open record are not lost."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _start(fixture: str, scenario: dict):
    tmp = Path(tempfile.mkdtemp(prefix="rec_read_"))
    sc, rec = tmp / "scenario.json", tmp / "record.json"
    sc.write_text(json.dumps(scenario), encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(FIXTURES / fixture), str(sc), str(rec)], cwd=str(tmp),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return proc, rec


def _send(proc, obj):
    proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
    proc.stdin.flush()


def _recorded(rec: Path):
    try:
        return json.loads(rec.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _wait(pred, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


class _RecordWhileRead:
    fixture = ""
    scenario: dict = {}

    def test_message_sent_while_record_is_open_is_not_lost(self):
        proc, rec = _start(self.fixture, self.scenario)
        def _cleanup():
            proc.kill()
            proc.wait(5)
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                pipe.close()
        self.addCleanup(_cleanup)
        _send(proc, {"jsonrpc": "2.0", "method": "probe/first", "params": {}})
        self.assertTrue(_wait(lambda: (_recorded(rec) or [None])[-1] is not None, 10), "first message not recorded")

        holder = open(rec, "rb")                 # a test reading the record at the wrong moment
        try:
            _send(proc, {"jsonrpc": "2.0", "method": "probe/last", "params": {}})
            time.sleep(0.5)                      # the fixture tries to write while the file is open
        finally:
            holder.close()

        def has_last():
            msgs = _recorded(rec) or []
            return any(m.get("method") == "probe/last" for m in msgs)
        self.assertTrue(_wait(has_last, 5), "the last message was lost while the record was being read")
        self.assertTrue(proc.poll() is None, "the fixture died while the record was being read")


@unittest.skipUnless(os.name == "nt", "the replace-over-an-open-file failure is Windows-only")
class TestCodexFixture(_RecordWhileRead, unittest.TestCase):
    fixture = "fake_codex_appserver.py"
    scenario = {"thread_id": "t", "turns": []}


@unittest.skipUnless(os.name == "nt", "the replace-over-an-open-file failure is Windows-only")
class TestAgyFixture(_RecordWhileRead, unittest.TestCase):
    fixture = "fake_agy_acp.py"
    scenario = {"turns": []}


if __name__ == "__main__":
    unittest.main()
