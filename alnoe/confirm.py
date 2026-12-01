"""Plain-English approval card builder for pending CLI actions.

Standard library only. Refuses to build a card without `why_stopped` and `exact_action`
so the phone never displays a blind approval prompt.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

_HIGH_RISK_RE = re.compile(
    r"\b(rm\s+-rf|del\s+/[sq]|format(?:\.com)?\s+[a-z](?=:)|mkfs|dd\s+if=|git\s+push\s+--force|reset\s+--hard|drop\s+table|shutdown|reboot"
    r"|remove-item\b[^\n]*-recurse|rmdir\s+/s|rd\s+/s|stop-computer|restart-computer|format-volume|clear-disk)\b",
    re.IGNORECASE,
)
_MEDIUM_RISK_RE = re.compile(
    r"\b(git\s+push|git\s+commit|pip\s+install|npm\s+install|chmod|chown|mv\s+|cp\s+|write|edit|delete|unlink"
    r"|set-content|add-content|out-file|new-item|remove-item|copy-item|move-item|rename-item|set-itemproperty"
    r"|copy\s+|move\s+|ren\s+|mkdir|md\s+|rmdir|rd\s+|del\s+|erase\s+)\b",
    re.IGNORECASE,
)

VALID_RISKS = ("low", "medium", "high")

# The shell's own ways of writing a file, which the command-name list above cannot see: `>`, `>>`, `2>`, `1>`.
# Not writes: stream merges (`2>&1`, `>&2`), the null device, comparisons and arrows (`>=`, `=>`, `->`).
_REDIRECT_RE = re.compile(
    r"(?<![-=<>|])(?:\b[12])?>>?(?![&=>])\s*"
    r"(?!(?:/dev/null|nul|\$null)(?=\s|$|[;&|)]))(?=\S)",
    re.IGNORECASE,
)
# Commands that write a file through an option rather than a redirect.
_WRITE_COMMAND_RE = re.compile(
    r"\|\s*tee\b|\bsed\s+(?:-[a-z]*i\b|--in-place)|\bsort\b[^|;&]*\s-o\s*\S",
    re.IGNORECASE,
)
# Text handed to a shell to run: its contents are shell code, so a `>` in there is a real write.
_SHELL_WRAPPER_RE = re.compile(
    r"\b(?:(?:powershell|pwsh)(?:\.exe)?\b[^\"'|;&]*?\s-c(?:ommand)?|cmd(?:\.exe)?\s+/c|(?:ba|z|da)?sh\s+-c)\s+"
    r"(\"(?:[^\"\\]|\\.)*\"|'[^']*')",
    re.IGNORECASE,
)
# Any other quoted text is data (`echo "a > b"`, `python -c "...3>2..."`), so it is removed before looking.
_QUOTED_RE = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'[^']*'")


def _writes_file(command: str, _depth: int = 0) -> bool:
    """True when shell text writes a file by redirect or by a write option (tee, sed -i, sort -o)."""
    if _depth < 3:
        for match in _SHELL_WRAPPER_RE.finditer(command):
            if _writes_file(match.group(1)[1:-1], _depth + 1):
                return True
    # A placeholder, not a blank: `> "my file.txt"` must still have a target after the quotes are taken out.
    outside_quotes = _QUOTED_RE.sub(" _quoted_ ", command)
    return bool(_REDIRECT_RE.search(outside_quotes) or _WRITE_COMMAND_RE.search(outside_quotes))


def infer_risk(exact_action: str) -> str:
    """Infer a baseline risk tier ('low' | 'medium' | 'high') from the command text."""
    if _HIGH_RISK_RE.search(exact_action):
        return "high"
    if _MEDIUM_RISK_RE.search(exact_action) or _writes_file(exact_action):
        return "medium"
    return "low"


def build_card(
    *,
    cli: str,
    why_stopped: Optional[str],
    exact_action: Optional[str],
    readable_action: Optional[str] = None,
    target: str = "",
    recent_actions: Optional[Sequence[str]] = None,
    risk: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a plain-English approval card dict.

    Raises ValueError if `why_stopped` or `exact_action` is missing/blank.
    """
    why = (why_stopped or "").strip()
    action = (exact_action or "").strip()
    if not why:
        raise ValueError("Refusing to build approval card: why_stopped is required.")
    if not action:
        raise ValueError("Refusing to build approval card: exact_action is required.")

    cli_name = (cli or "agent").strip() or "agent"
    clean_target = (target or "workspace").strip() or "workspace"
    chosen_risk = (risk or infer_risk(action)).strip().lower()
    if chosen_risk not in VALID_RISKS:
        raise ValueError(f"Invalid risk level {chosen_risk!r}; expected one of {VALID_RISKS}.")

    readable = action if readable_action is None else (str(readable_action).strip() or action)
    short_action = readable if len(readable) <= 64 else readable[:61] + "..."
    headline = f"{cli_name} wants to run: {short_action}"
    recent: List[str] = [str(item).strip() for item in (recent_actions or []) if str(item).strip()][-5:]

    card = {
        "headline": headline,
        "why_stopped": why,
        "exact_action": action,
        "target": clean_target,
        "recent_actions": recent,
        "risk": chosen_risk,
    }
    if readable_action is not None:
        card["readable_action"] = readable
    return card
