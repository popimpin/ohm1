"""Checks pairing, authentication, identity persistence, and health endpoint behavior."""
import hashlib
import hmac
import json
import secrets
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

from alnoe.approve import ApprovalBroker
from alnoe.confirm import build_card
from alnoe.pair.qr import QRPairStore
from alnoe.server import AlnoeServer
from alnoe.workspace.stream import WorkspaceStream


def _auth_headers(claim: dict, method: str, url: str, data: bytes):
    ts = int(time.time())
    nonce = secrets.token_urlsafe(18)
    sign_key = hmac.new(claim["device_key"].encode("utf-8"), b"ohm1-sign-v1", hashlib.sha256).digest()
    split = urllib.parse.urlsplit(url)
    path = split.path + (f"?{split.query}" if split.query else "")
    body_hash = hashlib.sha256(data).hexdigest()
    message = f"{method}\n{path}\n{ts}\n{nonce}\n{body_hash}".encode("utf-8")
    signature = hmac.new(sign_key, message, hashlib.sha256).hexdigest()
    return {"X-Ohm-Device": claim["device_id"], "X-Ohm-Ts": str(ts),
            "X-Ohm-Nonce": nonce, "X-Ohm-Sig": signature}


def _http(url: str, *, method: str = "GET", body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = dict(headers or {})
    if "device_id" in hdrs and "device_key" in hdrs:
        hdrs = _auth_headers(hdrs, method, url, data or b"")
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


class TestAlnoeServer(unittest.TestCase):
    def setUp(self) -> None:
        self.qr = QRPairStore(ttl_seconds=60.0)
        self.broker = ApprovalBroker()
        self.stream = WorkspaceStream()
        self.srv = AlnoeServer(
            host="127.0.0.1",
            port=0,
            qr_store=self.qr,
            broker=self.broker,
            stream=self.stream,
        )
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.srv.server_port}"

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()

    def test_negative_control_unauthenticated_and_empty_key_return_401(self) -> None:
        """Negative control: missing, empty, or bogus device key must return 401."""
        for path, method, body in [
            ("/stream", "GET", None),
            ("/reply", "POST", {"text": "ok"}),
            ("/decide", "POST", {"message_id": "msg_000001", "approved": True}),
        ]:
            code1, _ = _http(self.base + path, method=method, body=body)
            self.assertEqual(code1, 401, f"Expected 401 without header on {path}")

            code2, _ = _http(self.base + path, method=method, body=body, headers={"X-Device-Key": ""})
            self.assertEqual(code2, 401, f"Expected 401 on empty X-Device-Key for {path}")

            code3, _ = _http(self.base + path, method=method, body=body, headers={"X-Device-Key": "bogus_key"})
            self.assertEqual(code3, 401, f"Expected 401 on bogus X-Device-Key for {path}")

    def test_negative_control_reused_or_expired_qr_rejected(self) -> None:
        payload = json.loads(self.qr.issue_qr_payload("https://pc.example.invalid"))
        nonce = payload["bootstrap_nonce"]

        code1, res1 = _http(
            self.base + "/pair/claim",
            method="POST",
            body={"bootstrap_nonce": nonce, "device_name": "Fold"},
        )
        self.assertEqual(code1, 200)
        self.assertTrue(res1["ok"])
        self.assertTrue(res1["device_key"])

        # Reusing same nonce must fail
        code2, _ = _http(
            self.base + "/pair/claim",
            method="POST",
            body={"bootstrap_nonce": nonce, "device_name": "Fold"},
        )
        self.assertEqual(code2, 401)

    def test_full_pair_ask_reply_and_approve_roundtrip(self) -> None:
        payload = json.loads(self.qr.issue_qr_payload("https://pc.example.invalid"))
        code, claim = _http(
            self.base + "/pair/claim",
            method="POST",
            body={"bootstrap_nonce": payload["bootstrap_nonce"], "device_name": "Fold"},
        )
        self.assertEqual(code, 200)
        hdr = claim

        ask_msg = self.stream.post_agent("agy", kind="ask", text="Which branch?", sender="agy")
        card = build_card(
            cli="codex",
            why_stopped="Codex wants to push.",
            exact_action="git push origin sprint-13",
            target="origin/sprint-13",
        )
        card_msg = self.stream.post_approval_card("codex", card, broker=self.broker, sender="codex")

        st_code, st_data = _http(self.base + "/stream", headers=hdr)
        self.assertEqual(st_code, 200)
        self.assertEqual(st_data["suggested"]["agent"], "agy")
        self.assertEqual(len(st_data["messages"]), 2)

        # Answer pre-locked ask without tapping
        r_code, r_data = _http(
            self.base + "/reply",
            method="POST",
            body={"text": "sprint-13", "target_agent": "agy", "shown_target": "agy", "reply_to": ask_msg["id"]},
            headers=hdr,
        )
        self.assertEqual(r_code, 200)
        self.assertEqual(r_data["reply"]["target_agent"], "agy")

        # Approve card via phone endpoint -> ApprovalBroker.decide(via="phone")
        d_code, d_data = _http(
            self.base + "/decide",
            method="POST",
            body={"message_id": card_msg["id"], "approved": True},
            headers=hdr,
        )
        self.assertEqual(d_code, 200)
        self.assertEqual(d_data["decision"]["status"], "approved")
        self.assertEqual(self.broker.status(card_msg["card_id"])["status"], "approved")


