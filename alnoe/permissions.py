"""First-run and Settings permission model for Ohm1 (standard library only)."""
from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


def run_hint() -> str:
    """Return the platform-appropriate Python command prefix for Ohm1 hints."""
    return "python -m alnoe" if os.name == "nt" else "python3 -m alnoe"


REACH_VALUES = ("this_pc", "tailscale")
FREEDOM_VALUES = ("everything", "changes", "folder", "guarded")
AGY_USE_VALUES = ("off", "cli", "ide")
AGY_FREEDOM_VALUES = ("changes", "folder", "guarded")

AGY_INFO_LINE = "agy runs its own commands; Ohm1 can't stop them. Set that inside Antigravity."

AGY_SAFEST: Dict[str, str] = {"use": "off", "freedom": "changes"}

SAFEST: Dict[str, Any] = {
    "reach": "this_pc",
    "agents": {"codex": "everything", "claude": "everything"},
    "agent_messages": False,
    "phone_types_into_agy": False,
    "chosen": False,
    "agy": dict(AGY_SAFEST),
}

TODAY: Dict[str, Any] = {
    "reach": "tailscale",
    "agents": {"codex": "changes", "claude": "changes"},
    "agent_messages": True,
    "phone_types_into_agy": True,
    "chosen": True,
}


def safest_defaults() -> Dict[str, Any]:
    return deepcopy(SAFEST)


def _is_windows(windows: Optional[bool]) -> bool:
    return (os.name == "nt") if windows is None else bool(windows)


def _today_agy(is_win: bool) -> Dict[str, str]:
    return {"use": "ide" if is_win else "off", "freedom": "changes"}


def _validate_agy(raw_agy: Any, is_win: bool) -> Dict[str, str]:
    if not isinstance(raw_agy, dict):
        return dict(AGY_SAFEST)
    use = raw_agy.get("use")
    if not isinstance(use, str) or use not in AGY_USE_VALUES:
        use = AGY_SAFEST["use"]
    if use == "ide" and not is_win:
        use = "off"
    freedom = raw_agy.get("freedom")
    if not isinstance(freedom, str) or freedom not in AGY_FREEDOM_VALUES:
        freedom = AGY_SAFEST["freedom"]
    return {"use": use, "freedom": freedom}


def from_saved(saved: Optional[Dict[str, Any]], windows: Optional[bool] = None) -> Dict[str, Any]:
    """Resolve persisted `app.json` dict into a validated permissions dict."""
    is_win = _is_windows(windows)
    if saved is None or not isinstance(saved, dict):
        return safest_defaults()

    if "permissions" not in saved:
        out = deepcopy(TODAY)
        out["reach"] = "this_pc" if saved.get("mode") == "local" else "tailscale"
        out["chosen"] = True
        out["agy"] = _today_agy(is_win)
        return out

    raw = saved.get("permissions")
    if not isinstance(raw, dict):
        return safest_defaults()

    reach = raw.get("reach") if raw.get("reach") in REACH_VALUES else SAFEST["reach"]
    raw_agents = raw.get("agents") if isinstance(raw.get("agents"), dict) else {}
    codex = raw_agents.get("codex") if raw_agents.get("codex") in FREEDOM_VALUES else SAFEST["agents"]["codex"]
    claude = raw_agents.get("claude") if raw_agents.get("claude") in FREEDOM_VALUES else SAFEST["agents"]["claude"]
    agent_messages = raw.get("agent_messages") if isinstance(raw.get("agent_messages"), bool) else SAFEST["agent_messages"]
    phone_types_into_agy = (
        raw.get("phone_types_into_agy")
        if isinstance(raw.get("phone_types_into_agy"), bool)
        else SAFEST["phone_types_into_agy"]
    )
    chosen = raw.get("chosen") is True
    agy = _validate_agy(raw.get("agy"), is_win) if "agy" in raw else _today_agy(is_win)
    return {
        "reach": reach,
        "agents": {"codex": codex, "claude": claude},
        "agent_messages": agent_messages,
        "phone_types_into_agy": phone_types_into_agy,
        "chosen": chosen,
        "agy": agy,
    }


