"""Checks window-focus diagnostics, foreground forcing, and helper fallback behavior."""
from __future__ import annotations

import os
import unittest
from unittest import mock

from alnoe.bridge import agy

DIAG_KEYS = {"fg_process", "idle_ms", "attach", "setfg", "setfg_err", "lock_timeout_ms", "ok"}


@unittest.skipUnless(os.name == "nt", "Windows only")
class TestFocusDiag(unittest.TestCase):
    def test_diag_reports_every_field(self):
        # hwnd 0 is never a real window: it must fail, and still say why.
        ok, info = agy._force_foreground_diag(0)
        self.assertFalse(ok)
        self.assertFalse(info["ok"])
        self.assertIn("reason", info)

    def test_diag_on_a_real_window_has_all_fields_and_no_titles(self):
        hwnd = agy._find_antigravity_window()
        if not hwnd:
            self.skipTest("agy is not running")
        with mock.patch.object(agy, "_attempt_foreground", return_value=None):  # never actually move focus in tests
            ok, info = agy._force_foreground_diag(hwnd, allow_helper=False)
        self.assertTrue(DIAG_KEYS <= set(info), set(info))
        self.assertIsInstance(info["idle_ms"], int)
        self.assertTrue(info["fg_process"] is None or info["fg_process"].lower().endswith(".exe"))
        self.assertNotIn("title", " ".join(info))

    def test_force_foreground_still_returns_a_bool(self):
        with mock.patch.object(agy, "_force_foreground_diag", return_value=(True, {"ok": True})):
            self.assertIs(agy._force_foreground(123), True)
        with mock.patch.object(agy, "_force_foreground_diag", return_value=(False, {"ok": False})):
            self.assertIs(agy._force_foreground(123), False)


@unittest.skipUnless(os.name == "nt", "Windows only")
class TestHelperFallback(unittest.TestCase):
    """Live 11/27: Windows refuses SetForegroundWindow to the long-running Ohm1 process while the PC is in use, but a
    freshly started process is allowed. So a refused in-process attempt hands the focus step to a short-lived helper."""

    def test_refused_in_process_then_helper_brings_it_forward(self):
        state = {"front": False}

        def helper(hwnd):
            state["front"] = True
            return True, {"ok": True, "setfg": True}
        with (
            mock.patch.object(agy, "_focus_in_process", return_value=(False, {"ok": False, "setfg": False})),
            mock.patch.object(agy, "_run_focus_helper", side_effect=helper) as run,
            mock.patch.object(agy, "_foreground_is", side_effect=lambda h: state["front"]),
        ):
            ok, info = agy._force_foreground_diag(4242)
        run.assert_called_once_with(4242)
        self.assertTrue(ok)
        self.assertEqual(info["via"], "helper")
        self.assertTrue(info["ok"])

    def test_helper_not_used_when_in_process_works(self):
        with (
            mock.patch.object(agy, "_focus_in_process", return_value=(True, {"ok": True})),
            mock.patch.object(agy, "_run_focus_helper") as run,
        ):
            ok, info = agy._force_foreground_diag(4242)
        run.assert_not_called()
        self.assertTrue(ok)
        self.assertEqual(info["via"], "in_process")

    def test_helper_claim_is_not_trusted_without_the_recheck(self):
        # The helper says it worked, but agy is not actually in front: do not type.
        with (
            mock.patch.object(agy, "_focus_in_process", return_value=(False, {"ok": False})),
            mock.patch.object(agy, "_run_focus_helper", return_value=(True, {"ok": True})),
            mock.patch.object(agy, "_foreground_is", return_value=False),
        ):
            ok, info = agy._force_foreground_diag(4242)
        self.assertFalse(ok)
        self.assertIn("helper", agy._foreground_failure_text(info))

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_helper_command_line_reports_json_and_exit_code(self):
        import json, subprocess, sys
        r = subprocess.run([sys.executable, "-m", "alnoe.bridge.agy", "--focus", "0"], capture_output=True, text=True,
                           timeout=30)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(json.loads(r.stdout.strip().splitlines()[-1])["ok"])


class TestFailureMessage(unittest.TestCase):
    def test_message_names_the_cause_fields(self):
        info = {"fg_process": "WindowsTerminal.exe", "idle_ms": 850, "attach": {"1": True, "2": False},
                "setfg": False, "setfg_err": 0, "lock_timeout_ms": 200000, "ok": False}
        text = agy._foreground_failure_text(info)
        self.assertTrue(text.startswith("Could not bring agy window to foreground"))
        for part in ("WindowsTerminal.exe", "idle 850 ms", "SetForegroundWindow=False", "lock timeout 200000 ms"):
            self.assertIn(part, text)


if __name__ == "__main__":
    unittest.main()
