"""Checks codex approval cards: readable actions, redaction, fast replies and clearing pending cards."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from alnoe.confirm import build_card
from alnoe.server import AlnoeServer

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "fake_codex_appserver.py"
PS = '"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command "Set-Content -LiteralPath shell.txt -Value hello"'


def _auth_headers(claim, method, path, body):
    ts = int(time.time())
    nonce = secrets.token_urlsafe(18)
    sign_key = hmac.new(claim["device_key"].encode("utf-8"), b"ohm1-sign-v1", hashlib.sha256).digest()
    body_hash = hashlib.sha256(body).hexdigest()
    message = f"{method}\n{path}\n{ts}\n{nonce}\n{body_hash}".encode("utf-8")
    signature = hmac.new(sign_key, message, hashlib.sha256).hexdigest()
    return {"X-Ohm-Device": claim["device_id"], "X-Ohm-Ts": str(ts),
            "X-Ohm-Nonce": nonce, "X-Ohm-Sig": signature}


def _wait(pred, timeout=10.0, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out waiting for " + what)


class _ServerCase(unittest.TestCase):
    def setUp(self):
        self.srv = AlnoeServer(host="127.0.0.1", port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.root = Path(tempfile.mkdtemp())
        self.bridges = []
        self.addCleanup(lambda: [b.stop() for b in self.bridges])

    def url(self, path):
        return f"http://127.0.0.1:{self.srv.server_port}{path}"

    def pair(self):
        qr = json.loads(self.srv.qr_store.issue_qr_payload("http://x", server_id=self.srv.server_id))
        req = urllib.request.Request(self.url("/pair/claim"), data=json.dumps(
            {"bootstrap_nonce": qr["bootstrap_nonce"], "device_name": "t"}).encode(),
            headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req).read())

    def post(self, path, body, key=None):
        headers = {"Content-Type": "application/json"}
        data = json.dumps(body).encode()
        if isinstance(key, dict):
            headers.update(_auth_headers(key, "POST", path, data))
        req = urllib.request.Request(self.url(path), data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def stream(self, key):
        req = urllib.request.Request(self.url("/stream"), headers=_auth_headers(key, "GET", "/stream", b""))
        return json.loads(urllib.request.urlopen(req).read())["messages"]

    def bridge(self, steps):
        from alnoe.bridge.codex_appserver import CodexBridge
        sc, rec = self.root / f"s{len(self.bridges)}.json", self.root / f"r{len(self.bridges)}.json"
        sc.write_text(json.dumps({"thread_id": "t", "turns": [{"steps": steps}]}), encoding="utf-8")
        ws = self.root / f"ws{len(self.bridges)}"
        ws.mkdir()
        b = CodexBridge(self.srv, cwd=str(ws), command=[sys.executable, str(FIXTURE), str(sc), str(rec)])
        self.bridges.append(b)
        b.start()
        return b, ws, rec

    def card(self, fragment):
        for m in self.srv.stream.list_messages():
            if m.get("kind") == "approval_card" and fragment in m["card"]["exact_action"]:
                return m
        return None


class TestB15ReadableCard(_ServerCase):
    def test_command_actions_give_the_readable_action(self):
        b, ws, rec = self.bridge([{"kind": "command_approval", "id": "R1", "itemId": "i1", "command": PS,
                                   "commandActions": [{"type": "unknown", "command": "Set-Content -LiteralPath shell.txt -Value hello"}],
                                   "reason": "r", "await": True, "write_file": "shell.txt"}])
        b.send("go")
        m = _wait(lambda: self.card("powershell.exe"), what="card")
        self.assertEqual(m["card"]["readable_action"], "Set-Content -LiteralPath shell.txt -Value hello")
        self.assertEqual(m["card"]["exact_action"], PS)                   # unchanged: what Codex will run
        self.assertIn("Set-Content", m["card"]["headline"])
        self.assertNotIn("WindowsPowerShell", m["card"]["headline"])
        # approving still works: the broker digests exact_action, not the readable one
        self.srv.stream.decide_card(m["id"], approved=True, broker=self.srv.broker)
        _wait(lambda: (ws / "shell.txt").exists(), what="file after approve")

    def test_several_actions_are_joined(self):
        b, _, _ = self.bridge([{"kind": "command_approval", "id": "R2", "itemId": "i2", "command": PS,
                                "commandActions": [{"type": "unknown", "command": "a"}, {"type": "read", "command": "b",
                                                                                       "name": "b", "path": "b"}],
                                "await": True}])
        b.send("go")
        m = _wait(lambda: self.card("powershell.exe"), what="card")
        self.assertEqual(m["card"]["readable_action"], "a ; b")

    def test_unwraps_powershell_and_cmd_without_command_actions(self):
        cases = {
            PS: "Set-Content -LiteralPath shell.txt -Value hello",
            'powershell -NoProfile -Command "git status"': "git status",
            'C:\\Windows\\system32\\cmd.exe /c dir /b': "dir /b",
            'CMD /C "echo hi"': "echo hi",
            "git status": "git status",
        }
        steps = [{"kind": "command_approval", "id": f"U{i}", "itemId": f"u{i}", "command": c, "await": False}
                 for i, c in enumerate(cases)]
        b, _, _ = self.bridge(steps)
        b.send("go")
        _wait(lambda: len([m for m in self.srv.stream.list_messages() if m.get("kind") == "approval_card"]) == len(cases),
              what="all cards")
        got = {m["card"]["exact_action"]: m["card"]["readable_action"]
               for m in self.srv.stream.list_messages() if m.get("kind") == "approval_card"}
        self.assertEqual(got, cases)

    def test_readable_action_is_redacted(self):
        import os
        from alnoe.bridge.codex_appserver import CodexBridge
        secret = "s3cret-value-that-is-long-enough"
        env = dict(os.environ, OHM_PROBE_TOKEN=secret)
        sc, rec = self.root / "sx.json", self.root / "rx.json"
        sc.write_text(json.dumps({"thread_id": "t", "turns": [{"steps": [
            {"kind": "command_approval", "id": "X", "itemId": "x", "command": "echo ${ENV:OHM_PROBE_TOKEN}",
             "commandActions": [{"type": "unknown", "command": "echo ${ENV:OHM_PROBE_TOKEN}"}], "await": True}]}]}))
        (self.root / "wsx").mkdir()
        b = CodexBridge(self.srv, cwd=str(self.root / "wsx"), env=env,
                        command=[sys.executable, str(FIXTURE), str(sc), str(rec)])
        self.bridges.append(b)
        b.start()
        b.send("go")
        m = _wait(lambda: self.card("echo"), what="card")
        self.assertNotIn(secret, json.dumps(m))
        self.assertEqual(m["card"]["readable_action"], "echo [REDACTED]")

    def test_file_change_readable_equals_exact(self):
        b, _, _ = self.bridge([{"kind": "file_change_approval", "id": "F", "itemId": "f", "paths": ["a.txt"], "await": True}])
        b.send("go")
        m = _wait(lambda: self.card("Change files"), what="card")
        self.assertEqual(m["card"]["readable_action"], m["card"]["exact_action"])


class _SlowBridge:
    def __init__(self, delay, fail=False):
        self.delay, self.fail, self.got = delay, fail, []

    def send(self, text):
        time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("bridge exploded")
        self.got.append(text)


class TestB16ReplyDoesNotBlock(_ServerCase):
    def test_reply_returns_fast_and_text_still_reaches_the_bridge(self):
        key = self.pair()
        slow = _SlowBridge(3.0)
        self.srv.register_bridge("codex", slow)
        t0 = time.time()
        code, body = self.post("/reply", {"text": "@codex do it", "target_agent": "codex", "shown_target": "codex"}, key)
        self.assertEqual(code, 200, body)
        self.assertLess(time.time() - t0, 1.0)
        _wait(lambda: slow.got, timeout=8, what="bridge got the text")

    def test_bridge_failure_becomes_a_status_not_a_failed_reply(self):
        key = self.pair()
        self.srv.register_bridge("codex", _SlowBridge(0.0, fail=True))
        code, body = self.post("/reply", {"text": "@codex do it", "target_agent": "codex", "shown_target": "codex"}, key)
        self.assertEqual(code, 200, body)
        _wait(lambda: any(m.get("agent") == "codex" and m.get("kind") == "status" and "bridge exploded" in m["text"]
                          for m in self.srv.stream.list_messages()), what="failure status")


class TestC1Clear(_ServerCase):
    def _seed(self):
        s, b = self.srv, self.srv.broker
        s.post_agent("agy", kind="say", text="old chatter")
        s.post_agent("codex", kind="status", text="Codex finished")
        open_ask = s.post_agent("agy", kind="ask", text="still waiting on you?")
        pending = s.post_approval_card("codex", build_card(cli="Codex", why_stopped="w", exact_action="git push"))
        done = s.post_approval_card("codex", build_card(cli="Codex", why_stopped="w", exact_action="echo done"))
        s.stream.decide_card(done["id"], approved=False, broker=b)
        return open_ask, pending, done

    def test_clear_keeps_pending_cards_and_open_asks_only(self):
        key = self.pair()
        open_ask, pending, done = self._seed()
        before = len(self.stream(key))
        code, body = self.post("/clear", {}, key)
        self.assertEqual(code, 200, body)
        kept = self.stream(key)
        self.assertEqual({m["id"] for m in kept}, {open_ask["id"], pending["id"]})
        self.assertEqual(body["kept"], 2)
        self.assertEqual(body["cleared"], before - 2)

    def test_kept_card_can_still_be_decided_and_ids_keep_increasing(self):
        key = self.pair()
        _, pending, _ = self._seed()
        self.post("/clear", {}, key)
        code, body = self.post("/decide", {"message_id": pending["id"], "approved": True}, key)
        self.assertEqual(code, 200, body)
        new = self.srv.post_agent("agy", kind="say", text="after clear")
        old_ids = [int(pending["id"].split("_")[-1])]
        self.assertGreater(int(new["id"].split("_")[-1]), max(old_ids))
        self.assertIn(new["id"], {m["id"] for m in self.stream(key)})

    def test_approved_but_unconsumed_card_is_kept(self):
        key = self.pair()
        card = self.srv.post_approval_card("codex", build_card(cli="Codex", why_stopped="w", exact_action="echo x"))
        self.srv.stream.decide_card(card["id"], approved=True, broker=self.srv.broker)   # approved, not yet consumed
        self.post("/clear", {}, key)
        self.assertIn(card["id"], {m["id"] for m in self.stream(key)})

    def test_clear_needs_a_paired_device(self):
        self._seed()
        for key in (None, "", "bogus-key"):
            code, _ = self.post("/clear", {}, key)
            self.assertEqual(code, 401, key)
        self.assertGreaterEqual(len(self.srv.stream.list_messages()), 5)    # nothing was cleared


if __name__ == "__main__":
    unittest.main()
