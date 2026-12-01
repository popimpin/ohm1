"""Named per-agent session metadata and token usage tracking for Ohm1.

Standard library only. Persists user-chosen session names atomically to
`<state_dir>/sessions.json` and tracks in-memory live token usage reports.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

from alnoe.tls import restrict_to_user

IDLE_WINDOW_SECONDS = 600.0
MAX_NAME_LENGTH = 40


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_session_name(name: Any) -> str:
    """Validate and trim a session name (1-40 chars, single line)."""
    if not isinstance(name, str):
        raise ValueError("Session name must be text.")
    if "\n" in name or "\r" in name:
        raise ValueError("Session name must be a single line.")
    trimmed = name.strip()
    if not trimmed:
        raise ValueError("Session name cannot be empty.")
    if len(trimmed) > MAX_NAME_LENGTH:
        raise ValueError(f"Session name must be at most {MAX_NAME_LENGTH} characters.")
    return trimmed


class SessionStore:
    """Thread-safe store for per-agent session names and latest usage reports."""

    def __init__(
        self,
        agents: Mapping[str, Mapping[str, Any]],
        *,
        path: Optional[Path] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._agents: Dict[str, Dict[str, Any]] = {aid: dict(info) for aid, info in agents.items()}
        self._path = Path(path) if path is not None else None
        self._clock = clock
        self._lock = threading.RLock()
        self._names: Dict[str, str] = {}
        self._usage: Dict[str, Dict[str, Any]] = {}
        self._load_names()

    def _load_names(self) -> None:
        if self._path is None or not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return
        if not isinstance(raw, dict):
            return
        names_obj = raw.get("names") if isinstance(raw.get("names"), dict) else raw
        for aid, val in names_obj.items():
            if aid not in self._agents or not isinstance(val, str):
                continue
            try:
                self._names[aid] = validate_session_name(val)
            except ValueError:
                continue

    def _save_names_locked(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "names": dict(self._names)}
        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.",
            suffix=".tmp",
            dir=str(self._path.parent),
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(temp_path, 0o600)
            except OSError:
                pass
            restrict_to_user(temp_path)
            os.replace(temp_path, self._path)
        finally:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass

    def _require_agent(self, agent: str) -> str:
        if not isinstance(agent, str) or agent not in self._agents:
            raise KeyError(agent)
        return agent

    def rename(self, agent: str, name: str) -> str:
        aid = self._require_agent(agent)
        clean = validate_session_name(name)
        with self._lock:
            self._names[aid] = clean
            self._save_names_locked()
        return clean

    def report_usage(
        self,
        agent: str,
        *,
        model: str,
        context_tokens: int,
        context_window: Optional[int] = None,
        turn_tokens: Optional[int] = None,
    ) -> Dict[str, Any]:
        aid = self._require_agent(agent)
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Model name is required.")
        if not _is_strict_int(context_tokens) or context_tokens < 0:
            raise ValueError("context_tokens must be a non-negative integer.")
        if context_window is not None and (not _is_strict_int(context_window) or context_window <= 0):
            raise ValueError("context_window must be a positive integer.")
        if turn_tokens is not None and (not _is_strict_int(turn_tokens) or turn_tokens < 0):
            raise ValueError("turn_tokens must be a non-negative integer.")

        percent = round(100 * context_tokens / context_window) if context_window is not None else None
        entry = {
            "model": model.strip(),
            "context_tokens": context_tokens,
            "context_window": context_window,
            "percent": percent,
            "turn_tokens": turn_tokens,
            "ts": round(float(self._clock()), 3),
        }
        with self._lock:
            self._usage[aid] = entry
        return dict(entry)

    def _state_for(
        self,
        aid: str,
        *,
        last_ts: Optional[float],
        bridges: Mapping[str, Any],
        now: float,
    ) -> str:
        bridge = bridges.get(aid)
        if bridge is not None:
            return "working" if bool(getattr(bridge, "busy", False)) else "ready"
        if last_ts is not None and (now - float(last_ts)) <= IDLE_WINDOW_SECONDS:
            return "idle"
        return "offline"

    def entry_for(
        self,
        agent: str,
        *,
        messages: List[Dict[str, Any]],
        bridges: Mapping[str, Any],
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        aid = self._require_agent(agent)
        ts_now = float(self._clock()) if now is None else float(now)
        last_ts: Optional[float] = None
        for msg in messages:
            if msg.get("agent") == aid and isinstance(msg.get("ts"), (int, float)):
                val = float(msg["ts"])
                if last_ts is None or val > last_ts:
                    last_ts = val
        with self._lock:
            name = self._names.get(aid) or str(self._agents[aid].get("label") or aid)
            usage = dict(self._usage[aid]) if aid in self._usage else None
        return {
            "agent": aid,
            "name": name,
            "state": self._state_for(aid, last_ts=last_ts, bridges=bridges, now=ts_now),
            "last_ts": last_ts,
            "usage": usage,
        }

    def list_sessions(
        self,
        *,
        messages: List[Dict[str, Any]],
        bridges: Mapping[str, Any],
        now: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        ts_now = float(self._clock()) if now is None else float(now)
        latest_by_agent: Dict[str, float] = {}
        for msg in messages:
            aid = msg.get("agent")
            ts_val = msg.get("ts")
            if aid in self._agents and isinstance(ts_val, (int, float)):
                val = float(ts_val)
                if aid not in latest_by_agent or val > latest_by_agent[aid]:
                    latest_by_agent[aid] = val

        with self._lock:
            names = dict(self._names)
            usages = {aid: dict(u) for aid, u in self._usage.items()}

        out: List[Dict[str, Any]] = []
        for aid, info in self._agents.items():
            last_ts = latest_by_agent.get(aid)
            out.append(
                {
                    "agent": aid,
                    "name": names.get(aid) or str(info.get("label") or aid),
                    "state": self._state_for(aid, last_ts=last_ts, bridges=bridges, now=ts_now),
                    "last_ts": last_ts,
                    "usage": usages.get(aid),
                }
            )
        return out
