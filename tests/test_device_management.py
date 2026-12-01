"""Checks listing, removing, forgetting, and last-seen tracking for paired phones."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import tests.test_tls_request_signing as s15
from alnoe.server import AlnoeServer

REPO = Path(__file__).resolve().parents[1]


def setUpModule():
    s15.setUpModule()


def tearDownModule():
    s15.tearDownModule()


def _cli(state_dir, *args):
    return subprocess.run([sys.executable, "-m", "alnoe.devices", *args, "--state-dir", str(state_dir)],
                          cwd=REPO, capture_output=True, text=True)


class _Case(s15._Case):
    def setUp(self):
        super().setUp()
        self.state = self.devices.parent


class TestList(_Case):
    def test_empty(self):
        r = _cli(self.state, "list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("No paired phones.", r.stdout)

    def test_lists_phones_without_secrets(self):
        dev, key, raw = self.pair()
        r = _cli(self.state, "list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(dev, r.stdout)
        self.assertIn("can sign in: yes", r.stdout)
        self.assertNotIn(key, r.stdout)                       # sign_key never printed
        self.assertNotIn(raw, r.stdout)
        for digest in json.loads(self.devices.read_text(encoding="utf-8")):
            self.assertNotIn(digest, r.stdout)                 # key digest never printed

    def test_old_entry_shows_cannot_sign_in(self):
        self.pair()
        data = json.loads(self.devices.read_text(encoding="utf-8"))
        data["0" * 64] = {"device_id": "dev_oldoldoldold", "device_name": "Old Fold", "paired_at": time.time() - 9999}
        self.devices.write_text(json.dumps(data), encoding="utf-8")
        r = _cli(self.state, "list")
        line = next(l for l in r.stdout.splitlines() if "dev_oldoldoldold" in l)
        self.assertIn("can sign in: no", line)
        self.assertIn("never", line)


class TestRemove(_Case):
    def test_unknown_id_exits_1_and_leaves_file_untouched(self):
        self.pair()
        before, before_mtime = self.devices.read_bytes(), self.devices.stat().st_mtime_ns
        time.sleep(0.05)
        r = _cli(self.state, "remove", "dev_doesnotexist")
        self.assertEqual(r.returncode, 1)
        self.assertIn("No paired phone with id dev_doesnotexist.", r.stdout)
        self.assertEqual(self.devices.read_bytes(), before)
        self.assertEqual(self.devices.stat().st_mtime_ns, before_mtime)      # not rewritten at all (mutant check)

    def test_remove_cuts_the_phone_off_on_its_next_request_without_restart(self):
        dev_a, key_a, _ = self.pair()
        dev_b, key_b, _ = self.pair()
        self.assertEqual(self.signed("GET", "/stream", dev=dev_a, key=key_a)[0], 200)
        r = _cli(self.state, "remove", dev_a)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"Removed {dev_a}", r.stdout)
        self.assertEqual(self.signed("GET", "/stream", dev=dev_a, key=key_a)[0], 401)   # same running server
        self.assertEqual(self.signed("GET", "/stream", dev=dev_b, key=key_b)[0], 200)   # the other phone still works

    def test_remove_stale_keeps_phones_that_can_sign_in(self):
        dev, key, _ = self.pair()
        data = json.loads(self.devices.read_text(encoding="utf-8"))
        data["1" * 64] = {"device_id": "dev_stale1stale1", "device_name": "Old", "paired_at": 1.0}
        data["2" * 64] = {"device_id": "dev_stale2stale2", "device_name": "Old", "paired_at": 2.0}
        self.devices.write_text(json.dumps(data), encoding="utf-8")
        r = _cli(self.state, "remove", "--stale")
        self.assertEqual(r.returncode, 0, r.stderr)
        left = {m["device_id"] for m in json.loads(self.devices.read_text(encoding="utf-8")).values()}
        self.assertEqual(left, {dev})
        self.assertEqual(self.signed("GET", "/stream", dev=dev, key=key)[0], 200)

    def test_rewrite_keeps_the_file_private(self):
        dev, _, _ = self.pair()
        self.pair()
        if os.name == "nt":
            # Loosen the FOLDER first: the temp dir is already private, so without this a rewrite that forgot to
            # restrict the file would inherit privacy and pass anyway (found by Claude's mutant run).
            subprocess.run(["icacls", str(self.state), "/grant", "*S-1-5-32-545:(OI)(CI)R"], check=True, capture_output=True)
            _cli(self.state, "remove", dev)
            out = subprocess.run(["icacls", str(self.devices)], capture_output=True, text=True, errors="replace").stdout
            for broad in ("Everyone", "BUILTIN\\Users", "Authenticated Users"):
                self.assertNotIn(broad, out)
        else:
            import stat
            old_umask = os.umask(0o022)
            try:
                _cli(self.state, "remove", dev)
                self.assertEqual(stat.S_IMODE(self.devices.stat().st_mode), 0o600)
            finally:
                os.umask(old_umask)


class TestLastSeen(_Case):
    def test_last_seen_is_recorded_and_listed(self):
        dev, key, _ = self.pair()
        t0 = time.time()
        self.assertEqual(self.signed("GET", "/stream", dev=dev, key=key)[0], 200)
        meta = next(m for m in json.loads(self.devices.read_text(encoding="utf-8")).values() if m["device_id"] == dev)
        self.assertGreaterEqual(float(meta["last_seen"]), t0 - 1)
        line = next(l for l in _cli(self.state, "list").stdout.splitlines() if dev in l)
        self.assertNotIn("never", line)

    def test_last_seen_is_not_written_on_every_request(self):
        dev, key, _ = self.pair()
        self.signed("GET", "/stream", dev=dev, key=key)
        first = self.devices.stat().st_mtime_ns
        for _ in range(3):
            self.assertEqual(self.signed("GET", "/stream", dev=dev, key=key)[0], 200)
        self.assertEqual(self.devices.stat().st_mtime_ns, first)


class TestForget(_Case):
    def test_forget_removes_only_the_caller(self):
        dev_a, key_a, _ = self.pair()
        dev_b, key_b, _ = self.pair()
        code, hdrs, body, nonce = self.signed("POST", "/devices/forget", {}, dev=dev_a, key=key_a)
        self.assertEqual(code, 200, body)
        self.assertEqual(json.loads(body)["forgotten"], dev_a)
        self.assertTrue(self.resp_sig_ok(key_a, nonce, code, hdrs, body))
        self.assertEqual(self.signed("GET", "/stream", dev=dev_a, key=key_a)[0], 401)
        self.assertEqual(self.signed("GET", "/stream", dev=dev_b, key=key_b)[0], 200)

    def test_forget_cannot_name_another_device(self):
        dev_a, key_a, _ = self.pair()
        dev_b, key_b, _ = self.pair()
        code, _, body, _ = self.signed("POST", "/devices/forget", {"device_id": dev_b}, dev=dev_a, key=key_a)
        self.assertEqual(code, 200, body)
        self.assertEqual(json.loads(body)["forgotten"], dev_a)                         # the caller, never dev_b
        self.assertEqual(self.signed("GET", "/stream", dev=dev_b, key=key_b)[0], 200)

    def test_forget_needs_a_signed_request(self):
        self.pair()
        code, _, _ = self.raw("POST", "/devices/forget", b"{}")
        self.assertEqual(code, 401)


class TestTailscale(unittest.TestCase):
    def test_reads_the_first_address(self):
        from alnoe import server
        fake = subprocess.CompletedProcess(args=[], returncode=0, stdout="100.64.1.2\n100.64.9.9\n", stderr="")
        with mock.patch.object(server.subprocess, "run", return_value=fake):
            self.assertEqual(server.tailscale_ipv4(), "100.64.1.2")

    def test_not_connected_raises_the_plain_message(self):
        from alnoe import server
        for result in (subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="not running"),
                       subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")):
            with self.subTest(result=result.returncode):
                with mock.patch.object(server.subprocess, "run", return_value=result), \
                        self.assertRaises(RuntimeError) as cm:
                    server.tailscale_ipv4()
                self.assertIn("Tailscale is not connected on this PC", str(cm.exception))

    def test_missing_cli_raises_the_plain_message(self):
        from alnoe import server
        with mock.patch.object(server.subprocess, "run", side_effect=FileNotFoundError("tailscale")), \
                mock.patch.object(server.shutil, "which", return_value=None, create=True), \
                self.assertRaises(RuntimeError) as cm:
            server.tailscale_ipv4()
        self.assertIn("Tailscale is not connected on this PC", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
