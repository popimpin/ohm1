"""External approval broker for Ohm-Alnoe.

Never-blind guard: a decision comes from the person's phone or keyboard, within an expiry window, and is
consumed exactly once.
Standard library only; no tokens or network addresses.
"""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
from typing import Any, Callable, Dict, Optional

_REQUIRED_CARD_FIELDS = ("headline", "why_stopped", "exact_action", "target", "recent_actions", "risk")


class ApprovalError(PermissionError):
    """Raised when an approval card is missing, unapproved, expired, mismatched, or reused."""


def action_digest(exact_action: str) -> str:
    return hashlib.sha256(exact_action.strip().encode("utf-8")).hexdigest()[:24]


class ApprovalBroker:
    """In-memory broker separating card issuance, person decision, and single-use consumption."""

    def __init__(self, ttl_seconds: float = 900.0, clock: Callable[[], float] = time.time) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive.")
        self.ttl_seconds = float(ttl_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._cards: Dict[str, Dict[str, Any]] = {}

    def issue(self, card: Dict[str, Any]) -> str:
        """Register a validated confirm.py card and return its unique card_id."""
        if not isinstance(card, dict):
            raise ApprovalError("Approval card must be a dict.")
        missing = [k for k in _REQUIRED_CARD_FIELDS if k not in card]
        if missing:
            raise ApprovalError(f"Blind approval card missing fields: {missing}")
        exact_action = str(card.get("exact_action") or "").strip()
        why_stopped = str(card.get("why_stopped") or "").strip()
        if not exact_action or not why_stopped:
            raise ApprovalError("Blind approval card requires non-empty why_stopped and exact_action.")

        now = float(self._clock())
        card_id = "card_" + secrets.token_urlsafe(12)
        with self._lock:
            self._cards[card_id] = {
                "card_id": card_id,
                "card": dict(card),
                "exact_action": exact_action,
                "digest": action_digest(exact_action),
                "status": "pending",
                "via": None,
                "issued_at": now,
                "expires_at": now + self.ttl_seconds,
                "decided_at": None,
                "consumed_at": None,
            }
        return card_id

    def decide(self, card_id: str, *, approved: bool, via: str = "phone") -> Dict[str, Any]:
        """Record an external person decision (phone or keyboard) on a pending card."""
        if via not in ("phone", "keyboard", "rule"):
            raise ValueError("via must be 'phone', 'keyboard' or 'rule'.")
        now = float(self._clock())
        with self._lock:
            rec = self._cards.get(card_id)
            if rec is None:
                raise ApprovalError(f"Unknown card_id: {card_id!r}")
            if rec["status"] != "pending":
                raise ApprovalError(f"Card {card_id!r} is already {rec['status']}.")
            if now > float(rec["expires_at"]):
                rec["status"] = "expired"
                raise ApprovalError(f"Card {card_id!r} expired before decision.")
            rec["status"] = "approved" if approved else "declined"
            rec["via"] = via
            rec["decided_at"] = now
            return self._snapshot(rec)

    def status(self, card_id: str) -> Dict[str, Any]:
        """Return current status snapshot for `card_id`."""
        now = float(self._clock())
        with self._lock:
            rec = self._cards.get(card_id)
            if rec is None:
                raise ApprovalError(f"Unknown card_id: {card_id!r}")
            if rec["status"] in ("pending", "approved") and now > float(rec["expires_at"]):
                rec["status"] = "expired"
            return self._snapshot(rec)

    def consume(self, card_id: str, exact_action: str) -> Dict[str, Any]:
        """Verify an approved card matches `exact_action`, is unexpired, and mark it consumed."""
        cid = (card_id or "").strip()
        if not cid:
            raise ApprovalError("card_id is required.")
        action = (exact_action or "").strip()
        now = float(self._clock())

        with self._lock:
            rec = self._cards.get(cid)
            if rec is None:
                raise ApprovalError(f"Unknown or fabricated card_id: {cid!r}")
            if rec["status"] == "consumed":
                raise ApprovalError(f"Card {cid!r} has already been consumed (single-use).")
            if rec["status"] == "declined":
                raise ApprovalError(f"Card {cid!r} was declined.")
            if now > float(rec["expires_at"]):
                rec["status"] = "expired"
                raise ApprovalError(f"Card {cid!r} has expired.")
            if rec["status"] != "approved":
                raise ApprovalError(f"Card {cid!r} is not approved (status={rec['status']}).")
            if rec["digest"] != action_digest(action):
                raise ApprovalError(f"Card {cid!r} does not match exact_action.")
            rec["status"] = "consumed"
            rec["consumed_at"] = now
            return self._snapshot(rec)

    @staticmethod
    def _snapshot(rec: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "card_id": rec["card_id"],
            "status": rec["status"],
            "exact_action": rec["exact_action"],
            "via": rec["via"],
            "expires_at": rec["expires_at"],
        }
