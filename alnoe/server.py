"""Ohm1 PC-side workspace TLS server with QR pairing, signed requests, and long-poll stream."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from alnoe.one_port import OnePortMixin
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from alnoe.approve import ApprovalBroker
from alnoe.confirm import build_card
from alnoe.guard import regret_reasons
from alnoe.devices import atomic_write_devices, load_devices
from alnoe.pair.qr import QRPairStore
from alnoe.tls import ensure_cert, restrict_to_user
from alnoe.workspace.diff import snapshot as diff_snapshot, turn_diff
from alnoe.workspace.sessions import SessionStore
from alnoe.workspace import git_ops
from alnoe.workspace.stream import WorkspaceStream, load_agents


def _git_error_http_code(code: Optional[str]) -> int:
    if code == "changed":
        return 409
    if code == "empty_message":
        return 400
    if code == "git_failed":
        return 502
    return 422


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _sign_key(device_key: str) -> str:
    return hmac.new(device_key.encode("utf-8"), b"ohm1-sign-v1", hashlib.sha256).hexdigest()


TAILSCALE_ERROR = "Tailscale is not connected on this PC. Start Tailscale, or run without --tailscale."


def tailscale_ipv4() -> str:
    executable = shutil.which("tailscale")
    if executable is None and os.name == "nt":
        installed = Path(r"C:\Program Files\Tailscale\tailscale.exe")
        if installed.exists():
            executable = str(installed)
    try:
        result = subprocess.run(
            [executable or "tailscale", "ip", "-4"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError(TAILSCALE_ERROR) from None
    lines = (result.stdout or "").splitlines()
    address = lines[0].strip() if result.returncode == 0 and lines else ""
    if not address:
        raise RuntimeError(TAILSCALE_ERROR)
    return address


class AlnoeServer(OnePortMixin, ThreadingHTTPServer):
    def handle_error(self, request, client_address):  # noqa: D401
        """A phone dropping a long-poll (mobile networks do) is normal: log one line, not a traceback that buries real errors."""
        import sys as _sys
        exc = _sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)):
            print(f"[ohm1-server] phone connection dropped ({type(exc).__name__})")
            return
        super().handle_error(request, client_address)

    """Multi-threaded HTTP server exposing Ohm-Alnoe workspace to paired Ohm1 phones."""

    daemon_threads = True

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 8765,
        qr_store: Optional[QRPairStore] = None,
        broker: Optional[ApprovalBroker] = None,
        stream: Optional[WorkspaceStream] = None,
        devices_path: Optional[Path] = None,
        identity_path: Optional[Path] = None,
        thread_path: Optional[Path] = None,
        sessions_path: Optional[Path] = None,
        tls: Optional[dict] = None,
        project_dir: Optional[str] = None,
    ) -> None:
        if tls is None and host not in {"127.0.0.1", "::1", "localhost"}:
            raise ValueError("Plain HTTP is only allowed on a loopback host.")
        self.qr_store = qr_store or QRPairStore(ttl_seconds=60.0)
        self.broker = broker or ApprovalBroker()
        self.stream = stream or WorkspaceStream(thread_path=thread_path)
        self._sessions = SessionStore(self.stream._agents, path=sessions_path)
        self.project_dir: Optional[str] = str(project_dir) if project_dir else None
        # Sprint 32: agent -> freedom tier, set by the app. None = no agent is guarded.
        self.freedom_for: Optional[Callable[[str], Optional[str]]] = None
        self._turn_bases: Dict[str, Optional[Dict[str, Any]]] = {}
        self._bridges: Dict[str, Any] = {}
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.seq = self.stream.seq
        self._request_nonces: Dict[str, Dict[str, float]] = {}
        # Used nonces are saved beside devices.json so a restart does not forget them: otherwise a request captured
        # just before a restart could be replayed inside its 60 s window (found by Claude's probe, 2026-11-26).
        self._nonces_path = Path(devices_path).parent / "nonces.json" if devices_path else None
        self._load_nonces()
        self._devices_path = Path(devices_path) if devices_path else None
        self._devices: Dict[str, Dict[str, Any]] = self._load_devices()
        # This PC's public identity. A paired phone pins it, so it can tell "this PC forgot me" from "this is not my
        # PC" and never sends its key to the wrong server. Not a secret. Persisted beside devices.json.
        self.server_id = self._load_or_create_server_id(Path(identity_path) if identity_path else None)
        self.tls_pin = tls.get("pin") if tls is not None else None
        super().__init__((host, port), _AlnoeRequestHandler)
        if tls is not None:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(str(tls["cert"]), str(tls["key"]))
            self.socket = context.wrap_socket(self.socket, server_side=True)

    def _load_devices(self) -> Dict[str, Dict[str, Any]]:
        signature = self._devices_file_signature()
        devices = load_devices(self._devices_path) if self._devices_path else {}
        self._devices_signature = signature
        return devices

    def _devices_file_signature(self) -> Optional[tuple[int, int]]:
        if not self._devices_path:
            return None
        try:
            stat = self._devices_path.stat()
        except OSError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def _reload_devices_if_changed_locked(self) -> None:
        if self._devices_file_signature() != self._devices_signature:
            self._devices = self._load_devices()

    @staticmethod
    def _load_or_create_server_id(path: Optional[Path]) -> str:
        if path is not None and path.exists():
            existing = path.read_text(encoding="utf-8").strip()
            if existing.startswith("pc_") and len(existing) >= 20:
                return existing
        new_id = "pc_" + secrets.token_hex(16)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(new_id, encoding="utf-8")
        return new_id

    def _save_devices_locked(self) -> None:
        if not self._devices_path:
            return
        atomic_write_devices(self._devices_path, self._devices)
        self._devices_signature = self._devices_file_signature()

    def _bump_seq_locked(self) -> int:
        self.seq += 1
        if self.seq > self.stream.seq:
            self.stream.sync_seq(self.seq)
        self.cond.notify_all()
        return self.seq

    def notify_stream_updated(self) -> int:
        with self.lock:
            return self._bump_seq_locked()

    def mark_turn_start(self, agent: str) -> None:
        """Record a read-only git snapshot for `agent` when `project_dir` is set."""
        pdir = self.project_dir
        if not pdir:
            return
        snap = diff_snapshot(pdir)
        with self.lock:
            self._turn_bases[agent] = snap

    def post_agent(
        self,
        agent: str,
        kind: str,
        text: str,
        sender: Optional[str] = None,
        reply_to: Optional[str] = None,
        target_agent: Optional[str] = None,
        result: Optional[Dict[str, Any]] = None,
        include_diff: bool = False,
    ) -> Dict[str, Any]:
        diff_data: Optional[Dict[str, Any]] = None
        pdir = self.project_dir
        if pdir and (kind == "result" or include_diff):
            with self.lock:
                base = self._turn_bases.get(agent)
            if base is not None:
                diff_data = turn_diff(pdir, base)
                new_base = diff_snapshot(pdir)
                with self.lock:
                    self._turn_bases[agent] = new_base
        with self.lock:
            msg = self.stream.post_agent(
                agent,
                kind=kind,
                text=text,
                sender=sender or agent,
                reply_to=reply_to,
                target_agent=target_agent,
                result=result,
                diff=diff_data,
            )
            self._bump_seq_locked()
            return msg

    def upsert_plan(
        self,
        agent: str,
        turn_id: str,
        steps: list[dict[str, str]],
        *,
        sender: Optional[str] = None,
        explanation: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.lock:
            msg = self.stream.upsert_plan(
                agent, turn_id, steps, sender=sender or agent, explanation=explanation
            )
            self._bump_seq_locked()
            return msg

    def post_approval_card(
        self,
        agent: str,
        card: Dict[str, Any],
        sender: Optional[str] = None,
        action_kind: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Post an approval card. For an agent on the `guarded` freedom (Sprint 32), Ohm1's rule answers routine
        stops itself (`via="rule"`, marked `auto` for the phone) and only the ones you'd regret wait for a person,
        carrying the plain-English `asks_because` reasons."""
        reasons: Optional[List[str]] = None
        if self._freedom_of(agent) == "guarded":
            action = str(card.get("readable_action") or card.get("exact_action") or "")
            reasons = regret_reasons(action, kind=action_kind, project_dir=self.project_dir)
            if reasons:
                card = dict(card, asks_because=list(reasons))
        with self.lock:
            msg = self.stream.post_approval_card(agent, card, broker=self.broker, sender=sender or agent)
            if reasons == []:
                self.broker.decide(msg["card_id"], approved=True, via="rule")
                msg = self.stream.mark_auto(msg["id"])
            self._bump_seq_locked()
            return msg

    def _freedom_of(self, agent: str) -> Optional[str]:
        lookup = getattr(self, "freedom_for", None)
        if lookup is None:
            return None
        try:
            return lookup(agent)
        except Exception:
            return None   # an unreadable setting never turns the rule ON

    def register_bridge(self, agent: str, bridge: Any) -> None:
        with self.lock:
            self._bridges[agent] = bridge

    def busy_agents(self) -> List[str]:
        with self.lock:
            return sorted(name for name, b in self._bridges.items() if getattr(b, "busy", False))

    def post_person_status(self, text: str) -> Dict[str, Any]:
        with self.lock:
            msg = self.stream.post_person_status(text)
            self._bump_seq_locked()
            return msg

    def absent_agent_line(self, agent: str) -> str:
        """What the phone is told when it messages an agent that has no running bridge on this PC."""
        info = (getattr(self.stream, "_agents", {}) or {}).get(agent) or {}
        label = str(info.get("label") or agent)
        if agent == "codex" and not self.project_dir:
            return f"{label} isn't running: no project folder is set. In Ohm1, choose a project folder, then Stop and Start."
        return f"{label} isn't running on this PC, so this message wasn't delivered."

    def sessions(self) -> List[Dict[str, Any]]:
        with self.lock:
            bridges = dict(self._bridges)
            messages = self.stream.list_messages()
        return self._sessions.list_sessions(messages=messages, bridges=bridges)

    def rename_session(self, agent: str, name: str) -> Dict[str, Any]:
        self._sessions.rename(agent, name)
        with self.lock:
            self._bump_seq_locked()
            bridges = dict(self._bridges)
            messages = self.stream.list_messages()
        return self._sessions.entry_for(agent, messages=messages, bridges=bridges)

    def report_usage(
        self,
        agent: str,
        *,
        model: str,
        context_tokens: int,
        context_window: Optional[int] = None,
        turn_tokens: Optional[int] = None,
    ) -> Dict[str, Any]:
        usage = self._sessions.report_usage(
            agent,
            model=model,
            context_tokens=context_tokens,
            context_window=context_window,
            turn_tokens=turn_tokens,
        )
        with self.lock:
            self._bump_seq_locked()
        return usage

    def _send_bridge_async(self, agent: str, bridge: Any, text: str) -> None:
        def deliver() -> None:
            try:
                bridge.send(text)
            except Exception as exc:
                try:
                    self.post_agent(agent, kind="status", text=f"Bridge send failed: {exc}", sender=agent)
                except Exception:
                    pass

        threading.Thread(target=deliver, daemon=True).start()

    def authenticate_request(self, method: str, path: str, headers: Any, body: bytes) -> Optional[Dict[str, Any]]:
        device_id = headers.get("X-Ohm-Device")
        ts_text = headers.get("X-Ohm-Ts")
        nonce = headers.get("X-Ohm-Nonce")
        supplied_sig = headers.get("X-Ohm-Sig")
        if not device_id or ts_text is None or nonce is None or supplied_sig is None:
            return None
        if not re.fullmatch(r"[0-9]{1,20}", ts_text):
            return None
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", nonce):
            return None
        if not re.fullmatch(r"[0-9a-f]{64}", supplied_sig):
            return None
        ts = int(ts_text)
        now = time.time()
        if abs(now - ts) > 60:
            return None

        with self.lock:
            self._reload_devices_if_changed_locked()
            device = next(
                (meta for meta in self._devices.values() if meta.get("device_id") == device_id),
                None,
            )
        if device is None or not re.fullmatch(r"[0-9a-f]{64}", str(device.get("sign_key") or "")):
            return None
        sign_key_hex = device["sign_key"]
        sign_key = bytes.fromhex(device["sign_key"])
        body_hash = hashlib.sha256(body).hexdigest()
        message = f"{method}\n{path}\n{ts_text}\n{nonce}\n{body_hash}".encode("utf-8")
        expected_sig = hmac.new(sign_key, message, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_sig, supplied_sig):
            return None

        with self.lock:
            device = next(
                (meta for meta in self._devices.values() if meta.get("device_id") == device_id),
                None,
            )
            if device is None or not hmac.compare_digest(str(device.get("sign_key") or ""), sign_key_hex):
                return None
            history = self._request_nonces.setdefault(device_id, {})
            for old_nonce, used_at in list(history.items()):
                if now - used_at > 120:
                    del history[old_nonce]
            if nonce in history:
                return None
            history[nonce] = now
            self._save_nonces_locked(now)
            try:
                last_seen = float(device.get("last_seen") or 0)
            except (TypeError, ValueError):
                last_seen = 0
            if now - last_seen >= 60:
                device["last_seen"] = int(now)
                self._save_devices_locked()
        return dict(device)

    def _load_nonces(self) -> None:
        if not self._nonces_path or not self._nonces_path.exists():
            return
        try:
            data = json.loads(self._nonces_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        now = time.time()
        for device_id, used in (data.items() if isinstance(data, dict) else []):
            if isinstance(used, dict):
                kept = {n: float(t) for n, t in used.items() if isinstance(t, (int, float)) and now - float(t) <= 120}
                if kept:
                    self._request_nonces[str(device_id)] = kept

    def _save_nonces_locked(self, now: float) -> None:
        if not self._nonces_path:
            return
        fresh = {d: {n: t for n, t in used.items() if now - t <= 120} for d, used in self._request_nonces.items()}
        fresh = {d: used for d, used in fresh.items() if used}
        tmp = self._nonces_path.with_name(self._nonces_path.name + ".tmp")
        new_file = not self._nonces_path.exists()
        tmp.write_text(json.dumps(fresh), encoding="utf-8")
        os.replace(tmp, self._nonces_path)
        if new_file:
            restrict_to_user(self._nonces_path)

    def register_device(self, device_name: str) -> tuple[str, str]:
        device_id = f"dev_{secrets.token_hex(6)}"
        device_key = secrets.token_urlsafe(32)
        digest = _hash_key(device_key)
        with self.lock:
            self._reload_devices_if_changed_locked()
            self._devices[digest] = {
                "device_id": device_id,
                "device_name": (device_name or "Ohm1").strip()[:64],
                "paired_at": time.time(),
                "sign_key": _sign_key(device_key),
            }
            self._save_devices_locked()
        return device_id, device_key

    def forget_device(self, device_id: str) -> None:
        with self.lock:
            self._reload_devices_if_changed_locked()
            matches = [digest for digest, meta in self._devices.items() if meta.get("device_id") == device_id]
            if matches:
                for digest in matches:
                    del self._devices[digest]
                self._save_devices_locked()

    def _with_card_status(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Label every approval card with its real status, so a phone that restarted never shows Approve/Decline on
        a card that was already decided (found on the Fold, 2026-11-26). A used approval reads as approved."""
        for msg in messages:
            if msg.get("kind") == "approval_card" and msg.get("card_id"):
                try:
                    status = self.broker.status(msg["card_id"]).get("status")
                except Exception:
                    existing = msg.get("card_status")
                    status = existing if existing in ("approved", "declined") else "expired"
                msg["card_status"] = "approved" if status == "consumed" else status
        return messages

    def snapshot_locked(self) -> Dict[str, Any]:
        agents_map = getattr(self.stream, "_agents", None) or load_agents()
        return {
            "ok": True,
            "seq": self.seq,
            "messages": self._with_card_status(self.stream.list_messages()),
            "agents": dict(agents_map),
            "waiting_queue": self.stream.waiting_queue(),
            "suggested": self.stream.suggest_route(),
        }


class _AlnoeRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress default stderr logging; structured server logs are printed explicitly without secrets.
        return

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        sign_key = getattr(self, "_response_sign_key", None)
        nonce = getattr(self, "_response_nonce", None)
        if status != 401 and sign_key is not None and nonce is not None:
            body_hash = hashlib.sha256(body).hexdigest()
            message = f"{nonce}\n{status}\n{body_hash}".encode("utf-8")
            signature = hmac.new(sign_key, message, hashlib.sha256).hexdigest()
            self.send_header("X-Ohm-Resp-Sig", signature)
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> Optional[bytes]:
        if hasattr(self, "_request_body"):
            return self._request_body
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            self._request_body = None
            return None
        if length < 0 or length > 1024 * 1024:
            self._request_body = None
            return None
        self._request_body = self.rfile.read(length) if length else b""
        return self._request_body

    def _read_json(self) -> Optional[Dict[str, Any]]:
        raw = self._read_body()
        if raw is None:
            return None
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _require_auth(self) -> Optional[Dict[str, Any]]:
        srv: AlnoeServer = self.server  # type: ignore[assignment]
        body = self._read_body()
        device = srv.authenticate_request(self.command, self.path, self.headers, body) if body is not None else None
        if device is None:
            self._response_sign_key = None
            self._response_nonce = None
            self._send_json(401, {"ok": False, "error": "unauthorized"})
            return None
        self._response_sign_key = bytes.fromhex(device["sign_key"])
        self._response_nonce = self.headers.get("X-Ohm-Nonce")
        print(f"[ohm1-server] signed device_id={device['device_id']} method={self.command} path={self.path}")
        return device

    def do_GET(self) -> None:
        srv: AlnoeServer = self.server  # type: ignore[assignment]
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/health":
            health = {"ok": True, "app": "Ohm1", "server_id": srv.server_id}
            if srv.tls_pin is not None:
                health["tls_pin"] = srv.tls_pin
            self._send_json(200, health)
            return

        if self._require_auth() is None:
            return

        if parsed.path == "/stream":
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                since_seq = int(qs.get("since_seq", ["-1"])[0])
            except ValueError:
                since_seq = -1
            try:
                wait = min(max(float(qs.get("wait", ["0"])[0]), 0.0), 25.0)
            except ValueError:
                wait = 0.0

            with srv.lock:
                if since_seq >= 0 and wait > 0 and srv.seq <= since_seq:
                    srv.cond.wait(timeout=wait)
                snap = srv.snapshot_locked()
            self._send_json(200, snap)
            return

        if parsed.path == "/sessions":
            self._send_json(200, {"ok": True, "sessions": srv.sessions()})
            return

        if parsed.path == "/git/status":
            res = git_ops.status(srv.project_dir)
            if res.get("ok"):
                res["busy_agents"] = srv.busy_agents()
                self._send_json(200, res)
            else:
                self._send_json(_git_error_http_code(res.get("error")), res)
            return

        if parsed.path == "/git/push_preview":
            res = git_ops.push_preview(srv.project_dir)
            self._send_json(200 if res.get("ok") else _git_error_http_code(res.get("error")), res)
            return

        self._send_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:
        srv: AlnoeServer = self.server  # type: ignore[assignment]
        parsed = urllib.parse.urlparse(self.path)

        if parsed.path == "/pair/claim":
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return
            nonce = str(body.get("bootstrap_nonce") or "")
            device_name = str(body.get("device_name") or "Ohm1")
            ok, reason = srv.qr_store.redeem(nonce)
            if not ok:
                self._send_json(401, {"ok": False, "error": reason})
                return
            device_id, device_key = srv.register_device(device_name)
            print(f"[ohm1-server] paired device_id={device_id} name={device_name}")
            self._send_json(200, {"ok": True, "device_id": device_id, "device_key": device_key,
                                  "server_id": srv.server_id})
            return

        device = self._require_auth()
        if device is None:
            return

        body = self._read_json()
        if body is None:
            self._send_json(400, {"ok": False, "error": "invalid_json"})
            return

        if parsed.path == "/devices/forget":
            forgotten = str(device["device_id"])
            srv.forget_device(forgotten)
            print(f"[ohm1-server] forgot device_id={forgotten}")
            self._send_json(200, {"ok": True, "forgotten": forgotten})
            return

        if parsed.path == "/reply":
            text = str(body.get("text") or "")
            target_agent = body.get("target_agent")
            shown_target = body.get("shown_target")
            reply_to = body.get("reply_to")
            try:
                with srv.lock:
                    msg = srv.stream.reply(
                        text,
                        target_agent=target_agent,
                        reply_to=reply_to,
                        shown_target=shown_target,
                    )
                    srv._bump_seq_locked()
                    suggested = srv.stream.suggest_route()
                    bridge = srv._bridges.get(msg["target_agent"])
                srv.mark_turn_start(msg["target_agent"])
                if bridge is not None:
                    srv._send_bridge_async(msg["target_agent"], bridge, msg["text"])
                else:
                    # Nothing would ever answer: say so now instead of leaving the phone waiting (2026-11-28,
                    # fresh Linux install: no project folder -> codex never started -> the message vanished).
                    srv.post_agent(msg["target_agent"], kind="status",
                                   text=srv.absent_agent_line(msg["target_agent"]), sender=msg["target_agent"])
                print(
                    f"[ohm1-server] reply id={msg['id']} target={msg['target_agent']} "
                    f"reply_to={msg.get('reply_to')} via=phone"
                )
                self._send_json(200, {"ok": True, "reply": msg, "suggested": suggested})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if parsed.path == "/clear":
            try:
                with srv.lock:
                    result = srv.stream.clear(broker=srv.broker)
                    srv._bump_seq_locked()
                print(f"[ohm1-server] clear cleared={result['cleared']} kept={result['kept']}")
                self._send_json(200, {"ok": True, **result})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if parsed.path == "/decide":
            message_id = str(body.get("message_id") or "")
            approved = bool(body.get("approved"))
            try:
                with srv.lock:
                    dec_msg = srv.stream.decide_card(message_id, approved=approved, broker=srv.broker, via="phone")
                    card_id = dec_msg.get("card_id", "")
                    broker_state = srv.broker.status(card_id) if card_id else {}
                    srv._bump_seq_locked()
                    suggested = srv.stream.suggest_route()
                print(
                    f"[ohm1-server] decide message_id={message_id} card_id={card_id} approved_sent={approved} "
                    f"status={broker_state.get('status')} via={broker_state.get('via')}"
                )
                self._send_json(200, {"ok": True, "decision": broker_state, "message": dec_msg, "suggested": suggested})
            except Exception as exc:
                print(f"[ohm1-server] decide REFUSED message_id={message_id} approved_sent={approved} reason={exc}")
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if parsed.path == "/tap":
            agent = str(body.get("agent") or "")
            draft_text = str(body.get("draft_text") or "")
            try:
                with srv.lock:
                    suggested = srv.stream.tap_agent(chosen_agent=agent, draft_text=draft_text)
                    srv._bump_seq_locked()
                print(f"[ohm1-server] tap agent={agent}")
                self._send_json(200, {"ok": True, "suggested": suggested})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if parsed.path == "/sessions/rename":
            agent = body.get("agent")
            name = body.get("name")
            try:
                entry = srv.rename_session(agent, name)
                self._send_json(200, {"ok": True, **entry, "session": entry})
            except KeyError:
                self._send_json(400, {"ok": False, "error": f"Unknown agent {agent!r}."})
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if parsed.path == "/git/commit":
            message = str(body.get("message") or "")
            expect = str(body.get("expect") or "")
            res = git_ops.commit(srv.project_dir, message, expect)
            if res.get("ok"):
                n = int(res.get("files") or 0)
                unit = "file" if n == 1 else "files"
                srv.post_person_status(f"Committed {res['short']} (phone): {res['subject']} \u00b7 {n} {unit}")
                self._send_json(200, res)
            else:
                self._send_json(_git_error_http_code(res.get("error")), res)
            return

        if parsed.path == "/git/push":
            expect = str(body.get("expect") or "")
            res = git_ops.push(srv.project_dir, expect)
            if res.get("ok"):
                n = int(res.get("pushed") or 0)
                unit = "commit" if n == 1 else "commits"
                srv.post_person_status(f"Pushed {n} {unit} (phone): {res['command_text']}")
                self._send_json(200, res)
            else:
                self._send_json(_git_error_http_code(res.get("error")), res)
            return

        self._send_json(404, {"ok": False, "error": "not_found"})


def main() -> None:
    parser = argparse.ArgumentParser(description="Ohm1 PC-side workspace server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default 8765)")
    parser.add_argument("--tailscale", action="store_true", help="Bind to this PC's Tailscale IPv4 address")
    parser.add_argument("--insecure-http", action="store_true", help="Disable TLS (loopback host only)")
    parser.add_argument("--demo-pair", action="store_true", help="Seed an ask + approval_card for live verification")
    parser.add_argument("--codex-cwd", help="Start a Codex app-server bridge for this workspace")
    args = parser.parse_args()

    if args.tailscale and args.insecure_http:
        parser.error("--tailscale cannot be used with --insecure-http")
    if args.tailscale:
        try:
            args.host = tailscale_ipv4()
        except RuntimeError as exc:
            parser.exit(1, f"{exc}\n")

    state_dir = Path.home() / ".ohm-alnoe"
    tls = None if args.insecure_http else ensure_cert(state_dir)
    srv = AlnoeServer(host=args.host, port=args.port, devices_path=state_dir / "devices.json",
                      identity_path=state_dir / "server_id", thread_path=state_dir / "thread.json", tls=tls)
    scheme = "https" if tls is not None else "http"
    base_url = f"{scheme}://{args.host}:{srv.server_port}"
    qr_json = srv.qr_store.issue_qr_payload(base_url, server_id=srv.server_id,
                                            tls_pin=srv.tls_pin)
    bridge = None
    if args.codex_cwd:
        from alnoe.bridge.codex_appserver import CodexBridge

        bridge = CodexBridge(srv, cwd=args.codex_cwd)
        srv.register_bridge("codex", bridge)
        bridge.start()
    print(f"[ohm1-server] listening on {base_url}")
    print(f"[ohm1-server] qr_payload={qr_json}")

    if args.demo_pair:
        srv.post_agent("agy", kind="ask", text="Ready for sprint-13 live check on Fold?", sender="agy")
        card = build_card(
            cli="codex",
            why_stopped="Codex wants to finalize sprint-13.",
            exact_action="git commit -m 'sprint-13 verified'",
            target="sprint-13",
        )
        srv.post_approval_card("codex", card, sender="codex")
        print("[ohm1-server] seeded 1 ask (agy) + 1 approval_card (codex)")

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if bridge is not None:
            bridge.stop()
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()
