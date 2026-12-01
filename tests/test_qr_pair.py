"""Checks QR pairing bootstrap codes, expiry, single use, and nonce cleanup."""
import json
import unittest

from alnoe.pair.qr import QRPairStore


class TestQRBootstrap(unittest.TestCase):
    PLACEHOLDER_HOST = "https://pc.example.invalid"

    def test_valid_bootstrap_payload_and_single_redeem(self) -> None:
        now = [1000.0]
        store = QRPairStore(ttl_seconds=60, clock=lambda: now[0])
        payload_json = store.issue_qr_payload(self.PLACEHOLDER_HOST)
        payload = json.loads(payload_json)

        self.assertEqual(payload["v"], 1)
        self.assertEqual(payload["base_url"], self.PLACEHOLDER_HOST)
        self.assertGreaterEqual(len(payload["bootstrap_nonce"]), 24)
        self.assertEqual(payload["expires_at"], 1060)

        # Must never contain any long-lived token or secret field
        forbidden_keys = {"token", "auth_token", "session_token", "access_token", "refresh_token", "secret", "api_key", "password"}
        self.assertTrue(forbidden_keys.isdisjoint({k.lower() for k in payload.keys()}))

        ok, reason = store.redeem(payload["bootstrap_nonce"])
        self.assertTrue(ok, reason)
        self.assertEqual(reason, "ok")

    def test_negative_control_expired_code_rejected(self) -> None:
        """Negative control: an expired bootstrap nonce must be rejected."""
        now = [1000.0]
        store = QRPairStore(ttl_seconds=60, clock=lambda: now[0])
        payload = json.loads(store.issue_qr_payload(self.PLACEHOLDER_HOST))

        now[0] = 1061.0  # 1 second past expiry
        ok, reason = store.redeem(payload["bootstrap_nonce"])
        self.assertFalse(ok)
        self.assertEqual(reason, "expired")

    def test_negative_control_reused_code_rejected(self) -> None:
        """Negative control: a bootstrap nonce cannot be redeemed twice."""
        now = [1000.0]
        store = QRPairStore(ttl_seconds=60, clock=lambda: now[0])
        payload = json.loads(store.issue_qr_payload(self.PLACEHOLDER_HOST))

        ok1, _ = store.redeem(payload["bootstrap_nonce"])
        self.assertTrue(ok1)

        ok2, reason2 = store.redeem(payload["bootstrap_nonce"])
        self.assertFalse(ok2)
        self.assertEqual(reason2, "already_used")

    def test_float_ttl_does_not_expire_early(self) -> None:
        """Fractional start time must not truncate TTL: valid at ttl-0.5s, expired at ttl+0.5s."""
        now = [1000.9]
        store = QRPairStore(ttl_seconds=60, clock=lambda: now[0])
        payload = json.loads(store.issue_qr_payload(self.PLACEHOLDER_HOST))

        now[0] = 1000.9 + 59.5  # ttl - 0.5s -> must still be valid
        ok_before, reason_before = store.redeem(payload["bootstrap_nonce"])
        self.assertTrue(ok_before, reason_before)

        payload2 = json.loads(store.issue_qr_payload(self.PLACEHOLDER_HOST))
        now[0] = (1000.9 + 59.5) + 60.5  # ttl + 0.5s -> must be expired
        ok_after, reason_after = store.redeem(payload2["bootstrap_nonce"])
        self.assertFalse(ok_after)
        self.assertEqual(reason_after, "expired")

    def test_used_nonces_swept_after_ttl_plus_grace(self) -> None:
        """Used nonces are swept once older than ttl + grace so store size returns to 0."""
        now = [1000.0]
        store = QRPairStore(ttl_seconds=60, grace_seconds=30, clock=lambda: now[0])
        payload1 = json.loads(store.issue_qr_payload(self.PLACEHOLDER_HOST))
        ok1, _ = store.redeem(payload1["bootstrap_nonce"])
        self.assertTrue(ok1)
        self.assertEqual(store.size(), 1)

        # Advance past ttl (60) + grace (30) = 90s; issuing next sweeps old used entry
        now[0] = 1091.0
        payload2 = json.loads(store.issue_qr_payload(self.PLACEHOLDER_HOST))
        self.assertEqual(store.size(), 1)  # only payload2 remains
        ok2, _ = store.redeem(payload2["bootstrap_nonce"])
        self.assertTrue(ok2)

        now[0] = 1182.0
        store.sweep()
        self.assertEqual(store.size(), 0)


if __name__ == "__main__":
    unittest.main()
