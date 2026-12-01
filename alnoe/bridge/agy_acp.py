"""Fail-closed bridge between an Alnoe workspace and ``agy acp`` (standard library only)."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

from alnoe.cli.session import scrub_secrets
from alnoe.confirm import build_card
from alnoe.permissions import agy_mode
from alnoe.tls import restrict_to_user

SIGN_IN_LINE = "agy isn't signed in on this PC. Run agy once in a terminal to sign in, then Start again."
ALWAYS_PROCEED_LINE = (
    "agy is set to run commands without asking (in agy's own settings), "
    "so its commands won't come to you first."
)
_AUTH_ERROR_RE = re.compile(r"auth|unauthori[sz]ed|not logged in|sign in", re.IGNORECASE)
_SLASH_DRIVE_RE = re.compile(r"^/([A-Za-z]:[\\/].*)$")


def find_agy() -> Optional[str]:
    """Locate the agy executable: PATH, then platform default install location."""
    found = shutil.which("agy")
    if found:
        return found
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        candidate = base / "agy" / "bin" / "agy.exe"
    else:
        home_env = os.environ.get("HOME")
        base = Path(home_env) if home_env else Path.home()
        candidate = base / ".local" / "bin" / "agy"
    if candidate.is_file():
        return str(candidate)
    return None


@dataclass
class _PendingApproval:
    request_id: Any
    card_id: str
    exact_action: str
    allow_option_id: str
    reject_outcome: Dict[str, Any]
    created_at: float


class AgyAcpBridge:
    def __init__(
        self,
        server: Any,
        *,
        cwd: str,
        freedom: str = "changes",
        agent: str = "agy",
        command: Optional[List[str]] = None,
        session_path: Optional[Path] = None,
        agy_settings_path: Optional[Path] = None,
        decision_timeout_s: float = 900.0,
        env: Optional[Dict[str, str]] = None,
    ) -> None:
        self.server = server
        self.cwd = str(cwd)
        self._freedom = str(freedom or "changes")
        self.agent = agent
        self._command = list(command) if command is not None else None
        self._session_path = Path(session_path) if session_path is not None else None
        self._agy_settings_path = (
            Path(agy_settings_path)
            if agy_settings_path is not None
            else (Path.home() / ".gemini" / "antigravity-cli" / "settings.json")
        )
        self._decision_timeout_s = float(decision_timeout_s)
        self._child_env = dict(os.environ if env is None else env)
        self._secrets = [
            value
            for name, value in self._child_env.items()
            if name.upper().endswith(("_TOKEN", "_KEY", "_SECRET")) and len(value) >= 8
        ]

        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._state = "idle"
        self._proc: Optional[subprocess.Popen[str]] = None
        self._session_id: Optional[str] = None
        self._next_request_id = 0
        self._rpc_events: Dict[Any, threading.Event] = {}
        self._rpc_responses: Dict[Any, Dict[str, Any]] = {}
        self._active_prompt_id: Optional[Any] = None
        self._pending: Dict[Any, _PendingApproval] = {}
        self._queued: Deque[str] = deque()
        self._say_chunks: List[str] = []
        self._tool_meta: Dict[str, Dict[str, Any]] = {}
        self._reported_tools: Set[str] = set()
        self._recent_commands: Deque[str] = deque(maxlen=5)
        self._stderr_tail: Deque[str] = deque(maxlen=50)

    def _clean(self, value: Any) -> str:
        text = scrub_secrets(str(value or ""))
        for secret in self._secrets:
            text = text.replace(secret, "[REDACTED]")
        return text

    @staticmethod
    def _optional_int(value: Any) -> Optional[int]:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _shorten(value: str, limit: int) -> str:
        return value if len(value) <= limit else value[:limit - 3] + "..."

    def _normalize_path(self, value: Any) -> str:
        raw = str(value or "").strip()
        match = _SLASH_DRIVE_RE.match(raw)
        if match:
            raw = match.group(1)
        return raw

    def _display_path(self, value: Any) -> str:
        raw_path = self._normalize_path(value)
        if not raw_path:
            return ""
        path = raw_path if os.path.isabs(raw_path) else os.path.join(self.cwd, raw_path)
        absolute = os.path.abspath(path)
        cwd = os.path.abspath(self.cwd)
        try:
            inside = os.path.commonpath([os.path.normcase(cwd), os.path.normcase(absolute)]) == os.path.normcase(cwd)
        except ValueError:
            inside = False
        rel = os.path.relpath(absolute, cwd) if inside else absolute
        return self._clean(rel.replace("\\", "/") if inside else rel)

    def _post_status(self, text: str) -> None:
        clean = self._clean(text)
        if not clean.strip():
            return
        try:
            self.server.post_agent(self.agent, kind="status", text=clean, sender=self.agent)
        except Exception:
            pass

    def _flush_say_buffer(self) -> None:
        with self._lock:
            if not self._say_chunks:
                return
            joined = "".join(self._say_chunks)
            self._say_chunks.clear()
        clean = self._clean(joined).strip()
        if clean:
            self.server.post_agent(self.agent, kind="say", text=clean, sender=self.agent)

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._state == "working"

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "state": self._state,
                "session_id": self._session_id,
                "pending_cards": [pending.card_id for pending in self._pending.values()],
                "queued": len(self._queued),
            }

    def _write_json(self, message: Dict[str, Any]) -> bool:
        with self._lock:
            proc = self._proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            return False
        payload = json.dumps(message, ensure_ascii=True, separators=(",", ":")) + "\n"
        try:
            with self._write_lock:
                proc.stdin.write(payload)
                proc.stdin.flush()
            return True
        except (BrokenPipeError, OSError, ValueError):
            return False

    def _new_request(self, method: str, params: Dict[str, Any], *, async_prompt: bool = False) -> Tuple[Any, threading.Event]:
        with self._lock:
            self._next_request_id += 1
            request_id = self._next_request_id
            event = threading.Event()
            if async_prompt:
                self._active_prompt_id = request_id
            else:
                self._rpc_events[request_id] = event
        message = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        if not self._write_json(message):
            with self._lock:
                if async_prompt and self._active_prompt_id == request_id:
                    self._active_prompt_id = None
                self._rpc_events.pop(request_id, None)
            raise RuntimeError("agy ACP server is not accepting messages")
        return request_id, event

    def _request(self, method: str, params: Dict[str, Any], timeout_s: float = 30.0) -> Dict[str, Any]:
        request_id, event = self._new_request(method, params)
        if not event.wait(timeout_s):
            with self._lock:
                self._rpc_events.pop(request_id, None)
                self._rpc_responses.pop(request_id, None)
            raise TimeoutError(f"agy did not answer {method}")
        with self._lock:
            response = self._rpc_responses.pop(request_id, {})
        if "error" in response:
            error = response.get("error") or {}
            raise RuntimeError(str(error.get("message") or f"agy rejected {method}"))
        result = response.get("result")
        if not isinstance(result, dict):
            raise RuntimeError(f"agy returned an invalid response to {method}")
        return result

    def _load_saved_session_id(self) -> Optional[str]:
        if self._session_path is None:
            return None
        try:
            data = json.loads(self._session_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        sid = data.get("sessionId") if isinstance(data, dict) else None
        return sid if isinstance(sid, str) and sid else None

    def _save_session_id(self, session_id: str) -> None:
        if self._session_path is None:
            return
        self._session_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".agy_session.", suffix=".tmp", dir=str(self._session_path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"sessionId": session_id}, handle)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, 0o600)
            restrict_to_user(tmp_path)
            os.replace(tmp_path, self._session_path)
        finally:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass

    def _warn_if_always_proceed(self) -> None:
        try:
            data = json.loads(self._agy_settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return
        if isinstance(data, dict) and data.get("toolPermission") == "always-proceed":
            self._post_status(ALWAYS_PROCEED_LINE)

    def start(self) -> Dict[str, Any]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self.status()
            self._state = "starting"

        if self._command is not None:
            command = list(self._command)
        else:
            exe = find_agy()
            if not exe:
                raise FileNotFoundError("agy CLI was not found on PATH")
            command = [exe, "acp"]

        proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            cwd=self.cwd,
            env=self._child_env,
        )
        with self._lock:
            self._proc = proc
        threading.Thread(target=self._read_loop, args=(proc,), daemon=True).start()
        threading.Thread(target=self._drain_stderr, args=(proc,), daemon=True).start()

        try:
            self._request(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False},
                        "terminal": False,
                    },
                },
            )
            session_id: Optional[str] = None
            saved_id = self._load_saved_session_id()
            if saved_id:
                try:
                    resumed = self._request(
                        "session/resume",
                        {"sessionId": saved_id, "cwd": self.cwd, "mcpServers": []},
                    )
                    session_id = resumed.get("sessionId") or saved_id
                except RuntimeError:
                    session_id = None

            if not session_id:
                try:
                    created = self._request(
                        "session/new",
                        {"cwd": self.cwd, "mcpServers": []},
                    )
                except RuntimeError as exc:
                    if _AUTH_ERROR_RE.search(str(exc)):
                        with self._lock:
                            self._state = "needs_login"
                        self._post_status(SIGN_IN_LINE)
                        self._terminate_proc_quietly()
                        return self.status()
                    raise
                session_id = created.get("sessionId")
                if not isinstance(session_id, str) or not session_id:
                    raise RuntimeError("agy did not return a sessionId")

            self._save_session_id(session_id)
            self._request(
                "session/set_mode",
                {"sessionId": session_id, "modeId": agy_mode(self._freedom)},
            )
            with self._lock:
                self._session_id = session_id
                self._state = "ready"
            self._post_status("agy is ready")
            self._warn_if_always_proceed()
            return self.status()
        except Exception:
            self.stop()
            raise

    def _terminate_proc_quietly(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is None:
            return
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except Exception:
                pass
        if proc.poll() is None:
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.5)
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except Exception:
                    pass

    def _start_prompt(self, text: str) -> Dict[str, Any]:
        with self._lock:
            session_id = self._session_id
            if self._state not in ("ready", "working") or not session_id:
                raise RuntimeError("agy bridge is not ready")
            self._state = "working"
            self._say_chunks.clear()
        self._new_request(
            "session/prompt",
            {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
            async_prompt=True,
        )
        return self.status()

    def send(self, text: str) -> Dict[str, Any]:
        clean_text = str(text or "").strip()
        if not clean_text:
            raise ValueError("Message text cannot be empty")
        with self._lock:
            if self._state == "needs_login":
                needs_login = True
                queued = False
            elif self._state == "working":
                self._queued.append(clean_text)
                needs_login = False
                queued = True
            elif self._state == "ready":
                self._state = "working"
                needs_login = False
                queued = False
            else:
                raise RuntimeError(f"agy bridge is {self._state}")
        if needs_login:
            self._post_status(SIGN_IN_LINE)
            return self.status()
        if queued:
            self._post_status("agy is busy - your message is queued")
            return self.status()
        return self._start_prompt(clean_text)

    def _on_prompt_response(self, message: Dict[str, Any]) -> None:
        self._flush_say_buffer()
        if "error" in message:
            err = message.get("error") or {}
            err_msg = str(err.get("message") or "agy reported an error")
            self._post_status(err_msg)
        with self._lock:
            self._active_prompt_id = None
            next_text = self._queued.popleft() if self._queued else None
            if next_text is None and self._state == "working":
                self._state = "ready"
        self._post_status("agy finished")
        if next_text is not None:
            threading.Thread(target=self._run_queued_prompt, args=(next_text,), daemon=True).start()

    def _run_queued_prompt(self, text: str) -> None:
        try:
            self._start_prompt(text)
        except Exception as exc:
            with self._lock:
                if self._state == "working":
                    self._state = "ready"
            self._post_status(str(exc))

    def _post_command_result(self, tool_id: str, meta: Dict[str, Any], status: str) -> None:
        raw_input = meta.get("rawInput") if isinstance(meta.get("rawInput"), dict) else {}
        raw_output = meta.get("rawOutput") if isinstance(meta.get("rawOutput"), dict) else {}
        cmd_raw = raw_input.get("CommandLine") or meta.get("title") or meta.get("name") or "command"
        command = self._shorten(" ".join(self._clean(cmd_raw).split()), 80)
        exit_code = self._optional_int(raw_output.get("exit_code"))
        if command:
            with self._lock:
                self._recent_commands.append(command)

        output_text = self._clean(raw_output.get("output") or "")
        all_lines = output_text.splitlines()
        marker_idx = next((idx for idx, line in enumerate(all_lines) if line.strip() == "Command output:"), None)
        body_lines = all_lines[marker_idx + 1:] if marker_idx is not None else all_lines
        while body_lines and not body_lines[-1].strip():
            body_lines.pop()
        full = [line[:200] for line in body_lines[-40:]]
        while full and sum(len(line) for line in full) > 4000:
            full.pop(0)
        tail = [line for line in full if line.strip()][-3:]

        succeeded = status == "completed" and exit_code == 0
        prefix = "Ran" if succeeded else "Failed"
        text = f"{prefix}: {command} \u00b7 exit {exit_code}"
        result = {
            "type": "command",
            "command": command,
            "exit_code": exit_code,
            "duration_ms": None,
            "tail": tail,
            "full": full,
        }
        self.server.post_agent(self.agent, kind="result", text=text, result=result, sender=self.agent)

    def _post_edit_result(self, meta: Dict[str, Any]) -> None:
        name = str(meta.get("name") or "")
        file_kind = "add" if name == "write_file" else "update"
        verb = "Added" if file_kind == "add" else "Changed"
        locations = meta.get("locations") if isinstance(meta.get("locations"), list) else []
        raw_paths: List[str] = []
        for loc in locations:
            if isinstance(loc, dict) and loc.get("path"):
                raw_paths.append(str(loc["path"]))
        if not raw_paths:
            raw_input = meta.get("rawInput") if isinstance(meta.get("rawInput"), dict) else {}
            if raw_input.get("Path"):
                raw_paths.append(str(raw_input["Path"]))
        files: List[Dict[str, Any]] = []
        summaries: List[str] = []
        for raw_p in raw_paths:
            disp = self._display_path(raw_p)
            if not disp:
                continue
            files.append({"path": disp, "kind": file_kind, "added": None, "removed": None})
            summaries.append(f"{verb}: {disp}")
        if not files:
            return
        text = "; ".join(summaries[:5])
        if len(summaries) > 5:
            text += f"; +{len(summaries) - 5} more"
        self.server.post_agent(
            self.agent,
            kind="result",
            text=text,
            result={"type": "files", "files": files},
            sender=self.agent,
        )

    def _handle_session_update(self, params: Dict[str, Any]) -> None:
        upd = params.get("update")
        if not isinstance(upd, dict):
            return
        kind = upd.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = upd.get("content")
            if isinstance(content, dict):
                txt = content.get("text")
                if isinstance(txt, str) and txt:
                    with self._lock:
                        self._say_chunks.append(txt)
            return

        if kind in ("agent_thought_chunk", "available_commands_update", "usage_update", "session_info_update", "plan"):
            return

        if kind in ("tool_call", "tool_call_update"):
            if kind == "tool_call":
                self._flush_say_buffer()
            tid = str(upd.get("toolCallId") or "")
            if not tid:
                return
            with self._lock:
                meta = dict(self._tool_meta.get(tid) or {})
                for key in ("name", "kind", "title", "status", "rawInput", "rawOutput", "locations"):
                    if key in upd and upd[key] is not None:
                        meta[key] = upd[key]
                self._tool_meta[tid] = meta
                already_reported = tid in self._reported_tools

            status = str(meta.get("status") or "")
            tool_kind = str(meta.get("kind") or "")
            if tool_kind == "execute" and status in ("completed", "failed") and not already_reported:
                with self._lock:
                    if tid in self._reported_tools:
                        return
                    self._reported_tools.add(tid)
                self._post_command_result(tid, meta, status)
            elif tool_kind == "edit" and status == "completed" and not already_reported:
                with self._lock:
                    if tid in self._reported_tools:
                        return
                    self._reported_tools.add(tid)
                self._post_edit_result(meta)

    def _answer_permission(self, request_id: Any, outcome: Dict[str, Any]) -> bool:
        return self._write_json({"jsonrpc": "2.0", "id": request_id, "result": {"outcome": outcome}})

    def _request_permission(self, message: Dict[str, Any]) -> None:
        self._flush_say_buffer()
        request_id = message.get("id")
        params = message.get("params") or {}
        tool_call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
        options = params.get("options") if isinstance(params.get("options"), list) else []

        allow_once_id: Optional[str] = None
        reject_once_id: Optional[str] = None
        for opt in options:
            if not isinstance(opt, dict):
                continue
            opt_kind = opt.get("kind")
            opt_id = opt.get("optionId")
            if not isinstance(opt_id, str) or not opt_id:
                continue
            if opt_kind == "allow_once" and allow_once_id is None:
                allow_once_id = opt_id
            elif opt_kind == "reject_once" and reject_once_id is None:
                reject_once_id = opt_id

        reject_outcome = (
            {"outcome": "selected", "optionId": reject_once_id}
            if reject_once_id is not None
            else {"outcome": "cancelled"}
        )
        if allow_once_id is None:
            self._answer_permission(request_id, reject_outcome)
            return

        tool_kind = str(tool_call.get("kind") or "")
        raw_input = tool_call.get("rawInput") if isinstance(tool_call.get("rawInput"), dict) else {}
        title = self._clean(tool_call.get("title") or "")
        name = self._clean(tool_call.get("name") or "tool")

        if tool_kind == "execute":
            exact_action = self._clean(raw_input.get("CommandLine") or title or name)
            readable_action = " ".join(exact_action.split())
            why_stopped = "agy wants to run a command"
        elif tool_kind == "edit":
            locations = tool_call.get("locations") if isinstance(tool_call.get("locations"), list) else []
            paths = [self._display_path(loc.get("path")) for loc in locations if isinstance(loc, dict) and loc.get("path")]
            if not paths and raw_input.get("Path"):
                p = self._display_path(raw_input.get("Path"))
                if p:
                    paths.append(p)
            exact_action = "Change files: " + (", ".join(paths) if paths else "project files")
            readable_action = exact_action
            why_stopped = "agy wants to change files"
        else:
            exact_action = title or name
            readable_action = exact_action
            why_stopped = f"agy wants to use {name}"

        with self._lock:
            recent_actions = [self._clean(cmd) for cmd in self._recent_commands]

        card = build_card(
            cli="agy",
            why_stopped=why_stopped,
            exact_action=exact_action,
            readable_action=readable_action,
            target=self._clean("this PC: " + self.cwd),
            recent_actions=recent_actions,
        )
        card_message = self.server.post_approval_card(
            self.agent, card, sender=self.agent,
            action_kind={"execute": "command", "edit": "files"}.get(tool_kind, "tool"),
        )
        pending = _PendingApproval(
            request_id=request_id,
            card_id=card_message["card_id"],
            exact_action=card["exact_action"],
            allow_option_id=allow_once_id,
            reject_outcome=reject_outcome,
            created_at=time.monotonic(),
        )
        with self._lock:
            if self._state in ("stopped", "crashed"):
                return
            self._pending[request_id] = pending
        threading.Thread(target=self._watch_decision, args=(pending,), daemon=True).start()

    def _finish_pending(self, pending: _PendingApproval, approved: bool) -> bool:
        with self._lock:
            cur = self._pending.get(pending.request_id)
            if cur is not pending:
                return False
            self._pending.pop(pending.request_id, None)
            if self._state in ("stopped", "crashed"):
                return False
        outcome = (
            {"outcome": "selected", "optionId": pending.allow_option_id}
            if approved
            else pending.reject_outcome
        )
        return self._answer_permission(pending.request_id, outcome)

    def _watch_decision(self, pending: _PendingApproval) -> None:
        while True:
            try:
                with self._lock:
                    if self._pending.get(pending.request_id) is not pending:
                        return
                    if self._state in ("stopped", "crashed"):
                        return
                state = self.server.broker.status(pending.card_id)
                if state.get("status") == "approved":
                    try:
                        self.server.broker.consume(pending.card_id, pending.exact_action)
                        self._finish_pending(pending, approved=True)
                    except Exception:
                        self._finish_pending(pending, approved=False)
                    return
                if state.get("status") == "declined":
                    self._finish_pending(pending, approved=False)
                    return
                expired = state.get("status") == "expired"
                timed_out = time.monotonic() - pending.created_at >= self._decision_timeout_s
                if expired or timed_out:
                    if self._finish_pending(pending, approved=False):
                        self._post_status("agy was told no: the card expired")
                    return
                time.sleep(0.025)
            except Exception:
                self._finish_pending(pending, approved=False)
                return

    def _answer_method_not_found(self, request_id: Any) -> None:
        self._write_json({
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": "Method not found"},
        })

    def _handle_message(self, message: Dict[str, Any]) -> None:
        method = message.get("method")
        if method is not None:
            if "id" in message:
                if method == "session/request_permission":
                    self._request_permission(message)
                else:
                    self._answer_method_not_found(message.get("id"))
            elif method == "session/update":
                params = message.get("params") or {}
                if isinstance(params, dict):
                    self._handle_session_update(params)
            return

        if "id" not in message:
            return
        req_id = message.get("id")
        with self._lock:
            is_prompt = self._active_prompt_id is not None and req_id == self._active_prompt_id
            event = None if is_prompt else self._rpc_events.pop(req_id, None)
            if event is not None:
                self._rpc_responses[req_id] = message
        if is_prompt:
            self._on_prompt_response(message)
        elif event is not None:
            event.set()

    def _drain_stderr(self, proc: subprocess.Popen[str]) -> None:
        if proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                text = self._clean(line.rstrip())
                if text.strip():
                    self._stderr_tail.append(text)
        except Exception:
            pass

    def _abort_requests(self) -> None:
        events = list(self._rpc_events.values())
        self._rpc_events.clear()
        for req_id in list(self._rpc_responses):
            self._rpc_responses[req_id] = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": "agy ACP server stopped"},
            }
        for ev in events:
            ev.set()

    def _read_loop(self, proc: subprocess.Popen[str]) -> None:
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    try:
                        message = json.loads(line)
                        if isinstance(message, dict):
                            self._handle_message(message)
                    except Exception:
                        continue
        except Exception:
            pass
        finally:
            announce_crash = False
            with self._lock:
                if self._proc is proc and self._state not in ("stopped", "needs_login"):
                    self._state = "crashed"
                    self._active_prompt_id = None
                    self._pending.clear()
                    self._queued.clear()
                    self._abort_requests()
                    announce_crash = True
            if announce_crash:
                self._post_status("agy stopped. Start Ohm1 again to reconnect.")
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            self._state = "stopped"
            self._active_prompt_id = None
            self._pending.clear()
            self._queued.clear()
            self._say_chunks.clear()
            proc = self._proc
            self._proc = None
            self._abort_requests()
        if proc is not None:
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
            if proc.poll() is None:
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=1.5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=1.5)
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass
        return self.status()