if __name__ == "__main__":
    unittest.main()


class TestServerIdentity(unittest.TestCase):
    """Fix 1 (2026-11-26): the PC has a stable public identity the phone pins, so a 401 from the wrong server
    can be told apart from 'my PC forgot me' and the phone never wipes its pairing on a 401."""

    def _serve(self, **kw):
        import threading
        srv = AlnoeServer(host="127.0.0.1", port=0, **kw)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv

    def _get(self, srv, path, key=None):
        import json, urllib.request, urllib.error
        url = f"http://127.0.0.1:{srv.server_port}{path}"
        headers = _auth_headers(key, "GET", url, b"") if isinstance(key, dict) else {}
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_identity_survives_restart_and_differs_between_pcs(self):
        import tempfile
        from pathlib import Path
        d = Path(tempfile.mkdtemp())
        a = self._serve(devices_path=d / "devices.json", identity_path=d / "server_id")
        _, h1 = self._get(a, "/health")
        a.shutdown(); a.server_close()
        b = self._serve(devices_path=d / "devices.json", identity_path=d / "server_id")
        _, h2 = self._get(b, "/health")
        other = self._serve()
        _, h3 = self._get(other, "/health")
        self.assertTrue(h1["server_id"].startswith("pc_"))
        self.assertEqual(h1["server_id"], h2["server_id"])
        self.assertNotEqual(h1["server_id"], h3["server_id"])

    def test_claim_and_qr_carry_the_same_identity(self):
        import json, urllib.request
        srv = self._serve()
        qr = json.loads(srv.qr_store.issue_qr_payload("http://x", server_id=srv.server_id))
        req = urllib.request.Request(
            f"http://127.0.0.1:{srv.server_port}/pair/claim",
            data=json.dumps({"bootstrap_nonce": qr["bootstrap_nonce"], "device_name": "t"}).encode(),
            headers={"Content-Type": "application/json"})
        claim = json.loads(urllib.request.urlopen(req).read())
        self.assertEqual(qr["server_id"], srv.server_id)
        self.assertEqual(claim["server_id"], srv.server_id)
        code, _ = self._get(srv, "/stream", key=claim)
        self.assertEqual(code, 200)

    def test_health_sends_no_secret(self):
        srv = self._serve()
        _, h = self._get(srv, "/health")
        self.assertEqual(set(h), {"ok", "app", "server_id"})

    def test_corrupt_identity_file_is_replaced_not_trusted(self):
        import tempfile
        from pathlib import Path
        p = Path(tempfile.mkdtemp()) / "server_id"
        p.write_text("x", encoding="utf-8")
        srv = self._serve(identity_path=p)
        self.assertTrue(srv.server_id.startswith("pc_") and len(srv.server_id) >= 20)
        self.assertEqual(p.read_text(encoding="utf-8"), srv.server_id)
