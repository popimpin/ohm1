"""Fail-closed bridge between an Alnoe workspace and ``codex app-server``."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, List, Optional, Tuple

from alnoe.cli.session import scrub_secrets
from alnoe.confirm import build_card
from alnoe.permissions import codex_thread_params


_POWERSHELL_COMMAND_RE = re.compile(
    r'^\s*(?:"[^"]*powershell(?:\.exe)?"|(?:\S*[\\/])?powershell(?:\.exe)?)'
    r'[ \t]+.*?-Command[ \t]+(?P<command>.*)\Z',
    re.IGNORECASE,
)
_CMD_COMMAND_RE = re.compile(
    r'^\s*(?:"[^"]*cmd(?:\.exe)?"|(?:\S*[\\/])?cmd(?:\.exe)?)'
    r'[ \t]+/c[ \t]+(?P<command>.*)\Z',
    re.IGNORECASE,
)


def _unwrap_shell_command(exact_action: str) -> str:
    match = _POWERSHELL_COMMAND_RE.match(exact_action) or _CMD_COMMAND_RE.match(exact_action)
    if match is None:
        return exact_action
    command = match.group("command").strip()
    if len(command) >= 2 and command[0] == command[-1] and command[0] in ("\"", "'"):
        command = command[1:-1].strip()
    return command or exact_action


SIGN_IN_LINE = "Codex isn't signed in on this PC. Run `codex login` in a terminal, then Stop and Start Ohm1."
_AUTH_ERROR_RE = re.compile(r"\b401\b|unauthori[sz]ed|missing bearer|not logged in", re.IGNORECASE)


def codex_signed_in(codex_path: Optional[str] = None, env: Optional[Dict[str, str]] = None) -> bool:
    """`codex login status` exits 0 when signed in, 1 when not (codex 0.159, checked 2026-11-28). Offline and fast.

    If the check itself cannot run, say "signed in" and let codex speak for itself - never block on our own check."""
    exe = codex_path or shutil.which("codex")
    if not exe:
        return True
    try:
        return subprocess.run([exe, "login", "status"], capture_output=True, text=True, timeout=15,
                              env=env).returncode == 0
    except Exception:  # any failure of the check itself: fail open, codex then reports for itself
        return True


@dataclass
class _PendingApproval:
    request_id: Any
    card_id: str
    exact_action: str
    created_at: float


class CodexBridge:
    def __init__(
        self,
        server: Any,
        *,
        cwd: str,
        agent: str = "codex",
        command: Optional[List[str]] = None,
        decision_timeout_s: float = 900.0,
        env: Optional[Dict[str, str]] = None,
        freedom: str = "changes",
        login_check: Optional[Any] = None,
    ) -> None:
        self.server = server
        self.cwd = str(cwd)
        self.agent = agent
        self._command = list(command) if command is not None else None
        # The real codex is checked for a sign-in before it starts; a custom command (tests, fakes) is not,
        # unless the caller passes its own check.
        self._login_check = login_check if login_check is not None else (
            None if command is not None else (lambda: codex_signed_in(env=self._child_env))
        )
        self._said_sign_in = False
        self._said_reconnecting = False
        self._decision_timeout_s = float(decision_timeout_s)
        self._freedom = str(freedom or "changes")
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
        self._thread_id: Optional[str] = None
        self._model: Optional[str] = None
        self._next_request_id = 0
        self._rpc_events: Dict[Any, threading.Event] = {}
        self._rpc_responses: Dict[Any, Dict[str, Any]] = {}
        self._pending: Dict[Any, _PendingApproval] = {}
        self._queued: Deque[str] = deque()
        self._file_paths: Dict[str, List[str]] = {}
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

    def _display_path(self, value: Any) -> str:
        raw_path = str(value or "")
        path = raw_path if os.path.isabs(raw_path) else os.path.join(self.cwd, raw_path)
        absolute = os.path.abspath(path)
        cwd = os.path.abspath(self.cwd)
        try:
            inside = os.path.commonpath([os.path.normcase(cwd), os.path.normcase(absolute)]) == os.path.normcase(cwd)
        except ValueError:
            inside = False
        return self._clean(os.path.relpath(absolute, cwd) if inside else absolute)

    def _post_command_result(self, item: Dict[str, Any]) -> None:
        exact_command = self._clean(item.get("command"))
        action_commands = []
        for action in item.get("commandActions") or []:
            if isinstance(action, dict):
                command = self._clean(action.get("command")).strip()
                if command:
                    action_commands.append(command)
        readable = " ; ".join(action_commands) if action_commands else _unwrap_shell_command(exact_command)
        readable = " ".join(readable.split())                 # one line: Codex sends multi-line commands
        readable = self._shorten(self._clean(readable), 80)
        exit_code = self._optional_int(item.get("exitCode"))
        duration_ms = self._optional_int(item.get("durationMs"))
        succeeded = item.get("status") == "completed" and exit_code == 0
        seconds = (duration_ms or 0) / 1000.0
        prefix = "Ran" if succeeded else "Failed"
        text = f"{prefix}: {readable} \u00b7 exit {exit_code} \u00b7 {seconds:.1f} s"

        output_lines = self._clean(item.get("aggregatedOutput")).splitlines()
        while output_lines and not output_lines[-1].strip():
            output_lines.pop()
        full = [line[:200] for line in output_lines[-40:]]
        while full and sum(len(line) for line in full) > 4000:
            full.pop(0)
        tail = [line for line in full if line.strip()][-3:]
        result = {
            "type": "command",
            "command": readable,
            "exit_code": exit_code,
            "duration_ms": duration_ms,
            "tail": tail,
            "full": full,
        }
        self.server.post_agent(self.agent, kind="result", text=text, result=result, sender=self.agent)

    def _post_file_result(self, item: Dict[str, Any]) -> None:
        summaries = []
        files = []
        for change in item.get("changes") or []:
            if not isinstance(change, dict):
                continue
            kind_data = change.get("kind") or {}
            kind = str(kind_data.get("type") or "update") if isinstance(kind_data, dict) else str(kind_data)
            path = self._display_path(change.get("path"))
            diff_lines = str(change.get("diff") or "").splitlines()
            added = sum(line.startswith("+") and not line.startswith("+++") for line in diff_lines)
            removed = sum(line.startswith("-") and not line.startswith("---") for line in diff_lines)
            if kind == "add":
                summary = f"Added: {path} (+{added})"
            elif kind == "delete":
                summary = f"Deleted: {path}"
            else:
                summary = f"Changed: {path} (+{added} \u2212{removed})"
            summaries.append(summary)
            files.append({"path": path, "kind": kind, "added": added, "removed": removed})
        if not files:
            return
        text = "; ".join(summaries[:5])
        if len(summaries) > 5:
            text += f"; +{len(summaries) - 5} more"
        self.server.post_agent(
            self.agent, kind="result", text=text, result={"type": "files", "files": files}, sender=self.agent
        )

    def _post_status(self, text: str) -> None:
        try:
            self.server.post_agent(self.agent, kind="status", text=self._clean(text), sender=self.agent)
        except Exception:
            pass

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._state == "working"

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "state": self._state,
                "thread_id": self._thread_id,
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

    def _new_request(self, method: str, params: Dict[str, Any]) -> Tuple[Any, threading.Event]:
        with self._lock:
            self._next_request_id += 1
            request_id = self._next_request_id
            event = threading.Event()
            self._rpc_events[request_id] = event
        message = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        if not self._write_json(message):
            with self._lock:
                self._rpc_events.pop(request_id, None)
            raise RuntimeError("Codex app-server is not accepting messages")
        return request_id, event

    def _request(self, method: str, params: Dict[str, Any], timeout_s: float = 30.0) -> Dict[str, Any]:
        request_id, event = self._new_request(method, params)
        if not event.wait(timeout_s):
            with self._lock:
                self._rpc_events.pop(request_id, None)
                self._rpc_responses.pop(request_id, None)
            raise TimeoutError(f"Codex did not answer {method}")
        with self._lock:
            response = self._rpc_responses.pop(request_id, {})
        if "error" in response:
            error = response.get("error") or {}
            raise RuntimeError(str(error.get("message") or f"Codex rejected {method}"))
        result = response.get("result")
        if not isinstance(result, dict):
            raise RuntimeError(f"Codex returned an invalid response to {method}")
        return result

    def _notify(self, method: str, params: Dict[str, Any]) -> bool:
        return self._write_json({"jsonrpc": "2.0", "method": method, "params": params})

    def start(self) -> Dict[str, Any]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self.status()
            self._state = "starting"

        if self._login_check is not None and not self._login_check():
            # Not an exception: the app treats a bridge error as a failed Start and would stop pairing too.
            with self._lock:
                self._state = "needs_login"
            self._post_status(SIGN_IN_LINE)
            return self.status()

        command = self._command or [shutil.which("codex"), "app-server"]
        if not command[0]:
            raise FileNotFoundError("codex was not found on PATH")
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
            self._request("initialize", {"clientInfo": {"name": "alnoe", "version": "14"}})
            if not self._notify("initialized", {}):
                raise RuntimeError("Codex app-server stopped during initialization")
            result = self._request(
                "thread/start",
                codex_thread_params(self._freedom, self.cwd),
            )
            thread = result.get("thread") or {}
            thread_id = thread.get("id")
            if not isinstance(thread_id, str) or not thread_id:
                raise RuntimeError("Codex did not return a thread id")
            model_name = result.get("model") or (thread.get("model") if isinstance(thread, dict) else None)
            with self._lock:
                self._thread_id = thread_id
                self._model = str(model_name).strip() if isinstance(model_name, str) and model_name.strip() else None
                self._state = "ready"
            return self.status()
        except Exception:
            self.stop()
            raise

    def _start_turn(self, text: str) -> Dict[str, Any]:
        with self._lock:
            thread_id = self._thread_id
            if self._state not in ("ready", "working") or thread_id is None:
                raise RuntimeError("Codex bridge is not ready")
            self._state = "working"
        result = self._request(
            "turn/start",
            {"threadId": thread_id, "input": [{"type": "text", "text": text}]},
        )
        turn = result.get("turn") or {}
        response = self.status()
        response["turn_id"] = turn.get("id")
        return response

    def send(self, text: str) -> Dict[str, Any]:
        clean_text = str(text or "").strip()
        if not clean_text:
            raise ValueError("Message text cannot be empty")
        with self._lock:
            needs_login = self._state == "needs_login"
        if needs_login:
            self._post_status(SIGN_IN_LINE)
            return self.status()
        with self._lock:
            if self._state == "working":
                self._queued.append(clean_text)
                queued = True
            elif self._state == "ready":
                self._state = "working"
                queued = False
            else:
                raise RuntimeError(f"Codex bridge is {self._state}")
        if queued:
            self._post_status("Codex is busy - your message is queued")
            return self.status()
        return self._start_turn(clean_text)

    def _turn_completed(self) -> None:
        with self._lock:
            self._said_reconnecting = False      # a new turn may say "Reconnecting..." once again
            next_text = self._queued.popleft() if self._queued else None
            if next_text is None and self._state == "working":
                self._state = "ready"
        self._post_status("Codex finished")
        if next_text is not None:
            threading.Thread(target=self._queued_turn, args=(next_text,), daemon=True).start()

    def _queued_turn(self, text: str) -> None:
        try:
            self._start_turn(text)
        except Exception as exc:
            self._post_status(str(exc))

    def _request_approval(self, message: Dict[str, Any]) -> None:
        method = message.get("method")
        request_id = message.get("id")
        params = message.get("params") or {}
        item_id = str(params.get("itemId") or "")

        if method == "item/commandExecution/requestApproval":
            exact_action = self._clean(params.get("command"))
            why_stopped = self._clean(params.get("reason") or "Codex wants to run a command")
            action_commands = []
            command_actions = params.get("commandActions")
            if isinstance(command_actions, list):
                for action in command_actions:
                    if isinstance(action, dict):
                        command = self._clean(action.get("command")).strip()
                        if command:
                            action_commands.append(command)
            readable_action = " ; ".join(action_commands) if action_commands else _unwrap_shell_command(exact_action)
            readable_action = " ".join(readable_action.split())   # one line: Codex sends multi-line commands
        elif method == "item/fileChange/requestApproval":
            with self._lock:
                paths = list(self._file_paths.get(item_id, []))
            clean_paths = [self._clean(path) for path in paths if self._clean(path)]
            exact_action = (
                "Change files: " + ", ".join(clean_paths)
                if clean_paths else "Change files (paths not reported)"
            )
            readable_action = exact_action
            why_stopped = self._clean(params.get("reason") or "Codex wants to change files")
        else:
            return

        if not exact_action:
            self._answer_error(request_id)
            return
        with self._lock:
            recent_actions = list(self._recent_commands)
        card = build_card(
            cli="Codex",
            why_stopped=why_stopped,
            exact_action=exact_action,
            readable_action=readable_action,
            target=self._clean("this PC: " + self.cwd),
            recent_actions=[self._clean(action) for action in recent_actions],
        )
        card_message = self.server.post_approval_card(
            self.agent, card, sender=self.agent,
            action_kind="files" if method == "item/fileChange/requestApproval" else "command",
        )
        pending = _PendingApproval(
            request_id=request_id,
            card_id=card_message["card_id"],
            exact_action=card["exact_action"],
            created_at=time.monotonic(),
        )
        with self._lock:
            if self._state in ("stopped", "crashed"):
                return
            self._pending[request_id] = pending
        threading.Thread(target=self._watch_decision, args=(pending,), daemon=True).start()

    def _finish_pending(self, request_id: Any, decision: str) -> bool:
        with self._lock:
            pending = self._pending.get(request_id)
            if pending is None:
                return False
            self._pending.pop(request_id, None)
            if self._state in ("stopped", "crashed"):
                return False
        return self._write_json(
            {"jsonrpc": "2.0", "id": request_id, "result": {"decision": decision}}
        )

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
                        self._finish_pending(pending.request_id, "accept")
                    except Exception:
                        self._finish_pending(pending.request_id, "decline")
                    return
                if state.get("status") == "declined":
                    # The person said no: "cancel" refuses the step AND stops this job (codex schema: "the turn
                    # will also be immediately interrupted"). Plain "decline" let Codex carry on and try the same
                    # thing another way - 4 tries at one delete on the 11/30 live check. Owner: Decline stops the job.
                    # Expiry/timeouts/errors below stay "decline": nobody said no, the step just does not run.
                    self._finish_pending(pending.request_id, "cancel")
                    return
                expired = state.get("status") == "expired"
                timed_out = time.monotonic() - pending.created_at >= self._decision_timeout_s
                if expired or timed_out:
                    if self._finish_pending(pending.request_id, "decline"):
                        self._post_status("Codex was told no: the card expired")
                    return
                time.sleep(0.025)
            except Exception:
                self._finish_pending(pending.request_id, "decline")
                return

    def _answer_error(self, request_id: Any) -> None:
        self._write_json({
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": "Method not found"},
        })

    def _handle_notification(self, message: Dict[str, Any]) -> None:
        method = message.get("method")
        params = message.get("params") or {}
        if method == "item/started":
            item = params.get("item") or {}
            if item.get("type") == "fileChange":
                paths = [
                    str(change.get("path") or "")
                    for change in (item.get("changes") or [])
                    if isinstance(change, dict) and change.get("path")
                ]
                with self._lock:
                    self._file_paths[str(item.get("id") or "")] = paths
        elif method == "item/completed":
            item = params.get("item") or {}
            item_type = item.get("type")
            if item_type == "agentMessage":
                text = self._clean(item.get("text"))
                if text.strip():
                    self.server.post_agent(self.agent, kind="say", text=text, sender=self.agent)
            elif item_type == "commandExecution":
                command = self._clean(item.get("command"))
                if command.strip():
                    with self._lock:
                        self._recent_commands.append(command)
                if item.get("status") in ("completed", "failed"):
                    self._post_command_result(item)
            elif item_type == "fileChange" and item.get("status") in (None, "completed"):
                self._post_file_result(item)
        elif method == "turn/plan/updated":
            turn_id = str(params.get("turnId") or "")
            steps = [
                {"step": self._clean(step.get("step")), "status": self._clean(step.get("status"))}
                for step in (params.get("plan") or [])
                if isinstance(step, dict)
            ]
            if turn_id:
                self.server.upsert_plan(
                    self.agent,
                    turn_id,
                    steps,
                    sender=self.agent,
                    explanation=self._clean(params.get("explanation")) or None,
                )
        elif method == "thread/tokenUsage/updated":
            self._report_token_usage(params)
        elif method == "turn/completed":
            self._turn_completed()
        elif method == "error":
            error = params.get("error") or {}
            message = str(error.get("message") or "Codex reported an error")
            if _AUTH_ERROR_RE.search(message):
                # a raw 401 carries the API URL, cf-ray and request id - tell the person what to do instead
                if not self._said_sign_in:
                    self._said_sign_in = True
                    self._post_status(SIGN_IN_LINE)
                return
            if message.startswith("Reconnecting"):
                if self._said_reconnecting:
                    return
                self._said_reconnecting = True
                message = "Reconnecting..."
            self._post_status(message)

    def _report_token_usage(self, params: Dict[str, Any]) -> None:
        """Map codex app-server `thread/tokenUsage/updated` params to `server.report_usage`."""
        report_fn = getattr(self.server, "report_usage", None)
        if not callable(report_fn):
            return
        token_usage = params.get("tokenUsage")
        if not isinstance(token_usage, dict):
            return
        last = token_usage.get("last")
        if not isinstance(last, dict):
            last = token_usage.get("total")
        if not isinstance(last, dict):
            return
        ctx = last.get("inputTokens")
        if not isinstance(ctx, int) or isinstance(ctx, bool) or ctx < 0:
            ctx = last.get("totalTokens")
        if not isinstance(ctx, int) or isinstance(ctx, bool) or ctx < 0:
            return
        raw_win = token_usage.get("modelContextWindow")
        win = raw_win if isinstance(raw_win, int) and not isinstance(raw_win, bool) and raw_win > 0 else None
        raw_out = last.get("outputTokens")
        turn_tokens = raw_out if isinstance(raw_out, int) and not isinstance(raw_out, bool) and raw_out >= 0 else None
        with self._lock:
            model = self._model or "codex"
        try:
            report_fn(
                self.agent,
                model=model,
                context_tokens=ctx,
                context_window=win,
                turn_tokens=turn_tokens,
            )
        except Exception:
            pass

    def _handle_message(self, message: Dict[str, Any]) -> None:
        method = message.get("method")
        if method is not None:
            if "id" in message:
                if method in (
                    "item/commandExecution/requestApproval",
                    "item/fileChange/requestApproval",
                ):
                    self._request_approval(message)
                else:
                    self._answer_error(message.get("id"))
            else:
                self._handle_notification(message)
            return
        if "id" not in message:
            return
        with self._lock:
            request_id = message.get("id")
            event = self._rpc_events.pop(request_id, None)
            if event is not None:
                self._rpc_responses[request_id] = message
        if event is not None:
            event.set()

    def _drain_stderr(self, proc: subprocess.Popen[str]) -> None:
        """Keep Codex's last 50 error-output lines (redacted) so a crash can say why (sprint 18 Fold check)."""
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
        for request_id in self._rpc_responses:
            self._rpc_responses[request_id] = {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32000, "message": "Codex app-server stopped"},
            }
        for event in events:
            event.set()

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
                if self._state != "stopped":
                    self._state = "crashed"
                    self._pending.clear()
                    self._queued.clear()
                    self._abort_requests()
                    announce_crash = True
            if announce_crash:
                self._post_status("Codex stopped unexpectedly")
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
                time.sleep(0.2)                      # let the stderr reader catch the last lines
                print(f"[ohm1-server] Codex stopped unexpectedly (exit code {proc.poll()}); its last error output:")
                for text in list(self._stderr_tail):
                    print(f"[codex] {text}")

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            self._state = "stopped"
            self._pending.clear()
            self._queued.clear()
            proc = self._proc
            self._abort_requests()
        if proc is not None:
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
            if proc.poll() is None:
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2.0)
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass
        return self.status()
