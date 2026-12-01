"""Checks phone-thread message persistence, ordering, retention, and recovery."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from alnoe.confirm import build_card
from alnoe.server import AlnoeServer
from alnoe.workspace.stream import WorkspaceStream


def _srv(state: Path) -> AlnoeServer:
    """A server whose thread is kept in state/thread.json (the app passes ~/.ohm-alnoe)."""
    return AlnoeServer(host="127.0.0.1", port=0, devices_path=state / "devices.json", thread_path=state / "thread.json")


class TestThreadSurvivesRestart(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp(prefix="ohm1_thread_"))

    def _restart(self, old):
        old.server_close()
        new = _srv(self.state)
        self.addCleanup(new.server_close)
        return new

    def test_messages_ids_and_order_survive(self):
        a = _srv(self.state)
        m1 = a.post_agent("codex", kind="say", text="first")
        m2 = a.post_agent("agy", kind="ask", text="second?")
        b = self._restart(a)
        msgs = b.stream.list_messages()
        self.assertEqual([(m["id"], m["text"]) for m in msgs], [(m1["id"], "first"), (m2["id"], "second?")])
        m3 = b.post_agent("codex", kind="say", text="third")
        self.assertGreater(int(m3["id"].split("_")[-1]), int(m2["id"].split("_")[-1]))   # ids continue, no reuse

    def test_sequence_continues_so_a_phone_does_not_wait_on_a_number_it_already_saw(self):
        a = _srv(self.state)
        for i in range(5):
            a.post_agent("codex", kind="say", text=f"m{i}")
        seen = a.seq
        b = self._restart(a)
        self.assertGreaterEqual(b.seq, seen)
        b.post_agent("codex", kind="say", text="after restart")
        self.assertGreater(b.seq, seen)

    def test_cards_waiting_at_restart_come_back_expired_and_cannot_be_approved(self):
        a = _srv(self.state)
        waiting = a.post_approval_card("codex", build_card(cli="Codex", why_stopped="w", exact_action="echo a"))
        decided = a.post_approval_card("codex", build_card(cli="Codex", why_stopped="w", exact_action="echo b"))
        a.stream.decide_card(decided["id"], approved=True, broker=a.broker)
        b = self._restart(a)
        with b.lock:
            snap = b.snapshot_locked()
        status = {m["id"]: m.get("card_status") for m in snap["messages"] if m.get("kind") == "approval_card"}
        self.assertEqual(status[waiting["id"]], "expired")
        self.assertEqual(status[decided["id"]], "approved")
        with self.assertRaises(Exception):
            b.stream.decide_card(waiting["id"], approved=True, broker=b.broker)

    def test_clear_survives_a_restart(self):
        a = _srv(self.state)
        a.post_agent("codex", kind="say", text="old chatter")
        a.stream.clear(broker=a.broker)
        a.post_agent("codex", kind="say", text="after clear")
        b = self._restart(a)
        self.assertEqual([m["text"] for m in b.stream.list_messages()], ["after clear"])

    def test_plan_updated_in_place_survives_as_one_message(self):
        a = _srv(self.state)
        a.upsert_plan("codex", "turn-1", [{"step": "A", "status": "inProgress"}], sender="codex")
        a.upsert_plan("codex", "turn-1", [{"step": "A", "status": "completed"}], sender="codex")
        b = self._restart(a)
        plans = [m for m in b.stream.list_messages() if m.get("kind") == "plan"]
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["plan"][0]["status"], "completed")

    def test_only_the_newest_500_are_kept(self):
        a = _srv(self.state)
        for i in range(520):
            a.post_agent("codex", kind="say", text=f"m{i}")
        b = self._restart(a)
        msgs = b.stream.list_messages()
        self.assertEqual(len(msgs), 500)
        self.assertEqual(msgs[-1]["text"], "m519")
        self.assertEqual(msgs[0]["text"], "m20")

    def test_file_is_private_and_written_atomically(self):
        a = _srv(self.state)
        if os.name == "nt":
            # loosen the folder first, or a never-restricted file inherits the temp dir's privacy (vacuous pass)
            subprocess.run(["icacls", str(self.state), "/grant", "*S-1-5-32-545:(OI)(CI)R"], check=True, capture_output=True)
        else:
            old_umask = os.umask(0o022)
            self.addCleanup(os.umask, old_umask)
        a.post_agent("codex", kind="say", text="x")
        a.post_agent("codex", kind="say", text="y")
        if os.name == "nt":
            out = subprocess.run(["icacls", str(self.state / "thread.json")], capture_output=True, text=True, errors="replace").stdout
            for broad in ("Everyone", "BUILTIN\\Users", "Authenticated Users"):
                self.assertNotIn(broad, out)
        else:
            import stat
            self.assertEqual(stat.S_IMODE((self.state / "thread.json").stat().st_mode), 0o600)
        self.assertFalse(any(p.suffix == ".tmp" for p in self.state.iterdir()))       # no temp files left behind
        json.loads((self.state / "thread.json").read_text(encoding="utf-8"))           # always whole, valid JSON

    def test_a_damaged_file_is_kept_aside_never_deleted(self):
        (self.state / "thread.json").write_text("{ this is not json", encoding="utf-8")
        b = _srv(self.state)
        self.addCleanup(b.server_close)
        self.assertEqual(b.stream.list_messages(), [])
        kept = [p for p in self.state.iterdir() if p.name.startswith("thread.json") and p.name.endswith(".bad")]
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"), "{ this is not json")

    def test_no_thread_path_means_memory_only(self):
        s = AlnoeServer(host="127.0.0.1", port=0)
        self.addCleanup(s.server_close)
        s.post_agent("codex", kind="say", text="x")
        self.assertFalse(any(p.name == "thread.json" for p in Path(tempfile.gettempdir()).iterdir()))


class TestAppUsesTheThreadFile(unittest.TestCase):
    def test_app_controller_keeps_the_thread_in_its_state_dir(self):
        from alnoe.app_core import AppController
        state = Path(tempfile.mkdtemp(prefix="ohm1_app_thread_"))
        c = AppController(state, port=0)
        c.set_mode("local")
        c.start()
        self.addCleanup(c.stop)
        c._server.post_agent("codex", kind="say", text="kept")
        c.stop()
        c.start()
        self.assertEqual([m["text"] for m in c._server.stream.list_messages()], ["kept"])


if __name__ == "__main__":
    unittest.main()


class TestClearThenRestartWithNothingBetween(unittest.TestCase):
    """Claude's mutant run: 'clear not saved' survived test_clear_survives_a_restart, because the message posted after
    the clear saved the cleared list anyway. The real risk is Clear, then a restart with nothing in between."""

    def test_clear_alone_is_saved(self):
        state = Path(tempfile.mkdtemp(prefix="ohm1_clear_"))
        a = _srv(state)
        a.post_agent("codex", kind="say", text="old chatter")
        a.stream.clear(broker=a.broker)
        a.server_close()
        b = _srv(state)
        self.addCleanup(b.server_close)
        self.assertEqual(b.stream.list_messages(), [])
