"""Checks bridge logging capture/cap, env var defaults, and registry string reads."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


class TestAppLog(unittest.TestCase):
    def setUp(self):
        self._out, self._err, self._hook = sys.stdout, sys.stderr, sys.excepthook
        self.addCleanup(self._restore)

    def _restore(self):
        sys.stdout, sys.stderr, sys.excepthook = self._out, self._err, self._hook

    def test_prints_and_crashes_land_in_the_log_file_at_once(self):
        from alnoe.app import setup_logging
        state = Path(tempfile.mkdtemp())
        log = setup_logging(state)
        self.assertEqual(log, state / "logs" / "ohm1-pc.log")
        print("[ohm1-server] paired device_id=dev_test name=t")          # what the in-process server prints
        self.assertIn("paired device_id=dev_test", log.read_text(encoding="utf-8"))   # no flush needed
        try:
            raise RuntimeError("boom from a test")
        except RuntimeError:
            sys.excepthook(*sys.exc_info())
        self.assertIn("RuntimeError: boom from a test", log.read_text(encoding="utf-8"))

    def test_log_is_capped(self):
        from alnoe.app import setup_logging
        state = Path(tempfile.mkdtemp())
        big = state / "logs"
        big.mkdir(parents=True)
        (big / "ohm1-pc.log").write_text("x" * 2_100_000, encoding="utf-8")
        log = setup_logging(state)
        self.assertLess(log.stat().st_size, 1_000_000)                  # an over-size log is rotated at start
        self.assertTrue((big / "ohm1-pc.log.1").exists())


if __name__ == "__main__":
    unittest.main()


class TestUserEnvironment(unittest.TestCase):
    """Sprint 17 Fold test: Codex said 'missing relay token'. Programs started from the Start menu inherit Explorer's
    environment from when Explorer started, so a user variable saved later never reaches them. The app re-reads the
    saved user variables and fills in the missing ones for Codex (never overwriting what is already set)."""

    def test_missing_user_variables_are_filled_existing_ones_kept(self):
        import os
        from alnoe import app_core
        fake = {"OHM_TEST_ONLY_TOKEN": "abc1234567890", "PATH": "C:\should-not-win"}
        env = app_core.child_env(reader=lambda: fake)
        self.assertEqual(env["OHM_TEST_ONLY_TOKEN"], "abc1234567890")
        self.assertEqual(env["PATH"], os.environ["PATH"])

    def test_the_bridge_is_started_with_that_environment(self):
        import tempfile
        from unittest import mock
        from alnoe import app_core
        got = {}

        class FakeBridge:
            def __init__(self, server, *, cwd, env=None, **kw):
                got["env"] = env
            def start(self): pass
            def stop(self): pass

        c = app_core.AppController(Path(tempfile.mkdtemp()), port=0)
        c.set_mode("local")
        c.set_project_dir(tempfile.mkdtemp())
        with mock.patch("alnoe.bridge.codex_appserver.CodexBridge", FakeBridge), \
                mock.patch.object(app_core, "user_environment", return_value={"OHM_TEST_ONLY_TOKEN": "abc1234567890"}):
            c.start()
        self.addCleanup(c.stop)
        self.assertEqual((got["env"] or {}).get("OHM_TEST_ONLY_TOKEN"), "abc1234567890")

    def test_real_registry_read_returns_strings(self):
        from alnoe import app_core
        env = app_core.user_environment()
        self.assertIsInstance(env, dict)
        self.assertTrue(all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()))
