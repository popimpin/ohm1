"""Unified CLISession + codex driver for Ohm-Alnoe.

Secret scrubbing, a buffered output ring, lifecycle states and a clean child environment, combined with
`alnoe.setup.detect` and `alnoe.confirm` approval-card gating.
Standard library only.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional

from alnoe.approve import ApprovalBroker, ApprovalError
from alnoe.cli.classify import classify_action
from alnoe.setup.detect import CLI_NAMES, detect_all

_TOKEN_RE = re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._-]{16,})\b")

# Re-export ApprovalError for backwards compatibility with callers importing from session
ApprovalRequiredError = ApprovalError


def scrub_secrets(text: str) -> str:
    """Scrub common bearer/API token patterns from CLI output before relaying."""
    if not text:
        return ""
    return _TOKEN_RE.sub("[REDACTED_TOKEN]", text)


def _driver_args(cli_name: str) -> List[str]:
    """Return interactive driver flags per supported CLI."""
    if cli_name == "codex":
        return []
    if cli_name == "claude":
        return []
    if cli_name == "agy":
        return []
    if cli_name == "ollama":
        return []
    raise ValueError(f"Unsupported CLI {cli_name!r}; expected one of {CLI_NAMES}")


def _clean_env(path_override: Optional[str] = None) -> Dict[str, str]:
    """Build the child environment for a CLI agent."""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if path_override is not None:
        env["PATH"] = path_override
    return env


class CLISession:
    """Unified start / send / read / stop / status interface over detected CLIs."""

    def __init__(
        self,
        cli_name: str,
        *,
        extra_args: Optional[List[str]] = None,
        cwd: Optional[str] = None,
        path_override: Optional[str] = None,
        max_lines: int = 500,
    ) -> None:
        if cli_name not in CLI_NAMES:
            raise ValueError(f"Unsupported CLI {cli_name!r}; expected one of {CLI_NAMES}")
        self.cli_name = cli_name
        self.extra_args = list(extra_args or [])
        self.cwd = cwd
        self.path_override = path_override
        self._lines: Deque[str] = deque(maxlen=max_lines)
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._reader: Optional[threading.Thread] = None
        self._state = "idle"
        self._started_at: Optional[float] = None
        self._binary_path: Optional[str] = None

    def _read_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        try:
            for raw_line in proc.stdout:
                cleaned = scrub_secrets(raw_line.rstrip("\r\n"))
                with self._lock:
                    self._lines.append(cleaned)
        except Exception:
            pass
        finally:
            rc = proc.poll()
            with self._lock:
                if self._state != "stopped":
                    self._state = "stopped" if rc is not None else self._state

    def start(self) -> Dict[str, Any]:
        """Resolve the CLI via detect_all() and launch the child process."""
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self.status()

        report = detect_all(path_override=self.path_override, check_versions=False)
        info = report["clis"].get(self.cli_name) or {}
        binary_path = info.get("path")
        if not info.get("installed") or not binary_path:
            raise FileNotFoundError(f"CLI {self.cli_name!r} is not installed on PATH.")

        cmd = [binary_path] + _driver_args(self.cli_name) + self.extra_args
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            cwd=self.cwd,
            env=_clean_env(self.path_override),
        )
        reader = threading.Thread(target=self._read_loop, args=(proc,), daemon=True)
        with self._lock:
            self._proc = proc
            self._reader = reader
            self._binary_path = binary_path
            self._started_at = time.time()
            self._state = "running"
        reader.start()
        return self.status()

    def send(
        self,
        text: str,
        *,
        card_id: Optional[str] = None,
        broker: Optional[ApprovalBroker] = None,
        strict: bool = False,
    ) -> None:
        """Send input to the running CLI.

        Write/spend classification is decided by `classify_action(text)` (fail-closed);
        `strict=True` can only make the gate stricter, never looser. Any gated send
        requires an external `ApprovalBroker.consume(card_id, text)` pass.
        """
        verdict = classify_action(text)
        needs_approval = strict or (verdict["kind"] != "read")
        if needs_approval:
            if broker is None or not isinstance(broker, ApprovalBroker):
                raise ApprovalError("Refusing send: external ApprovalBroker is required for gated actions.")
            if not card_id:
                raise ApprovalError(f"Refusing send ({verdict['reason']}): approved card_id is required.")
            broker.consume(card_id, text)

        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            raise RuntimeError(f"CLI session {self.cli_name!r} is not running.")

        payload = text if text.endswith("\n") else text + "\n"
        proc.stdin.write(payload)
        proc.stdin.flush()

    def read(self, tail: Optional[int] = None) -> List[str]:
        """Return buffered output lines (optionally last `tail` lines)."""
        with self._lock:
            items = list(self._lines)
        if tail is not None and tail >= 0:
            return items[-tail:]
        return items

    def stop(self, timeout_s: float = 2.0) -> Dict[str, Any]:
        """Terminate the CLI process cleanly."""
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=timeout_s)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if proc is not None and proc.stdout is not None:
            try:
                proc.stdout.close()
            except Exception:
                pass
        with self._lock:
            self._state = "stopped"
        return self.status()

    def status(self) -> Dict[str, Any]:
        """Return current session status snapshot."""
        with self._lock:
            proc = self._proc
            rc = proc.poll() if proc is not None else None
            state = self._state
            if proc is not None and rc is not None and state == "running":
                state = "stopped"
                self._state = "stopped"
            return {
                "cli": self.cli_name,
                "state": state,
                "pid": proc.pid if proc is not None else None,
                "returncode": rc,
                "binary_path": self._binary_path,
                "buffered_lines": len(self._lines),
            }