def _freedom_options() -> List[Dict[str, Any]]:
    return [
        {
            "value": "everything",
            "label": "Ask me for everything",
            "line": "Every command and every file change waits for your yes.",
        },
        {
            "value": "changes",
            "label": "Ask before changes",
            "line": "Reading is free; commands and edits wait for your yes.",
        },
        {
            "value": "folder",
            "label": "Free inside the project folder",
            "line": "It can run commands and change files in the project folder without asking.",
        },
        # Sprint 32. Listed last so the numbers people already type in the terminal setup keep their meaning.
        {
            "value": "guarded",
            "label": "Free, except what you'd regret",
            "line": "Routine work runs by itself. Deleting, pushing, sending, spending, system or out-of-folder changes ask your phone.",
        },
    ]


def describe() -> List[Dict[str, Any]]:
    """Return ordered permission sections with the safest option listed first."""
    return [
        {
            "key": "reach",
            "question": "Who can reach this PC?",
            "safest": "this_pc",
            "options": [
                {
                    "value": "this_pc",
                    "label": "Only this PC",
                    "line": "Your phone can't connect. Nothing outside this computer can reach Ohm1.",
                },
                {
                    "value": "tailscale",
                    "label": "My devices on Tailscale",
                    "line": "Phones and PCs signed in to your Tailscale network can pair and connect.",
                },
            ],
        },
        {
            "key": "agents.codex",
            "question": "How much freedom should Codex have?",
            "safest": "everything",
            "options": _freedom_options(),
        },
        {
            "key": "agents.claude",
            "question": "How much freedom should Claude have?",
            "safest": "everything",
            "options": _freedom_options(),
        },
        {
            "key": "agent_messages",
            "question": "Can agents talk to each other?",
            "safest": False,
            "options": [
                {
                    "value": False,
                    "label": "Off",
                    "line": "Agents only talk to you, not to each other.",
                },
                {
                    "value": True,
                    "label": "On",
                    "line": "Agents can send each other messages and hand work over.",
                },
            ],
        },
        {
            "key": "phone_types_into_agy",
            "question": "Can your phone type into agy?",
            "safest": False,
            "options": [
                {
                    "value": False,
                    "label": "Off",
                    "line": "Your phone can read agy's work but can't type into it.",
                },
                {
                    "value": True,
                    "label": "On",
                    "line": "What you send to agy from the phone is typed into the Antigravity window.",
                },
            ],
        },
    ]


def describe_agy(windows: Optional[bool] = None) -> List[Dict[str, Any]]:
    """Return the two Sprint 30 agy permission sections (`agy.use` and `agy.freedom`)."""
    is_win = _is_windows(windows)
    use_options: List[Dict[str, Any]] = [
        {
            "value": "off",
            "label": "Not used",
            "line": "Ohm1 leaves agy alone.",
        },
        {
            "value": "cli",
            "label": "agy CLI",
            "line": "Ohm1 runs agy for you. Its commands come to you for a yes before they run.",
        },
    ]
    if is_win:
        use_options.append(
            {
                "value": "ide",
                "label": "Antigravity window (IDE)",
                "line": "Ohm1 watches the Antigravity window. It can't stop agy's commands there.",
            }
        )
    return [
        {
            "key": "agy.use",
            "question": "How do you use agy?",
            "safest": "off",
            "options": use_options,
        },
        {
            "key": "agy.freedom",
            "question": "How much freedom should agy have (CLI)?",
            "safest": "changes",
            "options": [
                {
                    "value": "changes",
                    "label": "Ask before commands",
                    "line": "Commands wait for your yes. agy edits files in the project folder by itself.",
                },
                {
                    "value": "folder",
                    "label": "Free inside the project folder",
                    "line": "Edits and safe commands run without asking; risky ones still ask you.",
                },
                {
                    "value": "guarded",
                    "label": "Free, except what you'd regret",
                    "line": "Routine work runs by itself. Deleting, pushing, sending, spending, system or out-of-folder changes ask your phone.",
                },
            ],
        },
    ]


def agy_mode(freedom: Any) -> str:
    """Map agy CLI freedom tier to `agy acp` `session/set_mode` modeId."""
    if freedom == "folder":
        return "auto"
    return "default"


# Codex's workspace-write sandbox keeps .git read-only, and approving a step on the phone does not lift that (live
# check 11/30: an approved write into .git came back "access denied"). Owner's call: commits and pushes go through
# Ohm1's Git panel, so Codex is told up front instead of probing .git and asking for steps that cannot work.
CODEX_GIT_NOTE = (
    "In this sandbox the project's .git folder is read-only, so git add, commit, push and other commands that write "
    "to .git will fail even if approved. Do not try them. Make the file changes, then tell the person they can "
    "commit and push from the Git panel in Ohm1."
)


