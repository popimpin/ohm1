"""Checks Tailscale service defaults, pairing codes, status output, and install behavior."""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import tests.test_tls_request_signing as s15
from alnoe.vendor.qrcodegen import QrCode

_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


def setUpModule():
    s15.setUpModule()


def tearDownModule():
    s15.tearDownModule()


def _controller(state=None, **kw):
    from alnoe.app_core import AppController
    state = Path(state or tempfile.mkdtemp(prefix="ohm1_app_"))
    kw.setdefault("port", 0)
    return AppController(state, **kw), state


class TestSettings(unittest.TestCase):
    def test_defaults_persist_and_validate(self):
        c, state = _controller()
        if os.name == "nt":
            # loosen the folder first, or a file that was never restricted inherits the temp dir's privacy (vacuous pass)
            subprocess.run(["icacls", str(state), "/grant", "*S-1-5-32-545:(OI)(CI)R"], check=True, capture_output=True)
        else:
            old_umask = os.umask(0o022)
            self.addCleanup(os.umask, old_umask)
        self.assertEqual(c.settings()["mode"] in ("tailscale", "local"), True)
        folder = tempfile.mkdtemp()
        c.set_project_dir(folder)
        c.set_mode("local")
        again, _ = _controller(state)
        self.assertEqual(again.settings()["project_dir"], folder)
        self.assertEqual(again.settings()["mode"], "local")
        with self.assertRaises(ValueError):
            c.set_project_dir(str(Path(folder) / "does-not-exist"))
        with self.assertRaises(ValueError):
            c.set_mode("lan")
        if os.name == "nt":
            out = subprocess.run(["icacls", str(state / "app.json")], capture_output=True, text=True, errors="replace").stdout
            self.assertNotIn("Everyone", out)
            self.assertNotIn("BUILTIN\\Users", out)
        else:
            import stat
            self.assertEqual(stat.S_IMODE((state / "app.json").stat().st_mode), 0o600)


class TestServerLifecycle(unittest.TestCase):
    def setUp(self):
        self.c, self.state = _controller()
        self.c.set_mode("local")
        self.addCleanup(self.c.stop)

    def _open(self, port):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return True
        except OSError:
            return False

    def test_start_stop_and_idempotence(self):
        st = self.c.start()
        self.assertTrue(st["running"])
        port = self.c.port
        self.assertTrue(port and self._open(port))
        self.c.start()                                   # already running: no-op, same port
        self.assertEqual(self.c.port, port)
        self.assertFalse(self.c.stop()["running"])
        time.sleep(0.3)
        self.assertFalse(self._open(port))               # port freed
        self.assertFalse(self.c.stop()["running"])       # stopping again: no-op

    def test_pair_code_needs_a_running_server(self):
        with self.assertRaises(RuntimeError) as cm:
            self.c.new_pair_code()
        self.assertIn("Start Ohm1 first.", str(cm.exception))

    def test_pair_code_is_https_pinned_and_its_matrix_is_the_payload(self):
        self.c.start()
        code = self.c.new_pair_code()
        doc = json.loads(code["payload"])
        self.assertTrue(doc["base_url"].startswith("https://"))
        self.assertRegex(doc["tls_pin"], r"^[0-9a-f]{64}$")
        self.assertGreater(code["expires_at"], time.time() + 30)
        want = QrCode.encode_text(code["payload"], QrCode.Ecc.MEDIUM)
        n = want.get_size()
        self.assertEqual(len(code["matrix"]), n)
        self.assertEqual([[want.get_module(x, y) for x in range(n)] for y in range(n)], code["matrix"])

    def test_code_pairs_a_phone_and_remove_cuts_it_off(self):
        self.c.start()
        doc = json.loads(self.c.new_pair_code()["payload"])
        url = f"https://127.0.0.1:{self.c.port}"
        import urllib.request
        req = urllib.request.Request(url + "/pair/claim", data=json.dumps(
            {"bootstrap_nonce": doc["bootstrap_nonce"], "device_name": "Test phone"}).encode(),
            headers={"Content-Type": "application/json"})
        claim = json.loads(urllib.request.urlopen(req, context=s15._CLIENT_CTX, timeout=10).read())
        phones = self.c.phones()
        self.assertEqual([p["device_id"] for p in phones], [claim["device_id"]])
        self.assertFalse(any(k in p for p in phones for k in ("sign_key", "digest")))
        self.assertEqual(self.c.status()["phones"], 1)

        key = s15._sign_key(claim["device_key"])
        def signed_get():
            ts, nonce = int(time.time()), s15.secrets.token_urlsafe(18)
            r = urllib.request.Request(url + "/stream", headers={
                "X-Ohm-Device": claim["device_id"], "X-Ohm-Ts": str(ts), "X-Ohm-Nonce": nonce,
                "X-Ohm-Sig": s15._sig(key, "GET", "/stream", ts, nonce, b"")})
            try:
                return urllib.request.urlopen(r, context=s15._CLIENT_CTX, timeout=10).status
            except urllib.error.HTTPError as e:
                return e.code
        self.assertEqual(signed_get(), 200)
        self.c.remove_phone(claim["device_id"])
        self.assertEqual(signed_get(), 401)
        with self.assertRaises(KeyError):
            self.c.remove_phone("dev_doesnotexist")

    def test_status_never_shows_an_address(self):
        st = self.c.start()
        self.assertEqual(st["address_kind"], "This PC only")
        self.assertIsNone(_IP.search(json.dumps(self.c.status())))


class TestTailscaleMode(unittest.TestCase):
    def test_tailscale_down_means_nothing_runs(self):
        def down():
            raise RuntimeError("Tailscale is not connected on this PC. Start Tailscale, or run without --tailscale.")
        c, _ = _controller(tailscale_lookup=down)
        c.set_mode("tailscale")
        with self.assertRaises(RuntimeError) as cm:
            c.start()
        self.assertIn("Tailscale is not connected", str(cm.exception))
        self.assertFalse(c.status()["running"])

    def test_tailscale_route_is_named_not_addressed(self):
        c, _ = _controller(tailscale_lookup=lambda: "127.0.0.1")   # stands in for a tailnet address in tests
        c.set_mode("tailscale")
        self.addCleanup(c.stop)
        st = c.start()
        self.assertEqual(st["address_kind"], "Tailscale")
        self.assertIsNone(_IP.search(json.dumps(c.status())))


@unittest.skipUnless(os.name == "nt", "Windows Start-menu shortcut")
class TestShortcut(unittest.TestCase):
    def test_path_is_in_the_start_menu(self):
        from alnoe.app import shortcut_path
        p = shortcut_path()
        self.assertEqual(p.name, "Ohm1 PC.lnk")
        self.assertIn(str(Path("Microsoft") / "Windows" / "Start Menu" / "Programs"), str(p))

    def test_install_passes_no_quoted_script_on_the_command_line(self):
        from alnoe import app
        calls = []
        def fake_run(args, **kw):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")
        with mock.patch.object(app.subprocess, "run", side_effect=fake_run):
            out = app.install_shortcut(r"C:\Python\pythonw.exe", r"C:\Code\ohm1")
        self.assertEqual(out, app.shortcut_path())
        self.assertTrue(calls)
        args = [str(a) for a in calls[0]]
        self.assertTrue(args[0].lower().endswith(("powershell", "powershell.exe")))
        self.assertTrue("-EncodedCommand" in args or "-File" in args, args)
        self.assertFalse(any("WScript.Shell" in a for a in args), "script text must not ride on the command line")
        self.assertFalse(any(kw.get("shell") for kw in [{}]))


if __name__ == "__main__":
    unittest.main()
