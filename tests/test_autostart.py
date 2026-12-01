"""Checks autostart default, persistence, launch behavior, and failure handling."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from alnoe.app_core import AppController


def _controller(state, **kw):
    c = AppController(state, port=0, **kw)
    return c


class TestRememberRunning(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp(prefix="ohm1_autostart_"))

    def test_off_by_default_and_for_old_settings_files(self):
        self.assertFalse(_controller(self.state).settings()["autostart"])
        (self.state / "app.json").write_text(json.dumps({"project_dir": None, "mode": "local"}), encoding="utf-8")
        self.assertFalse(_controller(self.state).settings()["autostart"])

    def test_the_choice_survives_a_restart(self):
        c = _controller(self.state)
        c.set_autostart(True)
        self.assertTrue(_controller(self.state).settings()["autostart"])
        c.set_autostart(False)
        self.assertFalse(_controller(self.state).settings()["autostart"])

    def test_not_remembered_means_launch_does_not_start(self):
        c = _controller(self.state)
        c.set_mode("local")
        started, error = c.try_autostart()
        self.assertEqual((started, error), (False, None))
        self.assertFalse(c.status()["running"])

    def test_remembered_means_launch_starts(self):
        c = _controller(self.state)
        c.set_mode("local")
        c.set_autostart(True)
        again = _controller(self.state)
        self.addCleanup(again.stop)
        started, error = again.try_autostart()
        self.assertEqual((started, error), (True, None))
        self.assertTrue(again.status()["running"])

    def test_a_failed_start_reports_and_does_not_raise(self):
        def no_tailscale():
            raise RuntimeError("Tailscale is not connected")
        c = _controller(self.state, tailscale_lookup=no_tailscale)
        c.set_mode("tailscale")
        c.set_autostart(True)
        started, error = c.try_autostart()
        self.assertFalse(started)
        self.assertIn("Tailscale", error)
        self.assertFalse(c.status()["running"])
        self.assertTrue(c.settings()["autostart"])          # a failed try keeps the wish, so the next try can work

    def test_already_running_is_a_success(self):
        c = _controller(self.state)
        c.set_mode("local")
        c.set_autostart(True)
        c.start()
        self.addCleanup(c.stop)
        self.assertEqual(c.try_autostart(), (True, None))


if __name__ == "__main__":
    unittest.main()
