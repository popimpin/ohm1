"""Checks a fresh Linux install: TLS certificate, private file permissions and startup messages."""
from __future__ import annotations

import os
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from alnoe import tls

POSIX = os.name != "nt"
HAVE_OPENSSL = shutil.which("openssl") is not None
ROOT = Path(__file__).resolve().parent.parent


class TestCertWithoutPowerShell(unittest.TestCase):
    def test_posix_path_calls_openssl_and_never_powershell(self):
        calls = []

        def fake_run(argv, *a, **kw):
            # Plain strings + os.path only: os.name is patched to "posix" for the whole process here, and on
            # Windows Python 3.13 pathlib then refuses to build a new Path ("cannot instantiate PosixPath").
            calls.append([str(t) for t in argv])
            for i, tok in enumerate(argv):
                if tok in ("-keyout", "-out") and i + 1 < len(argv):
                    out = str(argv[i + 1])
                    os.makedirs(os.path.dirname(out), exist_ok=True)
                    with open(out, "w", encoding="ascii") as fh:
                        fh.write("x")
            return subprocess.CompletedProcess(argv, 0, "", "")

        state = Path(tempfile.mkdtemp(prefix="s29_fake_"))
        with mock.patch.object(tls.os, "name", "posix"), \
             mock.patch.object(tls.shutil, "which", lambda name: "/usr/bin/" + name), \
             mock.patch.object(tls.subprocess, "run", fake_run), \
             mock.patch.object(tls.ssl, "PEM_cert_to_DER_cert", lambda pem: b"der"), \
             mock.patch.object(tls, "restrict_to_user", lambda p: None):
            tls.ensure_cert(state)
        self.assertTrue(calls, "ensure_cert made no certificate")
        flat = [tok.lower() for argv in calls for tok in argv]
        self.assertFalse(any("powershell" in t for t in flat), calls)
        self.assertTrue(os.path.basename(calls[0][0]).startswith("openssl"), calls)

    def test_missing_openssl_is_a_clear_error(self):
        state = Path(tempfile.mkdtemp(prefix="s29_noossl_"))
        with mock.patch.object(tls.os, "name", "posix"), mock.patch.object(tls.shutil, "which", lambda name: None):
            with self.assertRaises(RuntimeError) as cm:
                tls.ensure_cert(state)
        self.assertIn("openssl", str(cm.exception).lower())

    @unittest.skipUnless(POSIX and HAVE_OPENSSL, "real openssl run is for Linux/macOS")
    def test_real_cert_matches_the_windows_one(self):
        state = Path(tempfile.mkdtemp(prefix="s29_real_"))
        info = tls.ensure_cert(state)
        self.assertRegex(info["pin"], r"^[0-9a-f]{64}$")
        decoded = ssl._ssl._test_decode_cert(str(info["cert"]))  # stdlib parser, no extra packages
        subject = dict(x[0] for x in decoded["subject"])
        self.assertEqual(subject.get("commonName"), "Ohm1 PC")
        san = {v for _k, v in decoded.get("subjectAltName", ())}
        self.assertIn("localhost", san)
        self.assertIn("127.0.0.1", san)
        # a second call reuses the files (same pin), it does not make a new identity
        self.assertEqual(tls.ensure_cert(state)["pin"], info["pin"])


@unittest.skipUnless(POSIX, "POSIX file modes")
class TestSecretsArePrivateOnPosix(unittest.TestCase):
    def setUp(self):
        self._old = os.umask(0o022)  # a loose umask, or an unrestricted file would pass by accident
        self.addCleanup(os.umask, self._old)

    def test_restrict_to_user_sets_0600(self):
        p = Path(tempfile.mkdtemp(prefix="s29_mode_")) / "secret"
        p.write_text("s", encoding="ascii")
        os.chmod(p, 0o644)
        tls.restrict_to_user(p)
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)

    @unittest.skipUnless(HAVE_OPENSSL, "needs openssl")
    def test_tls_key_is_0600(self):
        info = tls.ensure_cert(Path(tempfile.mkdtemp(prefix="s29_keymode_")))
        self.assertEqual(stat.S_IMODE(Path(info["key"]).stat().st_mode), 0o600)

    def test_agent_token_is_0600(self):
        import threading
        from alnoe.agent_door import AgentDoor
        from alnoe.server import AlnoeServer
        srv = AlnoeServer(host="127.0.0.1", port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        d = AgentDoor(srv, Path(tempfile.mkdtemp(prefix="s29_tok_")), port=0)
        self.assertEqual(stat.S_IMODE(d.token_path.stat().st_mode), 0o600)


class TestWindowWithoutTk(unittest.TestCase):
    def test_missing_tk_says_what_to_do_and_exits_2(self):
        # Simulate stock Ubuntu (no python3-tk) on any OS: block the tkinter import, then start the window.
        code = textwrap.dedent("""
            import sys, importlib.abc
            class Block(importlib.abc.MetaPathFinder):
                def find_spec(self, name, path=None, target=None):
                    if name == "tkinter" or name.startswith("tkinter."):
                        raise ModuleNotFoundError("No module named 'tkinter'", name="tkinter")
                    return None
            sys.meta_path.insert(0, Block())
            sys.argv = ["alnoe.app"]
            import runpy
            runpy.run_module("alnoe.app", run_name="__main__")
        """)
        state = tempfile.mkdtemp(prefix="s29_notk_")
        env = dict(os.environ, HOME=state, USERPROFILE=state, PYTHONPATH=str(ROOT))
        cp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60,
                            cwd=str(ROOT))
        text = cp.stdout + cp.stderr
        self.assertEqual(cp.returncode, 2, text)
        self.assertIn("python3-tk", text)
        self.assertIn("python3 -m alnoe", text)
        self.assertNotIn("Traceback", text)


class TestLinuxOneCommand(unittest.TestCase):
    @unittest.skipUnless(POSIX and HAVE_OPENSSL, "fresh Linux one-command run")
    def test_fresh_home_starts_with_safest_settings_and_says_so(self):
        # Stock Ubuntu has no `python` command, only `python3`: the hint must name the one that exists.
        import socket
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        home = tempfile.mkdtemp(prefix="s29_home_")
        env = dict(os.environ, HOME=home, PYTHONPATH=str(ROOT))
        cp = subprocess.run([sys.executable, "-m", "alnoe", "--port", str(port), "--exit"], capture_output=True,
                            text=True, env=env, timeout=120, cwd=str(ROOT))
        text = cp.stdout + cp.stderr
        self.assertEqual(cp.returncode, 0, text)
        self.assertNotIn("powershell", text.lower())
        self.assertIn("python3 -m alnoe setup", text)
        self.assertTrue((Path(home) / ".ohm-alnoe" / "tls" / "cert.pem").exists(), text)


if __name__ == "__main__":
    unittest.main()
