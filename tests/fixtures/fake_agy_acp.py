#!/usr/bin/env python3
"""Fake `agy acp` (Agent Client Protocol over stdio) for the agy CLI bridge tests.

Usage: python fake_agy_acp.py <scenario.json> <record.json>"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

if len(sys.argv) != 3:
    sys.stderr.write("usage: fake_agy_acp.py SCENARIO.json RECORD.json\n")
    sys.exit(2)

with open(sys.argv[1], "r", encoding="utf-8") as _f:
    SCENARIO = json.load(_f)
RECORD_PATH = sys.argv[2]

_OUT = threading.Lock()
_REC = threading.Lock()
_RECORD = []
_ANSWERS = {}
_ANSWER_EVENTS = {}
_STATE = {"cwd": os.getcwd(), "session": None, "turn": 0, "req": 0}

DEFAULT_OPTIONS = [{"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                   {"optionId": "deny", "name": "Deny", "kind": "reject_once"}]


def send(obj):
    data = (json.dumps(obj, ensure_ascii=True) + "\n").encode("utf-8")
    with _OUT:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def record(msg):
    with _REC:
        _RECORD.append(msg)
        tmp = RECORD_PATH + ".tmp"
        # Windows: replacing record.json fails while a test has it open for reading. Retry until it lets go
        # (5 s), never crash the fake over it (see tests/test_fixture_record_while_read.py).
        deadline = time.monotonic() + 5.0
        while True:
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(_RECORD, f, indent=1)
                os.replace(tmp, RECORD_PATH)
                return
            except OSError as exc:
                if time.monotonic() >= deadline:
                    sys.stderr.write(f"fake_agy_acp: record not written: {exc}\n")
                    return
                time.sleep(0.01)


def update(upd):
    send({"jsonrpc": "2.0", "method": "session/update",
          "params": {"sessionId": _STATE["session"], "update": upd}})


def ask(method, params):
    """Send a request to the client and wait for its answer."""
    _STATE["req"] += 1
    rid = str(_STATE["req"])
    ev = threading.Event()
    _ANSWER_EVENTS[rid] = ev
    send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    ev.wait(60)
    return _ANSWERS.get(rid) or {}


def picked_kind(answer, options):
    outcome = ((answer.get("result") or {}).get("outcome") or {})
    if outcome.get("outcome") != "selected":
        return None
    for o in options:
        if o.get("optionId") == outcome.get("optionId"):
            return o.get("kind")
    return None


def abs_path(rel, slash_drive=False):
    p = os.path.join(_STATE["cwd"], rel)
    if slash_drive and os.name == "nt":
        return "/" + p.replace("\\", "/")
    return p


def tool(tid, name, kind, title, status, **extra):
    is_update = extra.pop("_update", False)
    upd = {"sessionUpdate": "tool_call_update" if is_update else "tool_call",
           "toolCallId": tid, "name": name, "kind": kind, "title": title, "status": status}
    upd.update(extra)
    return upd


def run_command(step):
    tid, cmd = step.get("id", "c1"), step["command"]
    raw_in = {"CommandLine": cmd, "WaitMsBeforeAsync": 5000, "toolSummary": "run"}
    update(tool(tid, "run_command", "execute", cmd, "in_progress", args=raw_in, rawInput=raw_in))
    allowed = True
    if step.get("ask"):
        options = step.get("options", DEFAULT_OPTIONS)
        update(tool(tid, "run_command", "execute", cmd, "pending", _update=True, args=raw_in, rawInput=raw_in))
        answer = ask("session/request_permission", {
            "sessionId": _STATE["session"],
            "toolCall": {"sessionUpdate": "tool_call", "toolCallId": tid, "name": "run_command", "args": raw_in,
                         "status": "pending", "kind": "execute", "title": cmd, "rawInput": raw_in},
            "options": options})
        allowed = picked_kind(answer, options) == "allow_once"
    if not allowed:
        update(tool(tid, "run_command", "execute", cmd, "failed", _update=True, rawInput=raw_in,
                    rawOutput={"output": "The user denied this command.", "exit_code": None}))
        return
    if step.get("write_file"):
        with open(os.path.join(_STATE["cwd"], step["write_file"]), "w", encoding="utf-8") as f:
            f.write("ran")
    code = step.get("exit_code", 0)
    out = ("Created At: 2026-11-28T18:29:16-05:00\nCompleted At: 2026-11-28T18:29:17-05:00\n"
           f"Command exited with code {code}.\n\nCommand output:\n{step.get('output', '')}\r\n\n")
    update(tool(tid, "run_command", "execute", cmd, "completed" if code == 0 else "failed", _update=True,
                rawInput=raw_in, rawOutput={"output": out, "exit_code": code}))


def edit(step, asking=False):
    tid, name = step.get("id", "e1"), step.get("name", "write_file")
    reported = abs_path(step["path"], step.get("slash_drive", False))
    real = abs_path(step["path"])
    args = {"Path": real, "Content": "x", "Overwrite": True}
    update(tool(tid, name, "edit", "File " + os.path.basename(real), "in_progress", args=args,
                locations=[{"path": real}], rawInput=args))
    if asking:
        answer = ask("session/request_permission", {
            "sessionId": _STATE["session"],
            "toolCall": {"toolCallId": tid, "name": name, "kind": "edit", "title": "File " + os.path.basename(real),
                         "locations": [{"path": real}], "rawInput": args},
            "options": DEFAULT_OPTIONS})
        if picked_kind(answer, DEFAULT_OPTIONS) != "allow_once":
            update(tool(tid, name, "edit", "File", "failed", _update=True, locations=[{"path": real}]))
            return
    with open(real, "w", encoding="utf-8") as f:
        f.write("x")
    update(tool(tid, name, "edit", "File " + reported, "completed", _update=True, locations=[{"path": reported}]))


def play(prompt_id):
    turns = SCENARIO.get("turns", [])
    steps = turns[_STATE["turn"]]["steps"] if _STATE["turn"] < len(turns) else [{"kind": "chunk", "text": "ok"}]
    _STATE["turn"] += 1
    for step in steps:
        k = step["kind"]
        if k == "chunk":
            update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": step["text"]}})
        elif k == "thought":
            update({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": step["text"]}})
        elif k == "noise":
            update({"sessionUpdate": "available_commands_update", "availableCommands": [{"name": "goal"}]})
            update({"sessionUpdate": "usage_update", "used": 15706, "size": 1048576})
            update({"sessionUpdate": "session_info_update", "title": "A title"})
        elif k == "command":
            run_command(step)
        elif k == "edit":
            edit(step)
        elif k == "ask_edit":
            edit(step, asking=True)
        elif k == "ask_other":
            options = DEFAULT_OPTIONS
            answer = ask("session/request_permission", {
                "sessionId": _STATE["session"],
                "toolCall": {"toolCallId": step.get("id", "o1"), "name": step["name"], "kind": "other",
                             "title": step.get("title", "")},
                "options": options})
            update({"sessionUpdate": "tool_call_update", "toolCallId": step.get("id", "o1"), "name": step["name"],
                    "kind": "other", "status": "completed" if picked_kind(answer, options) == "allow_once" else "failed"})
        elif k == "unknown_request":
            ask(step["method"], step.get("params", {"sessionId": _STATE["session"], "path": "x"}))
        elif k == "prompt_error":
            send({"jsonrpc": "2.0", "id": prompt_id, "error": {"code": -32603, "message": step["message"]}})
            return
        elif k == "crash":
            sys.stdout.flush()
            os._exit(step.get("exit_code", 1))
    send({"jsonrpc": "2.0", "id": prompt_id,
          "result": {"stopReason": "end_turn", "usage": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15}}})


MODES = {"currentModeId": "default", "availableModes": [
    {"id": "default", "name": "Default", "description": "Ask before edits and commands, per your permission settings."},
    {"id": "accept-edits", "name": "Accept edits", "description": "Approve file edits in the workspace without asking."},
    {"id": "auto", "name": "Auto", "description": "Approve edits and safe commands; ask before irreversible actions."},
    {"id": "plan", "name": "Plan", "description": "Plan carefully before executing a task."}]}


def handle(msg):
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if method is None:                                   # an answer to one of our requests
        rid = str(mid)
        _ANSWERS[rid] = msg
        if rid in _ANSWER_EVENTS:
            _ANSWER_EVENTS[rid].set()
        return
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": 1,
            "agentCapabilities": {"loadSession": True, "sessionCapabilities": {"resume": {}, "close": {}, "load": {}}},
            "agentInfo": {"name": "Antigravity ACP Server", "version": "1.5.19"},
            "authMethods": [{"id": "oauth-personal", "name": "Log in with Google"}]}})
    elif method == "session/new":
        if SCENARIO.get("auth_error"):
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": "Authentication required"}})
            return
        _STATE["cwd"] = params.get("cwd") or _STATE["cwd"]
        _STATE["session"] = SCENARIO.get("new_session_id", "s-new")
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": _STATE["session"], "modes": MODES}})
    elif method == "session/resume":
        sid = params.get("sessionId")
        if sid in SCENARIO.get("known_sessions", []):
            _STATE["cwd"] = params.get("cwd") or _STATE["cwd"]
            _STATE["session"] = sid
            send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": sid, "modes": MODES}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32002, "message": "Session not found"}})
    elif method == "session/set_mode":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif method == "session/prompt":
        threading.Thread(target=play, args=(mid,), daemon=True).start()
    elif method == "session/cancel":
        pass
    elif mid is not None:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Method not found"}})


def main():
    for line in sys.stdin.buffer:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line.decode("utf-8"))
        except ValueError:
            continue
        record(msg)
        handle(msg)


if __name__ == "__main__":
    main()
