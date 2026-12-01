"""Local Ollama as an Ohm1 agent.

Talks to the user's own Ollama on this PC (``/api/chat``, standard library only), keeps the recent conversation, and
posts each reply into the phone thread as agent ``ollama``. Nothing leaves the PC.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from alnoe.cli.session import scrub_secrets

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
AGENT = "ollama"
SYSTEM_PROMPT = (
    "You are a local model running on the user's own PC through Ohm1. Messages may come from the user's phone or "
    "from another agent (they start with [from <agent>]). Answer briefly and plainly."
)


def _request(base_url: str, path: str, body: Optional[Dict[str, Any]] = None, timeout: float = 5.0) -> Dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=data,
        method="POST" if body is not None else "GET",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read() or b"{}").get("error") or exc.reason
        except ValueError:
            detail = exc.reason
        raise RuntimeError(f"Ollama said: {detail}") from None
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise RuntimeError(f"Ollama is not answering on this PC ({reason})") from None


def ollama_answers(base_url: str, timeout: float = 1.0, api: str = "ollama") -> bool:
    try:
        _request(base_url, "/models" if api == "openai" else "/api/version", timeout=timeout)
        return True
    except RuntimeError:
        return False


def _model_label(name: str) -> str:
    """A model id as people read it: llama-server reports a file path; show the file name without .gguf."""
    base = name.replace("/", "\\").split("\\")[-1]
    return base[:-5] if base.lower().endswith(".gguf") else base


def pick_chat_model(names: List[str]) -> Optional[str]:
    """First installed model that is not an embedding model (Ollama lists the newest first)."""
    for name in names:
        if "embed" not in name.lower():
            return name
    return None


class OllamaBridge:
    def __init__(self, server: Any, *, base_url: str = DEFAULT_OLLAMA_URL, model: Optional[str] = None,
                 history_limit: int = 20, timeout_s: float = 300.0, api: str = "ollama",
                 max_tokens: int = 1024) -> None:
        if api not in ("ollama", "openai"):
            raise ValueError("api must be 'ollama' or 'openai'")
        self.server = server
        self.base_url = base_url
        self.api = api
        self.max_tokens = int(max_tokens)
        self.model = model
        self.history_limit = max(2, int(history_limit))
        self.timeout_s = float(timeout_s)
        self._history: List[Dict[str, str]] = []
        self._lock = threading.Lock()

    def _status(self, text: str) -> None:
        self.server.post_agent(AGENT, kind="status", text=text, sender=AGENT)

    def start(self) -> None:
        if not self.model:
            try:
                if self.api == "openai":
                    listed = _request(self.base_url, "/models").get("data", [])
                    self.model = pick_chat_model([m.get("id", "") for m in listed])
                else:
                    tags = _request(self.base_url, "/api/tags")
                    self.model = pick_chat_model([m.get("name", "") for m in tags.get("models", [])])
            except RuntimeError as exc:
                self._status(str(exc))
                return
        if self.model:
            engine = "llama-server" if self.api == "openai" else "Ollama"
            self._status(f"Local model ready: {_model_label(self.model)} via {engine} "
                         "(runs on this PC; nothing leaves it).")
        else:
            self._status("No local chat model is installed in Ollama. Pull one, e.g. `ollama pull qwen2.5-coder:3b`.")

    def stop(self) -> None:
        return

    def _chat(self, messages: List[Dict[str, str]]) -> str:
        if self.api == "openai":
            reply = _request(
                self.base_url,
                "/chat/completions",
                {"model": self.model, "messages": messages, "stream": False, "max_tokens": self.max_tokens},
                timeout=self.timeout_s,
            )
            choice = (reply.get("choices") or [{}])[0]
            content = str((choice.get("message") or {}).get("content") or "").strip()
            if not content and choice.get("finish_reason") == "length":
                raise RuntimeError(f"The local model ran out of tokens while thinking ({self.max_tokens} max).")
        else:
            reply = _request(
                self.base_url,
                "/api/chat",
                {"model": self.model, "messages": messages, "stream": False},
                timeout=self.timeout_s,
            )
            content = str((reply.get("message") or {}).get("content") or "").strip()
        if not content:
            raise RuntimeError("The local model returned an empty reply.")
        return content

    def send(self, text: str) -> None:
        if not self.model:
            raise RuntimeError("No local chat model is installed in Ollama.")
        with self._lock:
            self._history.append({"role": "user", "content": text})
            self._history = self._history[-self.history_limit:]
            messages = [{"role": "system", "content": SYSTEM_PROMPT}] + list(self._history)
            try:
                content = self._chat(messages)
            except RuntimeError:
                self._history.pop()
                raise
            self._history.append({"role": "assistant", "content": content})
            self._history = self._history[-self.history_limit:]
        self.server.post_agent(AGENT, kind="say", text=scrub_secrets(content), sender=AGENT)
