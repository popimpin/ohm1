"""Checks desktop UI fonts, status snapshots, decision lines, logging, and risk classification."""
from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path

try:
    import tkinter as tk
    HAVE_TK = True
except ModuleNotFoundError:
    tk = None  # type: ignore[assignment]
    HAVE_TK = False
# Tk installed is not enough: over SSH / on a server there is no screen and Tk() raises TclError.
HAVE_TK = HAVE_TK and (os.name == "nt" or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")))

FONTS = Path(__file__).resolve().parents[1] / "alnoe" / "assets" / "fonts"


@unittest.skipUnless(HAVE_TK and os.name == "nt", "needs tkinter, a display and Windows font registration")
class TestFonts(unittest.TestCase):
    def test_bundled_fonts_are_registered_for_tk(self):
        from alnoe.app import register_fonts
        register_fonts(FONTS)
        root = tk.Tk()
        try:
            import tkinter.font as tkfont
            families = set(tkfont.families(root))
        finally:
            root.destroy()
        self.assertIn("Inter Tight", families)
        self.assertIn("JetBrains Mono", families)


@unittest.skipUnless(HAVE_TK, "needs tkinter and a display")
class TestControlCard(unittest.TestCase):
    def _texts(self, widget):
        out = []
        for w in widget.winfo_children():
            try:
                out.append(str(w.cget("text")))
            except tk.TclError:
                pass
            out.extend(self._texts(w))
        return out

    def test_stopped_and_running_states_and_no_address(self):
        from alnoe.app import Ohm1App
        from alnoe.app_core import AppController
        c = AppController(Path(tempfile.mkdtemp()), port=0)
        c.set_mode("local")
        root = tk.Tk()
        try:
            app = Ohm1App(root, c)
            root.update()
            stopped = " | ".join(self._texts(root))
            self.assertIn("Stopped", stopped)
            self.assertIn("Start Ohm1 to pair a phone", stopped)
            app.start()
            root.update()
            running = " | ".join(self._texts(root))
            self.assertIn("Running", running)
            self.assertIn("PAIRED PHONES", running)
            self.assertIsNone(re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", running))
        finally:
            c.stop()
            root.destroy()


if __name__ == "__main__":
    unittest.main()


class TestCardStatusTravels(unittest.TestCase):
    """Fold check after the polish: an approval card decided before the app restarted showed Approve/Decline again,
    because the decision lived only in the phone's memory. The PC now sends each card's real status."""

    def _srv(self):
        from alnoe.server import AlnoeServer
        return AlnoeServer(host="127.0.0.1", port=0)

    def test_snapshot_carries_each_cards_status(self):
        from alnoe.confirm import build_card
        srv = self._srv()
        self.addCleanup(srv.server_close)
        waiting = srv.post_approval_card("codex", build_card(cli="Codex", why_stopped="w", exact_action="echo a"))
        approved = srv.post_approval_card("codex", build_card(cli="Codex", why_stopped="w", exact_action="echo b"))
        declined = srv.post_approval_card("codex", build_card(cli="Codex", why_stopped="w", exact_action="echo c"))
        srv.stream.decide_card(approved["id"], approved=True, broker=srv.broker)
        srv.stream.decide_card(declined["id"], approved=False, broker=srv.broker)
        with srv.lock:
            snap = srv.snapshot_locked()
        status = {m["id"]: m.get("card_status") for m in snap["messages"] if m.get("kind") == "approval_card"}
        self.assertEqual(status, {waiting["id"]: "pending", approved["id"]: "approved", declined["id"]: "declined"})

    def test_decision_line_uses_the_readable_command(self):
        from alnoe.confirm import build_card
        srv = self._srv()
        self.addCleanup(srv.server_close)
        card = build_card(cli="Codex", why_stopped="w", readable_action="Set-Content notes.txt",
                          exact_action='"C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe" -Command "Set-Content notes.txt"')
        msg = srv.post_approval_card("codex", card)
        line = srv.stream.decide_card(msg["id"], approved=True, broker=srv.broker)
        self.assertIn("Set-Content notes.txt", line["text"])
        self.assertNotIn("WindowsPowerShell", line["text"])


class TestCrashLeavesItsReason(unittest.TestCase):
    """Fold check: 'Codex stopped unexpectedly' with nothing in the log - the bridge read Codex's error output and
    threw it away. On a crash, its last error lines now go to the app log (redacted)."""

    def test_crash_writes_codex_error_output_to_the_log(self):
        import contextlib, io, json, os, sys, threading, time
        from alnoe.server import AlnoeServer
        from alnoe.bridge.codex_appserver import CodexBridge
        fixture = Path(__file__).resolve().parent / "fixtures" / "fake_codex_appserver.py"
        root = Path(tempfile.mkdtemp())
        (root / "s.json").write_text(json.dumps({"thread_id": "t", "turns": [{"steps": [
            {"kind": "crash", "exit_code": 3, "stderr": "FATAL: provider rejected the request; key=${ENV:OHM_PROBE_TOKEN}"}]}]}))
        srv = AlnoeServer(host="127.0.0.1", port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        env = dict(os.environ, OHM_PROBE_TOKEN="s3cret-value-1234567890")
        br = CodexBridge(srv, cwd=str(root), env=env,
                         command=[sys.executable, str(fixture), str(root / "s.json"), str(root / "r.json")])
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            br.start()
            br.send("go")
            end = time.time() + 10
            while time.time() < end and br.status()["state"] != "crashed":
                time.sleep(0.05)
            time.sleep(0.3)
        log = captured.getvalue()
        self.assertEqual(br.status()["state"], "crashed")
        self.assertIn("FATAL: provider rejected the request", log)
        self.assertIn("exit code 3", log)
        self.assertNotIn("s3cret-value-1234567890", log)


class TestRiskWords(unittest.TestCase):
    """Fold check: 'Get-Command apply_patch | Format-List ...' was rated HIGH because the high-risk list had the bare
    word 'format' (meant for formatting a disk)."""

    def test_format_cmdlets_are_not_high_but_disk_formats_are(self):
        from alnoe.confirm import infer_risk
        for cmd in ("Get-Command apply_patch | Format-List Name,Source", "Get-ChildItem | Format-Table Name",
                    "Get-Item . | format-wide", "git log --format=%H"):
            with self.subTest(cmd=cmd):
                self.assertNotEqual(infer_risk(cmd), "high")
        for cmd in ("format D: /q", "format.com E: /fs:ntfs", "Format-Volume -DriveLetter D", "mkfs.ext4 /dev/sdb1"):
            with self.subTest(cmd=cmd):
                self.assertEqual(infer_risk(cmd), "high")
