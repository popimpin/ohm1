"""60-second single-use QR bootstrap nonce generator and verifier.

Standard library only. The QR payload carries only a base URL, a short-lived
single-use nonce, and an expiry timestamp — never a long-lived secret or token.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from typing import Callable, Dict, Optional, Tuple


class QRPairStore:
    """In-memory single-use bootstrap nonce store with configurable TTL and used-nonce sweep."""

    def __init__(
        self,
        ttl_seconds: float = 60.0,
        grace_seconds: float = 30.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if ttl_seconds <= 0 or ttl_seconds > 300:
            raise ValueError("ttl_seconds must be between 0 and 300.")
        if grace_seconds < 0 or grace_seconds > 600:
            raise ValueError("grace_seconds must be between 0 and 600.")
        self.ttl_seconds = float(ttl_seconds)
        self.grace_seconds = float(grace_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._records: Dict[str, Dict[str, object]] = {}

    def _sweep_locked(self, now: float) -> int:
        to_delete = [
            nonce
            for nonce, rec in self._records.items()
            if (not rec["used"] and now > float(rec["expires_at"]))
            or (rec["used"] and now > float(rec["expires_at"]) + self.grace_seconds)
        ]
        for nonce in to_delete:
            del self._records[nonce]
        return len(to_delete)

    def sweep(self) -> int:
        """Remove expired unused nonces and used nonces older than TTL + grace."""
        now = float(self._clock())
        with self._lock:
            return self._sweep_locked(now)

    def size(self) -> int:
        """Return the number of active/grace-retained nonce entries in memory."""
        with self._lock:
            return len(self._records)

    def issue_qr_payload(self, base_url: str, server_id: Optional[str] = None,
                         tls_pin: Optional[str] = None) -> str:
        """Issue a fresh 60s bootstrap payload JSON string for QR rendering."""
        clean_url = (base_url or "").strip().rstrip("/")
        if not clean_url:
            raise ValueError("base_url is required.")

        now = float(self._clock())
        nonce = secrets.token_urlsafe(24)
        expires_at = now + self.ttl_seconds

        with self._lock:
            self._sweep_locked(now)
            self._records[nonce] = {
                "issued_at": now,
                "expires_at": expires_at,
                "used": False,
            }

        payload = {
            "v": 1,
            "base_url": clean_url,
            "bootstrap_nonce": nonce,
            "expires_at": round(expires_at, 3),
        }
        if server_id:
            payload["server_id"] = server_id      # public PC identity, pinned by the phone at pairing
        if tls_pin:
            payload["tls_pin"] = tls_pin
        return json.dumps(payload, separators=(",", ":"))

    def redeem(self, bootstrap_nonce: str) -> Tuple[bool, str]:
        """Validate and consume a bootstrap nonce once. Returns (ok, reason)."""
        nonce = (bootstrap_nonce or "").strip()
        if not nonce:
            return False, "missing"

        now = float(self._clock())
        with self._lock:
            rec = self._records.get(nonce)
            if rec is None:
                return False, "unknown"
            if rec["used"]:
                return False, "already_used"
            if now > float(rec["expires_at"]):
                return False, "expired"
            rec["used"] = True
            return True, "ok"
