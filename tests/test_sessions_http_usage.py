"""Checks HTTP session listing/rename and Codex token usage mapping."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from alnoe.agent_door import AgentDoor
from alnoe.bridge.codex_appserver import CodexBridge
from alnoe.server import AlnoeServer, _sign_key

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "codex_token_usage_sample.json"


def _sign_headers(method: str, path: str, body: bytes, device_id: str, sign_key_hex: str) -> dict[str, str]:
    ts = str(int(time.time()))
    nonce = secrets.token_urlsafe(16)
    body_hash = hashlib.sha256(body).hexdigest()
    canonical = f"{method}\n{path}\n{ts}\n{nonce}\n{body_hash}".encode("utf-8")
    sig = hmac.new(bytes.fromhex(sign_key_hex), canonical, hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-Ohm-Device": device_id,
        "X-Ohm-Ts": ts,
        "X-Ohm-Nonce": nonce,
        "X-Ohm-Sig": sig,
    }


def _signed_request(srv: AlnoeServer, method: str, path: str, device_id: str, sign_key_hex: str, body=None):
    raw = json.dumps(body).encode("utf-8") if body is not None else b""
    headers = _sign_headers(method, path, raw, device_id, sign_key_hex)
    req = urllib.request.Request(
        f"http://127.0.0.1:{srv.server_port}{path}",
        method=method,
        headers=headers,
        data=raw if body is not None else None,
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def _door_post(door: AgentDoor, path: str, body: dict, token: str):
    req = urllib.request.Request(
        f"http://127.0.0.1:{door.port}{path}",
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        data=json.dumps(body).encode("utf-8"),
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


class TestSprint25HttpAndDoor(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp(prefix="s25_http_"))
        self.srv = AlnoeServer(
            host="127.0.0.1",
            port=0,
            devices_path=self.state / "devices.json",
            sessions_path=self.state / "sessions.json",
        )
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

        # Pair a phone via QR bootstrap so signed routes work
        qr = json.loads(self.srv.qr_store.issue_qr_payload(f"http://127.0.0.1:{self.srv.server_port}"))
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.srv.server_port}/pair/claim",
            method="POST",
            headers={"Content-Type": "application/json"},
            data=json.dumps({"bootstrap_nonce": qr["bootstrap_nonce"], "device_name": "Phone"}).encode("utf-8"),
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            paired = json.loads(resp.read())
        self.device_id = paired["device_id"]
        self.sign_key = _sign_key(paired["device_key"])

        self.door = AgentDoor(self.srv, self.state, port=0)
        self.door.start()
        self.addCleanup(self.door.stop)
        self.token = self.door.token_path.read_text(encoding="utf-8").strip()

    def test_s4_http_get_sessions_and_rename(self):
        status, data = _signed_request(self.srv, "GET", "/sessions", self.device_id, self.sign_key)
        self.assertEqual(status, 200, data)
        self.assertIn("sessions", data)
        by_agent = {s["agent"]: s for s in data["sessions"]}
        self.assertIn("claude", by_agent)
        self.assertEqual(by_agent["claude"]["name"], "Claude")

        status, renamed = _signed_request(
            self.srv,
            "POST",
            "/sessions/rename",
            self.device_id,
            self.sign_key,
            {"agent": "claude", "name": "  Sprint Lead  "},
        )
        self.assertEqual(status, 200, renamed)
        self.assertEqual(renamed["name"], "Sprint Lead")

        status, after = _signed_request(self.srv, "GET", "/sessions", self.device_id, self.sign_key)
        self.assertEqual(status, 200)
        self.assertEqual({s["agent"]: s["name"] for s in after["sessions"]}["claude"], "Sprint Lead")

        # Bad inputs -> 400 with plain reason
        for bad_body in (
            {"agent": "claude", "name": "   "},
            {"agent": "claude", "name": "a\nb"},
            {"agent": "claude", "name": "x" * 41},
            {"agent": "nobody", "name": "Valid"},
        ):
            code, err = _signed_request(
                self.srv, "POST", "/sessions/rename", self.device_id, self.sign_key, bad_body
            )
            self.assertEqual(code, 400, (bad_body, err))
            self.assertTrue(err.get("error"))

    def test_u4_door_usage_and_validation(self):
        code, res = _door_post(
            self.door,
            "/agent/usage",
            {"agent": "claude", "model": "claude-opus", "context_tokens": 84000, "turn_tokens": 1200},
            self.token,
        )
        self.assertEqual(code, 200, res)
        self.assertEqual(res["usage"]["context_tokens"], 84000)
        self.assertIsNone(res["usage"]["percent"])

        by_agent = {s["agent"]: s for s in self.srv.sessions()}
        self.assertEqual(by_agent["claude"]["usage"]["context_tokens"], 84000)
        self.assertIsNone(by_agent["agy"]["usage"])

        # Bad usage -> 400
        for bad in (
            {"agent": "claude", "model": "claude-opus", "context_tokens": -5},
            {"agent": "claude", "model": "claude-opus", "context_tokens": 10, "context_window": 0},
            {"agent": "nobody", "model": "m", "context_tokens": 1},
        ):
            code, err = _door_post(self.door, "/agent/usage", bad, self.token)
            self.assertEqual(code, 400, (bad, err))

    def test_u2_codex_token_usage_fixture_maps_to_report_usage(self):
        self.assertTrue(FIXTURE.exists(), "captured codex fixture must exist")
        sample = json.loads(FIXTURE.read_text(encoding="utf-8"))
        bridge = CodexBridge(self.srv, cwd=str(self.state))
        bridge._model = "gpt-5-codex"
        self.assertFalse(bridge.busy)
        bridge._state = "working"
        self.assertTrue(bridge.busy)

        bridge._handle_notification(sample)
        usage = {s["agent"]: s for s in self.srv.sessions()}["codex"]["usage"]
        self.assertIsNotNone(usage)
        self.assertEqual(usage["model"], "gpt-5-codex")
        self.assertEqual(usage["context_tokens"], sample["params"]["tokenUsage"]["last"]["inputTokens"])
        self.assertEqual(usage["context_window"], sample["params"]["tokenUsage"]["modelContextWindow"])
        self.assertEqual(usage["turn_tokens"], sample["params"]["tokenUsage"]["last"]["outputTokens"])
        self.assertEqual(
            usage["percent"],
            round(100 * usage["context_tokens"] / usage["context_window"]),
        )


if __name__ == "__main__":
    unittest.main()
