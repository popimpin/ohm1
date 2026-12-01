"""Checks TLS pinning, signed requests, replay protection, and re-pairing rules."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from alnoe.server import AlnoeServer
from alnoe.tls import ensure_cert

_STATE = Path(tempfile.mkdtemp(prefix="ohm1_tls_"))
_TLS = None


def setUpModule():
    global _TLS
    _TLS = ensure_cert(_STATE)          # one PowerShell run for the whole module


def tearDownModule():
    shutil.rmtree(_STATE, ignore_errors=False)


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _sign_key(device_key: str) -> str:
    return hmac.new(device_key.encode("utf-8"), b"ohm1-sign-v1", hashlib.sha256).hexdigest()


def _sig(sign_key_hex: str, method: str, path: str, ts: int, nonce: str, body: bytes) -> str:
    msg = f"{method}\n{path}\n{ts}\n{nonce}\n{_sha(body)}".encode("utf-8")
    return hmac.new(bytes.fromhex(sign_key_hex), msg, hashlib.sha256).hexdigest()


_CLIENT_CTX = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
_CLIENT_CTX.check_hostname = False
_CLIENT_CTX.verify_mode = ssl.CERT_NONE        # see module docstring: pin is checked server-side here, phone-side live


class _Case(unittest.TestCase):
    def setUp(self):
        self.devices = Path(tempfile.mkdtemp()) / "devices.json"
        self.srv = AlnoeServer(host="127.0.0.1", port=0, tls=_TLS, devices_path=self.devices)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def url(self, path):
        return f"https://127.0.0.1:{self.srv.server_port}{path}"

    def raw(self, method, path, body=b"", headers=None):
        req = urllib.request.Request(self.url(path), data=body if method == "POST" else None,
                                     headers=dict(headers or {}), method=method)
        if method == "POST":
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, context=_CLIENT_CTX, timeout=10) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def pair(self):
        qr = json.loads(self.srv.qr_store.issue_qr_payload(self.url(""), server_id=self.srv.server_id,
                                                           **({"tls_pin": self.srv.tls_pin} if _accepts_pin() else {})))
        code, _, body = self.raw("POST", "/pair/claim", json.dumps(
            {"bootstrap_nonce": qr["bootstrap_nonce"], "device_name": "t"}).encode())
        self.assertEqual(code, 200, body)
        claim = json.loads(body)
        return claim["device_id"], _sign_key(claim["device_key"]), claim["device_key"]

    def signed(self, method, path, body_obj=None, *, dev, key, ts=None, nonce=None, sign_path=None, sign_body=None):
        body = b"" if body_obj is None else json.dumps(body_obj).encode()
        ts = int(time.time()) if ts is None else ts
        nonce = nonce or secrets.token_urlsafe(18)
        sig = _sig(key, method, sign_path or path, ts, nonce, body if sign_body is None else sign_body)
        code, hdrs, resp = self.raw(method, path, body, {"X-Ohm-Device": dev, "X-Ohm-Ts": str(ts),
                                                         "X-Ohm-Nonce": nonce, "X-Ohm-Sig": sig})
        return code, hdrs, resp, nonce

    def resp_sig_ok(self, key, nonce, code, hdrs, resp):
        got = {k.lower(): v for k, v in hdrs.items()}.get("x-ohm-resp-sig")
        want = hmac.new(bytes.fromhex(key), f"{nonce}\n{code}\n{_sha(resp)}".encode(), hashlib.sha256).hexdigest()
        return got is not None and hmac.compare_digest(got, want)


def _accepts_pin():
    import inspect
    from alnoe.pair.qr import QRPairStore
    return "tls_pin" in inspect.signature(QRPairStore.issue_qr_payload).parameters


class TestCert(unittest.TestCase):
    def test_files_pin_and_loadable(self):
        cert, key = Path(_TLS["cert"]), Path(_TLS["key"])
        self.assertTrue(cert.read_text().startswith("-----BEGIN CERTIFICATE-----"))
        self.assertTrue(key.read_text().startswith("-----BEGIN PRIVATE KEY-----"))
        self.assertEqual(_TLS["pin"], _sha(ssl.PEM_cert_to_DER_cert(cert.read_text())))
        self.assertRegex(_TLS["pin"], r"^[0-9a-f]{64}$")
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(str(cert), str(key))

    def test_existing_cert_is_never_replaced(self):
        before = Path(_TLS["cert"]).read_bytes(), Path(_TLS["key"]).read_bytes()
        again = ensure_cert(_STATE)
        self.assertEqual(again["pin"], _TLS["pin"])
        self.assertEqual((Path(again["cert"]).read_bytes(), Path(again["key"]).read_bytes()), before)

    def test_key_file_is_private_to_this_user(self):
        if os.name == "nt":
            out = subprocess.run(["icacls", str(_TLS["key"])], capture_output=True, text=True, errors="replace").stdout
            for broad in ("Everyone", "BUILTIN\\Users", "Authenticated Users"):
                self.assertNotIn(broad, out)
            self.assertIn(os.environ.get("USERNAME", "").lower(), out.lower())
        else:
            import stat
            self.assertEqual(stat.S_IMODE(Path(_TLS["key"]).stat().st_mode), 0o600)


class TestServerTls(_Case):
    def test_server_pin_matches_file_and_health_shows_it(self):
        self.assertEqual(self.srv.tls_pin, _TLS["pin"])
        code, _, body = self.raw("GET", "/health")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["tls_pin"], _TLS["pin"])

    def test_plain_http_is_refused_off_loopback(self):
        with self.assertRaises(ValueError):
            AlnoeServer(host="0.0.0.0", port=0)
        plain = AlnoeServer(host="127.0.0.1", port=0)       # loopback without TLS is allowed (tests, USB)
        self.assertIsNone(plain.tls_pin)
        plain.server_close()

    def test_qr_carries_https_and_pin(self):
        qr = json.loads(self.srv.qr_store.issue_qr_payload(self.url(""), server_id=self.srv.server_id,
                                                           tls_pin=self.srv.tls_pin))
        self.assertTrue(qr["base_url"].startswith("https://"))
        self.assertEqual(qr["tls_pin"], _TLS["pin"])


class TestSignedRequests(_Case):
    def test_pairing_stores_sign_key_not_the_device_key(self):
        dev, key, raw_key = self.pair()
        text = self.devices.read_text(encoding="utf-8")
        self.assertIn(key, text)
        self.assertNotIn(raw_key, text)
        if os.name == "nt":
            out = subprocess.run(["icacls", str(self.devices)], capture_output=True, text=True, errors="replace").stdout
            self.assertNotIn("Everyone", out)
            self.assertNotIn("BUILTIN\\Users", out)
        else:
            import stat
            self.assertEqual(stat.S_IMODE(self.devices.stat().st_mode), 0o600)

    def test_signed_get_and_post_work_and_responses_are_signed(self):
        dev, key, _ = self.pair()
        code, hdrs, resp, nonce = self.signed("GET", "/stream", dev=dev, key=key)
        self.assertEqual(code, 200, resp)
        self.assertTrue(self.resp_sig_ok(key, nonce, code, hdrs, resp))
        code, hdrs, resp, nonce = self.signed("POST", "/reply", {"text": "@agy hello", "target_agent": "agy",
                                                                 "shown_target": "agy"}, dev=dev, key=key)
        self.assertEqual(code, 200, resp)
        self.assertTrue(self.resp_sig_ok(key, nonce, code, hdrs, resp))

    def test_timestamp_inside_the_window_is_accepted(self):
        dev, key, _ = self.pair()
        code, *_ = self.signed("GET", "/stream", dev=dev, key=key, ts=int(time.time()) - 50)
        self.assertEqual(code, 200)

    def _assert_refused(self, code, hdrs):
        self.assertEqual(code, 401)
        self.assertNotIn("x-ohm-resp-sig", {k.lower() for k in hdrs})

    def test_refusals(self):
        dev, key, raw_key = self.pair()
        now = int(time.time())
        cases = {
            "old key header only": self.raw("GET", "/stream", headers={"X-Device-Key": raw_key})[:2],
            "no headers": self.raw("GET", "/stream")[:2],
            "wrong signature": self.raw("GET", "/stream", headers={"X-Ohm-Device": dev, "X-Ohm-Ts": str(now),
                                                                   "X-Ohm-Nonce": secrets.token_urlsafe(18),
                                                                   "X-Ohm-Sig": "0" * 64})[:2],
            # ts taken at send time with a margin: a value fixed at test start drifted inside the 60 s window on a
            # slow run (a request sent ~3 s later saw +58 s and was rightly accepted) - flaky test, not a server bug
            "stale ts": self.signed("GET", "/stream", dev=dev, key=key, ts=int(time.time()) - 75)[:2],
            "future ts": self.signed("GET", "/stream", dev=dev, key=key, ts=int(time.time()) + 75)[:2],
            "unknown device": self.signed("GET", "/stream", dev="dev_000000000000", key=key)[:2],
            "short nonce": self.signed("GET", "/stream", dev=dev, key=key, nonce="abc")[:2],
            "bad nonce chars": self.signed("GET", "/stream", dev=dev, key=key, nonce="a" * 20 + "!$")[:2],
            "query not signed": self.signed("GET", "/stream?since_seq=0", dev=dev, key=key, sign_path="/stream")[:2],
            "key from another device": self.signed("GET", "/stream", dev=dev, key=_sign_key("not-the-key"))[:2],
        }
        for name, (code, hdrs) in cases.items():
            with self.subTest(name):
                self._assert_refused(code, hdrs)

    def test_replayed_nonce_is_refused(self):
        dev, key, _ = self.pair()
        nonce = secrets.token_urlsafe(18)
        ts = int(time.time())
        first = self.signed("GET", "/stream", dev=dev, key=key, ts=ts, nonce=nonce)
        second = self.signed("GET", "/stream", dev=dev, key=key, ts=ts, nonce=nonce)
        self.assertEqual(first[0], 200)
        self._assert_refused(second[0], second[1])

    def test_altered_body_is_refused_and_changes_nothing(self):
        dev, key, _ = self.pair()
        before = len(self.srv.stream.list_messages())
        signed_for = json.dumps({"text": "@agy harmless", "target_agent": "agy", "shown_target": "agy"}).encode()
        code, hdrs, _, _ = self.signed("POST", "/reply", {"text": "@agy rm -rf everything", "target_agent": "agy",
                                                          "shown_target": "agy"}, dev=dev, key=key, sign_body=signed_for)
        self._assert_refused(code, hdrs)
        self.assertEqual(len(self.srv.stream.list_messages()), before)

    def test_a_refused_decide_does_not_decide(self):
        from alnoe.confirm import build_card
        dev, key, raw_key = self.pair()
        card = self.srv.post_approval_card("codex", build_card(cli="Codex", why_stopped="w", exact_action="echo x"))
        code, hdrs = self.raw("POST", "/decide", json.dumps({"message_id": card["id"], "approved": True}).encode(),
                              {"X-Device-Key": raw_key})[:2]
        self._assert_refused(code, hdrs)
        self.assertEqual(self.srv.broker.status(card["card_id"])["status"], "pending")

    def test_device_paired_before_sprint_15_must_re_pair(self):
        dev, key, raw_key = self.pair()
        data = json.loads(self.devices.read_text(encoding="utf-8"))
        for meta in data.values():                      # strip the new field: what an old devices.json looks like
            meta.pop("sign_key", None)
        self.devices.write_text(json.dumps(data), encoding="utf-8")
        old = AlnoeServer(host="127.0.0.1", port=0, tls=_TLS, devices_path=self.devices)
        threading.Thread(target=old.serve_forever, daemon=True).start()
        self.addCleanup(old.server_close)
        self.addCleanup(old.shutdown)
        self.srv = old
        code, hdrs, *_ = self.signed("GET", "/stream", dev=dev, key=key)
        self._assert_refused(code, hdrs)


if __name__ == "__main__":
    unittest.main()


class TestReplayAfterRestart(_Case):
    """Claude's probe after the build: the nonce cache lives in memory, so a server restart forgot it and a request
    captured just before the restart was accepted again (200). A request signed before the server started is refused."""

    def test_request_signed_before_a_restart_is_refused_after_it(self):
        dev, key, _ = self.pair()
        ts, nonce = int(time.time()), secrets.token_urlsafe(18)
        sig = _sig(key, "GET", "/stream", ts, nonce, b"")
        headers = {"X-Ohm-Device": dev, "X-Ohm-Ts": str(ts), "X-Ohm-Nonce": nonce, "X-Ohm-Sig": sig}
        self.assertEqual(self.raw("GET", "/stream", headers=headers)[0], 200)
        time.sleep(6)                                          # past the 5 s clock allowance
        self.srv.shutdown()
        self.srv.server_close()
        self.srv = AlnoeServer(host="127.0.0.1", port=0, tls=_TLS, devices_path=self.devices)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        code, hdrs, _ = self.raw("GET", "/stream", headers=headers)
        self.assertEqual(code, 401)
        fresh = self.signed("GET", "/stream", dev=dev, key=key)
        self.assertEqual(fresh[0], 200)                        # a request signed after the restart still works