def codex_thread_params(freedom: str, cwd: str) -> Dict[str, Any]:
    """Map freedom tier to `codex app-server` `thread/start` parameters."""
    if freedom == "changes":
        params = {"cwd": cwd, "approvalPolicy": "untrusted", "sandbox": "workspace-write"}
    elif freedom == "folder":
        params = {"cwd": cwd, "approvalPolicy": "never", "sandbox": "workspace-write"}
    elif freedom == "guarded":
        # Codex stops on anything not trivially safe; Ohm1's rule (alnoe.guard) answers the routine stops.
        params = {"cwd": cwd, "approvalPolicy": "untrusted", "sandbox": "workspace-write"}
    else:
        return {"cwd": cwd, "approvalPolicy": "untrusted", "sandbox": "read-only"}
    params["developerInstructions"] = CODEX_GIT_NOTE
    return params


def ask_in_terminal(
    ask: Callable[[str], str] = input,
    say: Callable[[str], Any] = print,
) -> Dict[str, Any]:
    """Interactively prompt for each permission section in the terminal."""
    chosen = safest_defaults()
    for section in describe():
        say(section["question"])
        options = section["options"]
        for idx, opt in enumerate(options, start=1):
            say(f"  {idx}. {opt['label']} - {opt['line']}")
        if section["key"] == "agents.claude":
            say(f"  Note: {AGY_INFO_LINE}")
        while True:
            raw = str(ask(f"Choose [1-{len(options)}, Enter for 1]: ") or "").strip()
            if raw == "":
                picked = options[0]["value"]
                break
            if raw.isdigit():
                num = int(raw)
                if 1 <= num <= len(options):
                    picked = options[num - 1]["value"]
                    break
            say(f"Please enter a number from 1 to {len(options)} (or press Enter for 1).")

        key = section["key"]
        if key == "reach":
            chosen["reach"] = picked
        elif key == "agents.codex":
            chosen["agents"]["codex"] = picked
        elif key == "agents.claude":
            chosen["agents"]["claude"] = picked
        elif key == "agent_messages":
            chosen["agent_messages"] = picked
        elif key == "phone_types_into_agy":
            chosen["phone_types_into_agy"] = picked

    chosen["chosen"] = True
    return chosen


def ask_project_in_terminal(
    ask: Callable[[str], str] = input,
    say: Callable[[str], Any] = print,
    current: Optional[str] = None,
) -> Optional[str]:
    """Ask for the project folder Codex and agy work in. Enter keeps `current` (or skips when none is set)."""
    say("Project folder: where Codex and agy work. They only start once one is set.")
    hint = f"Enter to keep {current}" if current else "Enter to skip for now"
    while True:
        raw = str(ask(f"Folder path ({hint}): ") or "").strip().strip('"').strip("'")
        if raw == "":
            return current or None
        folder = Path(raw).expanduser()
        if folder.is_dir():
            return str(folder.resolve())
        say(f"{raw} is not a folder on this PC. Type the full path of an existing folder.")


def ask_agy_in_terminal(
    ask: Callable[[str], str] = input,
    say: Callable[[str], Any] = print,
    windows: Optional[bool] = None,
) -> Dict[str, str]:
    """Interactively prompt for agy use and CLI freedom in the terminal."""
    chosen = dict(AGY_SAFEST)
    for section in describe_agy(windows=windows):
        say(section["question"])
        options = section["options"]
        for idx, opt in enumerate(options, start=1):
            say(f"  {idx}. {opt['label']} - {opt['line']}")
        while True:
            raw = str(ask(f"Choose [1-{len(options)}, Enter for 1]: ") or "").strip()
            if raw == "":
                picked = options[0]["value"]
                break
            if raw.isdigit():
                num = int(raw)
                if 1 <= num <= len(options):
                    picked = options[num - 1]["value"]
                    break
            say(f"Please enter a number from 1 to {len(options)} (or press Enter for 1).")

        if section["key"] == "agy.use":
            chosen["use"] = picked
        elif section["key"] == "agy.freedom":
            chosen["freedom"] = picked
    return chosen
