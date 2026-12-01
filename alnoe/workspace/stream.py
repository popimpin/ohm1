"""Ordered single-workspace message stream for Ohm-Alnoe.

All agents post into one chronological stream. Agent identity and colour are
enforced from `agents.json` (never caller-supplied), replies must resolve to an
explicit target agent, and approval cards resolve through `ApprovalBroker.decide`.
Standard library only.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from alnoe.approve import ApprovalBroker
from alnoe.tls import restrict_to_user

DEFAULT_AGENTS_PATH = Path(__file__).resolve().with_name("agents.json")
PERSON_COLOUR = "#E6EDF3"
PERSON_BADGE = "YOU"
THREAD_LIMIT = 500
VALID_KINDS = ("say", "ask", "approval_card", "status", "result", "plan")
_AT_MENTION_RE = re.compile(r"^@([A-Za-z0-9_-]+)\b")
_COLON_PREFIX_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*)\s*:\s+")
_COMMA_PREFIX_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*)\s*,\s+")


class IdentityError(PermissionError):
    """Raised when an agent attempts to spoof another agent or override its colour."""


class AmbiguousReplyError(ValueError):
    """Raised when a person's reply does not resolve to an explicit target agent."""


def _linearize(channel_0_to_255: int) -> float:
    c = channel_0_to_255 / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def _relative_luminance(hex_colour: str) -> float:
    h = hex_colour.lstrip("#")
    if len(h) != 6:
        raise ValueError(f"Expected #RRGGBB hex colour, got {hex_colour!r}")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return 0.2126 * _linearize(r) + 0.7152 * _linearize(g) + 0.0722 * _linearize(b)


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    """Compute WCAG 2.1 contrast ratio between two #RRGGBB hex colours."""
    l1 = _relative_luminance(fg_hex)
    l2 = _relative_luminance(bg_hex)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def load_agents(agents_path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    path = Path(agents_path) if agents_path else DEFAULT_AGENTS_PATH
    data = json.loads(path.read_text(encoding="utf-8"))
    leads = [aid for aid, info in data.items() if info.get("role") == "lead"]
    if len(leads) != 1:
        raise ValueError(f"agents.json must define exactly one lead agent; found {leads!r}")
    return data


class WorkspaceStream:
    """Thread-safe ordered workspace stream shared by all agents and the person."""

    def __init__(
        self,
        *,
        agents_path: Optional[Path] = None,
        clock: Callable[[], float] = time.time,
        thread_path: Optional[Path] = None,
    ) -> None:
        self._agents = load_agents(agents_path)
        self._clock = clock
        self._thread_path = Path(thread_path) if thread_path is not None else None
        self._lock = threading.Lock()
        self._seq = 0
        self._messages: List[Dict[str, Any]] = []
        self._by_id: Dict[str, Dict[str, Any]] = {}
        self._plan_ids: Dict[Tuple[str, str], str] = {}
        if self._thread_path is not None:
            self._load_thread()

    @property
    def seq(self) -> int:
        with self._lock:
            return self._seq

    def sync_seq(self, seq: int) -> None:
        with self._lock:
            if int(seq) > self._seq:
                self._seq = int(seq)
                self._save_locked()

    def _move_damaged_thread_aside(self) -> None:
        assert self._thread_path is not None
        stamp = int(self._clock())
        candidate = self._thread_path.with_name(f"{self._thread_path.name}.{stamp}.bad")
        suffix = 1
        while candidate.exists():
            candidate = self._thread_path.with_name(f"{self._thread_path.name}.{stamp}.{suffix}.bad")
            suffix += 1
        try:
            os.replace(self._thread_path, candidate)
            print(f"[ohm1-thread] damaged thread file moved aside to {candidate.name}")
        except OSError as exc:
            print(f"[ohm1-thread] damaged thread file could not be moved aside: {exc}")

    def _load_thread(self) -> None:
        if self._thread_path is None or not self._thread_path.exists():
            return
        try:
            raw = self._thread_path.read_text(encoding="utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("thread root must be an object")
            messages_raw = data.get("messages")
            if not isinstance(messages_raw, list):
                raise ValueError("thread messages must be a list")
            seq_val = data.get("seq", 0)
            if isinstance(seq_val, bool) or not isinstance(seq_val, int) or seq_val < 0:
                raise ValueError("thread seq must be a non-negative integer")
            restored: List[Dict[str, Any]] = []
            max_id_num = 0
            for item in messages_raw[-THREAD_LIMIT:]:
                if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not isinstance(item.get("kind"), str):
                    raise ValueError("invalid message entry in thread")
                msg = dict(item)
                if msg.get("kind") == "approval_card" and msg.get("card_status") not in ("approved", "declined"):
                    msg["card_status"] = "expired"
                m_id = re.fullmatch(r"msg_([0-9]+)", msg["id"])
                if m_id:
                    max_id_num = max(max_id_num, int(m_id.group(1)))
                restored.append(msg)

            by_id = {msg["id"]: msg for msg in restored}
            plan_ids: Dict[Tuple[str, str], str] = {}
            raw_plan_ids = data.get("plan_ids", [])
            if isinstance(raw_plan_ids, list):
                for entry in raw_plan_ids:
                    if (
                        isinstance(entry, (list, tuple))
                        and len(entry) == 3
                        and all(isinstance(part, str) for part in entry)
                        and entry[2] in by_id
                    ):
                        plan_ids[(entry[0], entry[1])] = entry[2]
        except (OSError, ValueError, TypeError, KeyError):
            self._seq = 0
            self._messages = []
            self._by_id = {}
            self._plan_ids = {}
            self._move_damaged_thread_aside()
            return

        with self._lock:
            self._messages = restored
            self._by_id = by_id
            self._plan_ids = plan_ids
            self._seq = max(seq_val, max_id_num)

    def _save_locked(self) -> None:
        if self._thread_path is None:
            return
        self._thread_path.parent.mkdir(parents=True, exist_ok=True)
        messages = [dict(m) for m in self._messages[-THREAD_LIMIT:]]
        kept_ids = {m["id"] for m in messages}
        plan_ids = [
            [agent, turn_id, msg_id]
            for (agent, turn_id), msg_id in self._plan_ids.items()
            if msg_id in kept_ids
        ]
        payload = {
            "version": 1,
            "seq": self._seq,
            "messages": messages,
            "plan_ids": plan_ids,
        }
        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{self._thread_path.name}.",
            suffix=".tmp",
            dir=str(self._thread_path.parent),
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as temp_file:
                json.dump(payload, temp_file)
                temp_file.write("\n")
                temp_file.flush()
                os.fsync(temp_file.fileno())
            try:
                os.chmod(temp_path, 0o600)
            except OSError:
                pass
            restrict_to_user(temp_path)
            os.replace(temp_path, self._thread_path)
        finally:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass

    def _require_registered_agent(self, agent: str, *, sender: str, colour: Optional[str]) -> Dict[str, str]:
        if colour is not None:
            raise IdentityError("Agents cannot specify or override their own colour.")
        if agent not in self._agents:
            raise IdentityError(f"Unknown agent {agent!r}; not in agents.json registry.")
        if sender != agent:
            raise IdentityError(f"Sender {sender!r} cannot post as agent {agent!r}.")
        return self._agents[agent]

    def _append(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        self._messages.append(msg)
        self._by_id[msg["id"]] = msg
        self._save_locked()
        return dict(msg)

    def mark_auto(self, message_id: str) -> Dict[str, Any]:
        """Sprint 32: record that Ohm1's rule (not a person) approved this card, and keep that across restarts."""
        with self._lock:
            orig = self._by_id.get(message_id)
            if orig is None or orig.get("kind") != "approval_card":
                raise ValueError(f"Unknown approval_card message_id: {message_id!r}")
            orig["auto"] = True
            orig["card_status"] = "approved"
            self._save_locked()
            return dict(orig)

    def _next_id(self) -> str:
        self._seq += 1
        return f"msg_{self._seq:06d}"

    def post_agent(
        self,
        agent: str,
        *,
        kind: str,
        text: str,
        sender: str,
        reply_to: Optional[str] = None,
        target_agent: Optional[str] = None,
        colour: Optional[str] = None,
        result: Optional[Dict[str, Any]] = None,
        diff: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Post an ordinary or result message from a registered agent."""
        if kind not in ("say", "ask", "status", "result"):
            raise ValueError(f"Use post_approval_card() for approval_card or valid kind, got {kind!r}")
        reg = self._require_registered_agent(agent, sender=sender, colour=colour)
        clean_text = (text or "").strip()
        if not clean_text:
            raise ValueError("Message text cannot be empty.")

        with self._lock:
            msg = {
                "id": self._next_id(),
                "agent": agent,
                "colour": reg["colour"],
                "badge": reg["badge"],
                "kind": kind,
                "text": clean_text,
                "reply_to": reply_to,
                "ts": round(float(self._clock()), 3),
            }
            if target_agent is not None:
                msg["target_agent"] = target_agent
            if result is not None:
                msg["result"] = dict(result)
            if diff is not None:
                msg["diff"] = dict(diff)
            return self._append(msg)

    def upsert_plan(
        self,
        agent: str,
        turn_id: str,
        steps: List[Dict[str, str]],
        *,
        sender: str,
        explanation: Optional[str] = None,
    ) -> Dict[str, Any]:
        reg = self._require_registered_agent(agent, sender=sender, colour=None)
        if not turn_id:
            raise ValueError("Plan turn_id cannot be empty.")
        plan_steps = [dict(step) for step in steps]
        text = (explanation or "Plan").strip() or "Plan"
        with self._lock:
            key = (agent, turn_id)
            message_id = self._plan_ids.get(key)
            msg = self._by_id.get(message_id) if message_id is not None else None
            if msg is not None and msg.get("kind") == "plan":
                self._seq += 1
                msg.update({"text": text, "plan": plan_steps, "ts": round(float(self._clock()), 3)})
                self._save_locked()
                return dict(msg)
            msg = {
                "id": self._next_id(),
                "agent": agent,
                "colour": reg["colour"],
                "badge": reg["badge"],
                "kind": "plan",
                "text": text,
                "reply_to": None,
                "ts": round(float(self._clock()), 3),
                "plan": plan_steps,
            }
            self._plan_ids[key] = msg["id"]
            return self._append(msg)

    def post_approval_card(
        self,
        agent: str,
        card: Dict[str, Any],
        *,
        broker: ApprovalBroker,
        sender: str,
        text: Optional[str] = None,
        reply_to: Optional[str] = None,
        colour: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Issue an ApprovalBroker card_id and post it as an `approval_card` message."""
        reg = self._require_registered_agent(agent, sender=sender, colour=colour)
        card_id = broker.issue(card)
        summary = (text or card.get("headline") or "").strip()
        with self._lock:
            msg = {
                "id": self._next_id(),
                "agent": agent,
                "colour": reg["colour"],
                "badge": reg["badge"],
                "kind": "approval_card",
                "text": summary,
                "reply_to": reply_to,
                "ts": round(float(self._clock()), 3),
                "card_id": card_id,
                "card": dict(card),
                "card_status": "pending",
            }
            return self._append(msg)

    def decide_card(
        self,
        message_id: str,
        *,
        approved: bool,
        broker: ApprovalBroker,
        via: str = "phone",
    ) -> Dict[str, Any]:
        """Resolve an `approval_card` message through `ApprovalBroker.decide()`."""
        with self._lock:
            orig = self._by_id.get(message_id)
            if orig is None or orig.get("kind") != "approval_card":
                raise ValueError(f"Unknown approval_card message_id: {message_id!r}")
            if orig.get("card_status") == "expired":
                raise ValueError(f"Approval card {message_id!r} expired after restart.")
            card_id = orig["card_id"]
            target_agent = orig["agent"]

        decision = broker.decide(card_id, approved=approved, via=via)
        verdict_word = "Approved" if approved else "Declined"
        with self._lock:
            orig["card_status"] = "approved" if approved else "declined"
            status_msg = {
                "id": self._next_id(),
                "agent": "person",
                "colour": PERSON_COLOUR,
                "badge": PERSON_BADGE,
                "kind": "status",
                "text": f"{verdict_word} {target_agent} ({via}): "
                        f"{orig.get('card', {}).get('readable_action') or orig.get('card', {}).get('exact_action', '')}".strip(),
                "reply_to": message_id,
                "target_agent": target_agent,
                "ts": round(float(self._clock()), 3),
                "card_id": card_id,
                "decision": decision,
            }
            return self._append(status_msg)

    def post_person_status(self, text: str) -> Dict[str, Any]:
        """Append a person status line (e.g. phone-triggered git commit/push)."""
        with self._lock:
            status_msg = {
                "id": self._next_id(),
                "agent": "person",
                "colour": PERSON_COLOUR,
                "badge": PERSON_BADGE,
                "kind": "status",
                "text": str(text),
                "ts": round(float(self._clock()), 3),
            }
            return self._append(status_msg)

    def _extract_leading_agent(self, text: str) -> Optional[str]:
        """Extract a leading agent address (`@agy`, `Codex, ...`, `agy: ...`).

        Only a KNOWN agent name or an explicit `@name` addresses an agent.
        Explicit `@unknown` raises AmbiguousReplyError; any other leading word
        is plain text and returns None.
        """
        m_at = _AT_MENTION_RE.match(text)
        if m_at:
            cand = m_at.group(1).lower()
            if cand in self._agents:
                return cand
            raise AmbiguousReplyError(f"Unknown agent in @mention: {m_at.group(1)!r}")

        for rx in (_COLON_PREFIX_RE, _COMMA_PREFIX_RE):
            m = rx.match(text)
            if m:
                cand = m.group(1).lower()
                if cand in self._agents:
                    return cand

        return None

    def _waiting_queue_locked(self) -> List[Dict[str, Any]]:
        """Return oldest-first list of unanswered `ask` messages."""
        answered_ids = {
            m.get("reply_to")
            for m in self._messages
            if m.get("agent") == "person" and m.get("reply_to")
        }
        # Track latest person reply timestamp/index per target_agent to mark asks answered
        latest_reply_idx: Dict[str, int] = {}
        for idx, m in enumerate(self._messages):
            if m.get("agent") == "person" and m.get("target_agent"):
                latest_reply_idx[m["target_agent"]] = idx

        pending: List[Dict[str, Any]] = []
        for idx, m in enumerate(self._messages):
            if m.get("kind") != "ask":
                continue
            if m["id"] in answered_ids:
                continue
            if latest_reply_idx.get(m["agent"], -1) > idx:
                continue
            pending.append({
                "id": m["id"],
                "agent": m["agent"],
                "text": m["text"],
                "ts": m["ts"],
            })
        return pending

    def waiting_queue(self) -> List[Dict[str, Any]]:
        """Return ordered (oldest-first) list of unanswered asks."""
        with self._lock:
            return self._waiting_queue_locked()

    def clear(self, *, broker: ApprovalBroker) -> Dict[str, int]:
        """Archive old messages while retaining open asks and live approval cards."""
        with self._lock:
            open_ask_ids = {ask["id"] for ask in self._waiting_queue_locked()}

            def keep(msg: Dict[str, Any]) -> bool:
                if msg["id"] in open_ask_ids:
                    return True
                if msg.get("kind") != "approval_card":
                    return False
                return broker.status(msg["card_id"]).get("status") in ("pending", "approved")

            kept = [msg for msg in self._messages if keep(msg)]
            cleared = len(self._messages) - len(kept)
            self._messages = kept
            self._by_id = {msg["id"]: msg for msg in kept}
            self._plan_ids = {
                key: msg_id for key, msg_id in self._plan_ids.items() if msg_id in self._by_id
            }
            self._save_locked()
            return {"cleared": cleared, "kept": len(kept)}

    def lead_agent(self) -> str:
        for aid, info in self._agents.items():
            if info.get("role") == "lead":
                return aid
        raise ValueError("No lead agent configured.")

    def suggest_route(
        self,
        draft_text: str = "",
        *,
        notification_agent: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Deterministically pick {agent, kind, reason} using hierarchy:

        named agent -> waiting asker -> rule router -> lead (when draft_text non-empty).
        When nothing is open and draft_text is empty, returns agent=None.
        """
        from alnoe.workspace.router import route as rule_route

        clean = (draft_text or "").strip()
        if clean:
            named = self._extract_leading_agent(clean)
            if named is not None:
                return {"agent": named, "kind": "direct", "reason": "named_agent"}

        if notification_agent is not None:
            if notification_agent not in self._agents:
                raise AmbiguousReplyError(f"Unknown notification_agent {notification_agent!r}.")
            return {"agent": notification_agent, "kind": "notification", "reason": "notification"}

        with self._lock:
            queue = self._waiting_queue_locked()
            if queue:
                return {"agent": queue[0]["agent"], "kind": "reply", "reason": "waiting_ask"}

        if clean:
            routed = rule_route(clean)
            if routed is not None and routed["agent"] in self._agents:
                return {
                    "agent": routed["agent"],
                    "kind": routed.get("kind_label") or routed["kind"],
                    "reason": routed["reason"],
                }
            return {"agent": None, "kind": None, "reason": "tap_agent"}

        return {"agent": None, "kind": None, "reason": "none_open"}

    def tap_agent(
        self,
        chosen_agent: str,
        *,
        draft_text: str = "",
        corrections_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Override any router pick via spine tap; log correction if it differs or fills None."""
        if chosen_agent not in self._agents:
            raise IdentityError(f"Unknown agent {chosen_agent!r}.")
        from alnoe.workspace.router import record_correction, route as rule_route

        routed_res = rule_route(draft_text) if draft_text.strip() else None
        routed_agent = routed_res["agent"] if routed_res else None
        if draft_text.strip() and routed_agent != chosen_agent:
            record_correction(
                draft_text,
                routed=routed_agent,
                chosen=chosen_agent,
                path=corrections_path,
                ts=float(self._clock()),
            )
        return {"agent": chosen_agent, "kind": "tapped", "reason": "spine_tap"}

    def suggest_target(
        self,
        draft_text: str = "",
        *,
        notification_agent: Optional[str] = None,
    ) -> Optional[str]:
        """Return only the suggested agent id (or None when nothing is open and draft is empty)."""
        return self.suggest_route(draft_text, notification_agent=notification_agent)["agent"]

    def reply(
        self,
        text: str,
        *,
        target_agent: Optional[str] = None,
        reply_to: Optional[str] = None,
        shown_target: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Post a person's reply.

        Refuses if no target is provided, if `reply_to`/`target_agent`/leading-name
        disagree, or if `shown_target` (what the UI displayed) disagrees with the
        resolved target.
        """
        clean_text = (text or "").strip()
        if not clean_text:
            raise ValueError("Reply text cannot be empty.")

        leading_agent = self._extract_leading_agent(clean_text)

        resolved_candidates: List[str] = []
        with self._lock:
            if reply_to is not None:
                parent = self._by_id.get(reply_to)
                if parent is None or parent["agent"] not in self._agents:
                    raise AmbiguousReplyError(f"reply_to {reply_to!r} does not reference a registered agent message.")
                resolved_candidates.append(parent["agent"])
            if target_agent is not None:
                if target_agent not in self._agents:
                    raise AmbiguousReplyError(f"Unknown target_agent {target_agent!r}.")
                resolved_candidates.append(target_agent)
            if leading_agent is not None:
                resolved_candidates.append(leading_agent)

            distinct = set(resolved_candidates)
            if not distinct:
                raise AmbiguousReplyError(
                    "Reply must specify target_agent, reply_to, or @agent prefix; refusing to guess."
                )
            if len(distinct) > 1:
                raise AmbiguousReplyError(
                    f"Conflicting reply targets {sorted(distinct)}; refusing to guess."
                )
            resolved_target = next(iter(distinct))

            if shown_target is not None:
                if shown_target not in self._agents or shown_target != resolved_target:
                    raise AmbiguousReplyError(
                        f"Target changed between show ({shown_target!r}) and send ({resolved_target!r}); refusing."
                    )

            msg = {
                "id": self._next_id(),
                "agent": "person",
                "colour": PERSON_COLOUR,
                "badge": PERSON_BADGE,
                "kind": "say",
                "text": clean_text,
                "reply_to": reply_to,
                "target_agent": resolved_target,
                "ts": round(float(self._clock()), 3),
            }
            return self._append(msg)

    def list_messages(self, tail: Optional[int] = None) -> List[Dict[str, Any]]:
        """Return ordered workspace messages (optionally last `tail`)."""
        with self._lock:
            items = [dict(m) for m in self._messages]
        if tail is not None and tail >= 0:
            return items[-tail:]
        return items
