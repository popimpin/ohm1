"""Checks the app state directory is created or tightened to 0700 across entry paths."""
from __future__ import annotations

import os
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
POSIX = os.name != "nt"


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


@unittest.skipUnless(POSIX, "POSIX folder modes")
class TestStateDirPrivate(unittest.TestCase):
    def setUp(self):
        self._old = os.umask(0o022)  # loose umask, or a never-restricted folder would pass by accident
        self.addCleanup(os.umask, self._old)
        self.base = Path(tempfile.mkdtemp(prefix="s29_dir_"))
        os.chmod(self.base, 0o755)

    def test_helper_creates_0700_and_tightens_an_existing_folder(self):
        from alnoe.tls import private_dir
        fresh = self.base / "fresh"
        private_dir(fresh)
        self.assertEqual(_mode(fresh), 0o700)
        loose = self.base / "loose"
        loose.mkdir(mode=0o775)
        os.chmod(loose, 0o775)
        private_dir(loose)
        self.assertEqual(_mode(loose), 0o700)

    def test_window_path_logging_first_leaves_the_folder_0700(self):
        try:
            from alnoe.app import setup_logging
        except SystemExit:
            self.skipTest("no tkinter")
        state = self.base / ".ohm-alnoe"
        import logging
        root_handlers = list(logging.getLogger().handlers)
        old_out, old_err, old_hook = sys.stdout, sys.stderr, sys.excepthook
        try:
            setup_logging(state)
        finally:
            for h in list(logging.getLogger().handlers):
                if h not in root_handlers:
                    logging.getLogger().removeHandler(h)
                    h.close()
            sys.stdout, sys.stderr, sys.excepthook = old_out, old_err, old_hook
        self.assertEqual(_mode(state), 0o700)

    def test_controller_leaves_the_folder_0700(self):
        from alnoe.app_core import AppController
        state = self.base / ".ohm-alnoe"
        state.mkdir(mode=0o775)
        os.chmod(state, 0o775)
        AppController(state, port=0)
        self.assertEqual(_mode(state), 0o700)

    def test_terminal_path_fresh_home_leaves_the_folder_0700(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        home = self.base / "home"
        home.mkdir()
        env = dict(os.environ, HOME=str(home), PYTHONPATH=str(ROOT))
        cp = subprocess.run([sys.executable, "-m", "alnoe", "--port", str(port), "--exit"], capture_output=True,
                            text=True, env=env, timeout=120, cwd=str(ROOT))
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertEqual(_mode(home / ".ohm-alnoe"), 0o700)


if __name__ == "__main__":
    unittest.main()
