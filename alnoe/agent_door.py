"""Loopback HTTP door letting an already-running local agent reach the Ohm1 phone stream.

Standard library only. Binds strictly to loopback, authenticates every route with a
user-private bearer token, and advertises its active port via a discovery JSON file.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from alnoe.one_port import OnePortMixin
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from alnoe.approve import ApprovalError
from alnoe.cli.session import scrub_secrets
from alnoe.confirm import build_card, infer_risk
from alnoe.permissions import FREEDOM_VALUES, TODAY as DEFAULT_DOOR_POLICY
from alnoe.server import AlnoeServer
from alnoe.tls import restrict_to_user

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

# Claude Code tools that only steer Claude itself (plans, to-dos, sub-agents whose own tool calls are gated too).
# On the `guarded` freedom they run without asking; any tool not named here, including MCP tools, asks.
CLAUDE_ROUTINE_TOOLS = frozenset({"TodoWrite", "Task", "Agent", "Skill", "ToolSearch", "EnterPlanMode",
                                  "ExitPlanMode", "BashOutput", "KillShell", "KillBash", "TaskStop", "Monitor"})
CLAUDE_FILE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})


def claude_action_kind(tool: str) -> str:
    """What the guard rule should read a Claude card as: a shell command, a file change, or another tool."""
    if tool in ("Bash", "PowerShell"):
        return "command"
    if tool in CLAUDE_FILE_TOOLS:
        return "files"
    if tool in CLAUDE_ROUTINE_TOOLS:
        return "routine"
    return "tool"
DEFAULT_DOOR_PORT = 8766


def _atomic_write_json(path: Path, data: Dict[str, Any], *, restrict: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        if restrict:
            try:
                os.chmod(temp_path, 0o600)
            except OSError:
                pass
            restrict_to_user(temp_path)
        os.replace(temp_path, path)
    finally:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass


def _load_or_create_token(token_path: Path) -> str:
    if token_path.exists():
        try:
            existing = token_path.read_text(encoding="utf-8").strip()
            if len(existing) >= 32:
                return existing
        except OSError:
            pass
    token = secrets.token_urlsafe(32)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{token_path.name}.",
        suffix=".tmp",
        dir=str(token_path.parent),
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(token + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temp_path, 0o600)
        except OSError:
            pass
        restrict_to_user(temp_path)
        os.replace(temp_path, token_path)
    finally:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass
    return token


class _DoorHTTPServer(OnePortMixin, ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], door: "AgentDoor") -> None:
        self.door = door
        super().__init__(server_address, _DoorRequestHandler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        import sys as _sys

        exc = _sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class AgentDoor:
    """Localhost-only HTTP bridge for local agents controlled by the paired Ohm1 phone."""

    def __init__(
        self,
        server: AlnoeServer,
        state_dir: Path,
        *,
        host: str = "127.0.0.1",
        port: int = DEFAULT_DOOR_PORT,
        policy: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> None:
        if host not in LOOPBACK_HOSTS:
            raise ValueError("AgentDoor must bind to a loopback host.")
        self.server = server
        self.state_dir = Path(state_dir)
        self.host = host
        self._requested_port = int(port)
        self.port = self._requested_port
        self._policy = policy
        self.token_path = self.state_dir / "agent_token"
        self.discovery_path = self.state_dir / "agent_door.json"
        self._token = _load_or_create_token(self.token_path)
        self._lock = threading.Lock()
        self._delivered_inbox: Dict[str, Set[str]] = {}
        self._initial_inbox_ids: Set[str] = {
            m["id"]
            for m in self.server.stream.list_messages()
            if m.get("kind") == "say" and m.get("target_agent") and isinstance(m.get("id"), str)
        }
        self._httpd: Optional[_DoorHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        with self._lock:
            if self._httpd is not None:
                return
            httpd = _DoorHTTPServer((self.host, self._requested_port), self)
            self._httpd = httpd
            self.port = int(httpd.server_port)
            thread = threading.Thread(target=httpd.serve_forever, name="ohm1-agent-door", daemon=True)
            self._thread = thread
            thread.start()
            _atomic_write_json(self.discovery_path, {"port": self.port}, restrict=False)

    def stop(self) -> None:
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None
            self.port = self._requested_port
        try:
            self.discovery_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
        if httpd is not None:
            if thread is not None and thread.is_alive():
                httpd.shutdown()
            httpd.server_close()
            if thread is not None:
                thread.join(timeout=5)

    def authorize(self, header_value: Optional[str]) -> bool:
        if not header_value or not isinstance(header_value, str):
            return False
        scheme, _, supplied = header_value.partition(" ")
        if scheme.lower() != "bearer" or not supplied:
            return False
        token = supplied.strip()
        if not token:
            return False
        return hmac.compare_digest(token.encode("utf-8"), self._token.encode("utf-8"))

    def _current_policy(self) -> Dict[str, Any]:
        if self._policy is None:
            return dict(DEFAULT_DOOR_POLICY)
        pol = self._policy()
        return dict(pol) if isinstance(pol, dict) else dict(DEFAULT_DOOR_POLICY)

    def get_policy(self, agent: str) -> Dict[str, Any]:
        clean_agent = (agent or "").strip().lower()
        pol = self._current_policy()
        agents_pol = pol.get("agents") if isinstance(pol.get("agents"), dict) else {}
        freedom = agents_pol.get(clean_agent, "everything")
        if freedom not in FREEDOM_VALUES:
            freedom = "everything"
        return {
            "ok": True,
            "agent": clean_agent,
            "freedom": freedom,
            "project_dir": self.server.project_dir,
            "agent_messages": bool(pol.get("agent_messages", False)),
        }

    def _agents(self) -> Dict[str, Dict[str, Any]]:
        return dict(getattr(self.server.stream, "_agents", {}) or {})

    def post_say(self, body: Dict[str, Any]) -> Dict[str, Any]:
        agent = str(body.get("agent") or "").strip().lower()
        agents = self._agents()
        if not agent or agent not in agents:
            raise ValueError(f"Unknown agent {agent!r}.")
        raw_to = body.get("to")
        target: Optional[str] = None
        if raw_to is not None:
            target = str(raw_to).strip().lower()
            if not target or target not in agents:
                raise ValueError(f"Unknown target agent {target!r}.")
            if target == agent:
                raise ValueError("Agent cannot address a message to itself.")
            if not bool(self._current_policy().get("agent_messages", False)):
                raise PermissionError("Agents talking to each other is off in Ohm1 Settings.")
        text = scrub_secrets(str(body.get("text") or "")).strip()
        if not text:
            raise ValueError("Message text cannot be empty.")
        include_diff = body.get("diff") is True
        msg = self.server.post_agent(
            agent,
            kind="say",
            text=text,
            sender=agent,
            target_agent=target,
            include_diff=include_diff,
        )
        if target is not None:
            with self.server.lock:
                bridge = self.server._bridges.get(target)
            if bridge is not None:
                self.server._send_bridge_async(target, bridge, f"[from {agent}] {text}")
        return {"ok": True, "id": msg["id"]}

    def post_card(self, body: Dict[str, Any]) -> Dict[str, Any]:
        agent = str(body.get("agent") or "").strip().lower()
        agents = self._agents()
        if not agent or agent not in agents:
            raise ValueError(f"Unknown agent {agent!r}.")
        tool = scrub_secrets(str(body.get("tool") or "")).strip()
        readable = scrub_secrets(str(body.get("readable_action") or "")).strip()
        exact = scrub_secrets(str(body.get("exact_action") or "")).strip()
        if not readable and not exact:
            raise ValueError("Approval card requires readable_action or exact_action.")
        if not readable:
            readable = exact
        if not exact:
            exact = readable
        label = str(agents[agent].get("label") or agent)
        why = scrub_secrets(str(body.get("why") or "")).strip()
        if not why:
            why = f"{label} wants to run {tool or readable}"
        target = scrub_secrets(str(body.get("target") or "this PC")).strip() or "this PC"
        card = build_card(
            cli=label,
            why_stopped=why,
            exact_action=exact,
            readable_action=readable,
            target=target,
            risk=infer_risk(readable),
        )
        msg = self.server.post_approval_card(agent, card, sender=agent, action_kind=claude_action_kind(tool))
        return {"ok": True, "card_id": msg["card_id"], "message_id": msg["id"]}

    def post_usage(self, body: Dict[str, Any]) -> Dict[str, Any]:
        agent = str(body.get("agent") or "").strip().lower()
        agents = self._agents()
        if not agent or agent not in agents:
            raise ValueError(f"Unknown agent {agent!r}.")
        model = body.get("model")
        context_tokens = body.get("context_tokens")
        context_window = body.get("context_window")
        turn_tokens = body.get("turn_tokens")
        usage = self.server.report_usage(
            agent,
            model=model,
            context_tokens=context_tokens,
            context_window=context_window,
            turn_tokens=turn_tokens,
        )
        return {"ok": True, "usage": usage}

    def poll_decision(self, card_id: str, wait: float) -> Dict[str, Any]:
        cid = (card_id or "").strip()
        if not cid:
            return {"ok": True, "status": "unknown"}
        clamped = min(max(float(wait), 0.0), 25.0)
        deadline = time.monotonic() + clamped
        while True:
            with self._lock:
                try:
                    snap = self.server.broker.status(cid)
                except ApprovalError:
                    return {"ok": True, "status": "unknown"}
                status = snap.get("status")
                if status == "consumed":
                    return {"ok": True, "status": "used"}
                if status == "approved":
                    try:
                        self.server.broker.consume(cid, snap["exact_action"])
                        return {"ok": True, "status": "approved"}
                    except ApprovalError:
                        return {"ok": True, "status": "used"}
                if status in ("declined", "expired"):
                    return {"ok": True, "status": status}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {"ok": True, "status": "pending"}
            with self.server.cond:
                self.server.cond.wait(timeout=min(remaining, 0.1))

    def _collect_inbox_locked(self, agent: str) -> List[Dict[str, Any]]:
        seen = self._delivered_inbox.setdefault(agent, set(self._initial_inbox_ids))
        agents = self._agents()
        allow_agent_messages = bool(self._current_policy().get("agent_messages", False))
        fresh: List[Dict[str, Any]] = []
        for msg in self.server.stream.list_messages():
            if msg.get("kind") != "say":
                continue
            if msg.get("target_agent") != agent:
                continue
            sender = msg.get("agent")
            if sender == agent or (sender != "person" and sender not in agents):
                continue
            if not allow_agent_messages and sender != "person":
                continue
            mid = msg.get("id")
            if not isinstance(mid, str) or mid in seen:
                continue
            seen.add(mid)
            fresh.append({"id": mid, "text": msg.get("text", ""), "ts": msg.get("ts"), "from": sender})
        return fresh

    def poll_inbox(self, agent: str, wait: float) -> Dict[str, Any]:
        target = (agent or "").strip().lower()
        agents = self._agents()
        if not target or target not in agents:
            raise ValueError(f"Unknown agent {target!r}.")
        clamped = min(max(float(wait), 0.0), 25.0)
        deadline = time.monotonic() + clamped
        while True:
            with self._lock:
                messages = self._collect_inbox_locked(target)
            if messages:
                return {"ok": True, "messages": messages}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {"ok": True, "messages": []}
            with self.server.cond:
                self.server.cond.wait(timeout=min(remaining, 0.1))


class _DoorRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _drain_body(self) -> Optional[bytes]:
        if hasattr(self, "_cached_body"):
            return self._cached_body
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            self._cached_body = None
            return None
        if length < 0 or length > 1024 * 1024:
            self._cached_body = None
            return None
        self._cached_body = self.rfile.read(length) if length else b""
        return self._cached_body

    def _read_json(self) -> Optional[Dict[str, Any]]:
        raw = self._drain_body()
        if raw is None:
            return None
        if not raw:
            return {}
        try:
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else None
        except (UnicodeDecodeError, ValueError):
            return None

    def _authorize(self) -> bool:
        # Drain any request body before closing on 401 so Windows sockets do not emit TCP RST.
        self._drain_body()
        srv: _DoorHTTPServer = self.server  # type: ignore[assignment]
        if not srv.door.authorize(self.headers.get("Authorization")):
            self._send_json(401, {"ok": False, "error": "unauthorized"})
            return False
        return True

    def do_GET(self) -> None:
        if not self._authorize():
            return
        srv: _DoorHTTPServer = self.server  # type: ignore[assignment]
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        try:
            wait = float(qs.get("wait", ["0"])[0])
        except ValueError:
            wait = 0.0

        if parsed.path == "/agent/decision":
            card_id = qs.get("card_id", [""])[0]
            self._send_json(200, srv.door.poll_decision(card_id, wait))
            return

        if parsed.path == "/agent/inbox":
            agent = qs.get("agent", [""])[0]
            try:
                result = srv.door.poll_inbox(agent, wait)
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            self._send_json(200, result)
            return

        if parsed.path == "/agent/policy":
            agent = qs.get("agent", [""])[0]
            self._send_json(200, srv.door.get_policy(agent))
            return

        self._send_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:
        if not self._authorize():
            return
        srv: _DoorHTTPServer = self.server  # type: ignore[assignment]
        parsed = urllib.parse.urlparse(self.path)
        body = self._read_json()
        if body is None:
            self._send_json(400, {"ok": False, "error": "invalid_json"})
            return

        if parsed.path == "/agent/say":
            try:
                self._send_json(200, srv.door.post_say(body))
            except PermissionError as exc:
                self._send_json(403, {"ok": False, "error": "agent_messages_off", "message": str(exc)})
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if parsed.path == "/agent/card":
            try:
                self._send_json(200, srv.door.post_card(body))
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if parsed.path == "/agent/usage":
            try:
                self._send_json(200, srv.door.post_usage(body))
            except (ValueError, KeyError) as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        self._send_json(404, {"ok": False, "error": "not_found"})
