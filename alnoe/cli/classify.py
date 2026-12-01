"""Fail-closed rule-based classifier for CLI actions.

Reads `classify_rules.json`, unwraps shell/remote wrappers (`sh -c`, `sudo`,
`ssh`, `cmd /c`, `powershell -Command`, `env`, `adb shell`), and fails closed
to `"write_or_spend"` for anything unknown or chained with shell operators.
Standard library only.
"""
from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_CLASSIFY_RULES_PATH = Path(__file__).resolve().with_name("classify_rules.json")


def load_classify_rules(rules_path: Optional[Path] = None) -> Dict[str, Any]:
    path = Path(rules_path) if rules_path else DEFAULT_CLASSIFY_RULES_PATH
    return json.loads(path.read_text(encoding="utf-8"))


def _unwrap_tokens(tokens: List[str]) -> Optional[str]:
    """If `tokens` starts with a shell/remote wrapper, return the inner command string."""
    if not tokens:
        return None
    head = Path(tokens[0]).name.lower()
    if head in ("sh", "bash", "zsh", "dash"):
        for idx, tok in enumerate(tokens[1:], 1):
            if tok in ("-c", "-lc") and idx + 1 < len(tokens):
                return " ".join(tokens[idx + 1 :])
        return None
    if head == "cmd":
        for idx, tok in enumerate(tokens[1:], 1):
            if tok.lower() in ("/c", "/k") and idx + 1 < len(tokens):
                return " ".join(tokens[idx + 1 :])
        return None
    if head in ("powershell", "pwsh"):
        for idx, tok in enumerate(tokens[1:], 1):
            if tok.lower() in ("-command", "-c") and idx + 1 < len(tokens):
                return " ".join(tokens[idx + 1 :])
        return None
    if head in ("sudo", "nohup"):
        rest = [t for t in tokens[1:] if not t.startswith("-")]
        return " ".join(rest) if rest else None
    if head == "env":
        idx = 1
        while idx < len(tokens) and (tokens[idx].startswith("-") or "=" in tokens[idx]):
            idx += 1
        return " ".join(tokens[idx:]) if idx < len(tokens) else None
    if head == "ssh":
        # ssh [flags] host <command...>
        idx = 1
        while idx < len(tokens) and tokens[idx].startswith("-"):
            idx += 2 if tokens[idx] in ("-p", "-i", "-l", "-o") else 1
        if idx + 1 < len(tokens):
            return " ".join(tokens[idx + 1 :])
        return None
    if head == "adb" and len(tokens) >= 3 and tokens[1] == "shell":
        return " ".join(tokens[2:])
    return None


def classify_action(
    text: str,
    *,
    rules_path: Optional[Path] = None,
    _depth: int = 0,
) -> Dict[str, Any]:
    """Classify `text` into {'kind': 'read' | 'write_or_spend', 'reason': str}.

    Fails closed to `'write_or_spend'` on any unknown command, wrapper without
    a safe inner read, or unsafe shell operator.
    """
    rules = load_classify_rules(rules_path)
    raw = (text or "").strip()
    if not raw:
        return {"kind": "write_or_spend", "reason": "empty_action_fail_closed"}
    if _depth > 4:
        return {"kind": "write_or_spend", "reason": "max_unwrap_depth_fail_closed"}

    for op in rules.get("unsafe_shell_operators", []):
        if op in raw:
            return {"kind": "write_or_spend", "reason": f"unsafe_operator:{op}"}

    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError:
        return {"kind": "write_or_spend", "reason": "unparseable_shell_fail_closed"}

    if not tokens:
        return {"kind": "write_or_spend", "reason": "empty_tokens_fail_closed"}

    head = Path(tokens[0]).name.lower()

    # Check if wrapped (sh -c, sudo, ssh, cmd /c, powershell, env, adb shell)
    if head in set(rules.get("wrapper_prefixes", [])):
        inner = _unwrap_tokens(tokens)
        if not inner:
            return {"kind": "write_or_spend", "reason": f"opaque_wrapper:{head}"}
        inner_res = classify_action(inner, rules_path=rules_path, _depth=_depth + 1)
        return {
            "kind": inner_res["kind"],
            "reason": f"wrapped({head})->{inner_res['reason']}",
        }

    # Explicit write/spend token check
    write_tokens = {w.lower() for w in rules.get("write_or_spend_tokens", [])}
    if head in write_tokens:
        return {"kind": "write_or_spend", "reason": f"write_token:{head}"}

    # Output-writing flag check (e.g. --output=x.txt, --output x.txt, -o out.txt)
    output_flags = [f.lower() for f in rules.get("output_flags", [])]
    for tok in tokens[1:]:
        tl = tok.lower()
        for flag in output_flags:
            if tl == flag or tl.startswith(flag + "="):
                return {"kind": "write_or_spend", "reason": f"output_flag:{flag}"}

    # Explicit safe read prefix check (must match exact token boundary)
    normalized = " ".join(tokens).lower()
    for prefix in rules.get("read_prefixes", []):
        p = prefix.lower()
        if normalized == p or normalized.startswith(p + " "):
            return {"kind": "read", "reason": f"read_prefix:{p}"}

    # Fail closed on anything unknown
    return {"kind": rules.get("default", "write_or_spend"), "reason": "unknown_fail_closed"}
