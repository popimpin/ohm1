#!/usr/bin/env python3
"""Fake ``codex app-server`` for sprint 14 bridge tests.

This is a standard-library-only JSON-RPC 2.0 peer that speaks the Codex
app-server protocol over stdio (one JSON object per line - in and out).  It is
not a real agent: it reads a scenario file and, for every ``turn/start`` it
receives, plays that scenario's next turn.

Usage:
    python fake_codex_appserver.py <scenario.json> <record.json>

It also records *every client message it receives* (initialize, initialized,
thread/start, turn/start, and the JSON-RPC answers the client sends back to the
requests this fixture issued) into ``record.json`` so tests can assert on the
exact messages the bridge produced.

Protocol implemented here (client = the Codex bridge under test):

    client -> fixture
        {"jsonrpc":"2.0","id":1,"method":"initialize","params":{"clientInfo":{...}}}
        {"jsonrpc":"2.0","method":"initialized","params":{}}
        {"jsonrpc":"2.0","id":2,"method":"thread/start","params":{"cwd":...,"approvalPolicy":...,"sandbox":...}}
        {"jsonrpc":"2.0","id":3,"method":"turn/start","params":{"threadId":...,"input":[{"type":"text","text":...}]}}
        {"jsonrpc":"2.0","id":"<rid>","result":{"decision":"accept"|"decline"}}   (answer to a request below)
        {"jsonrpc":"2.0","id":"<rid>","error":{"code":-32601,...}}                 (answer to an unknown request)

    fixture -> client (notifications, no id)
        item/started, item/completed (userMessage/agentMessage/reasoning/
            commandExecution/fileChange), turn/completed, error

    fixture -> client (requests, with id; the fixture performs its action only
        after the id is answered with ``accept``)
        item/commandExecution/requestApproval
        item/fileChange/requestApproval
        any other method (to exercise fail-closed JSON-RPC error handling)

Scenario steps (top-level ``"turns": [{"steps": [...]}, ...]``):
    {"kind":"say","text":...}                       -> agentMessage item
    {"kind":"reasoning","text":...}                 -> reasoning item (never posted)
    {"kind":"command_completed","command":...}      -> a finished commandExecution item
    {"kind":"command_approval","id":..., "itemId":..., "command":..., "reason":...,
     "cwd":..., "await":true, "write_file":..., "write_content":...}
    {"kind":"file_change_approval","id":..., "itemId":..., "paths":[...],
     "reason":..., "grantRoot":..., "started":true, "await":true,
     "write_file":..., "write_content":...}
    {"kind":"unknown_request","id":..., "method":..., "params":{...}, "await":true}
    {"kind":"error","message":...}
    {"kind":"crash","exit_code":1}

String fields support ``${ENV:NAME}`` substitution so the scenario can echo
child-environment secrets back through the protocol (used by the redaction
test).  ``write_file`` is resolved against the thread cwd and is only created
when the matching approval request is answered with ``accept``.
"""
from __future__ import annotations

import json
import os
import queue
import re
import sys
import threading
import time

# --- script arguments -------------------------------------------------------

if len(sys.argv) != 3:
    sys.stderr.write("usage: fake_codex_appserver.py SCENARIO.json RECORD.json\n")
    sys.exit(2)

_SCENARIO_PATH = sys.argv[1]
_RECORD_PATH = sys.argv[2]

with open(_SCENARIO_PATH, "r", encoding="utf-8") as _f:
    _SCENARIO = json.load(_f)

_ENV_RE = re.compile(r"\$\{ENV:([A-Za-z_][A-Za-z0-9_]*)\}")


def _resolve_env(value):
    if isinstance(value, str):
        return _ENV_RE.sub(lambda m: os.environ.get(m.group(1), m.group(0)), value)
    if isinstance(value, list):
        return [_resolve_env(item) for item in value]
    if isinstance(value, dict):
        return {key: _resolve_env(val) for key, val in value.items()}
    return value


_SCENARIO = _resolve_env(_SCENARIO)

# --- JSON-RPC output --------------------------------------------------------

_OUT_LOCK = threading.Lock()


def _send(obj):
    data = (json.dumps(obj, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")
    with _OUT_LOCK:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


# --- recording (client -> fixture messages) ---------------------------------

_RECORD = []
_RECORD_LOCK = threading.Lock()


def _record_message(msg):
    with _RECORD_LOCK:
        _RECORD.append(msg)
        tmp_path = _RECORD_PATH + ".tmp"
        # On Windows, replacing record.json fails (PermissionError) while a test has it open for reading. This used
        # to be swallowed, and when it hit the last message (the bridge's yes/no) the test waited out its 10 s - the
        # test_bridge_protocol_security flake. Retry until the reader lets go; give up only after 5 s, and say so on stderr.
        deadline = time.monotonic() + 5.0
        while True:
            try:
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(_RECORD, f, indent=2, ensure_ascii=True)
                os.replace(tmp_path, _RECORD_PATH)
                return
            except OSError as exc:
                if time.monotonic() >= deadline:
                    sys.stderr.write(f"fake_codex_appserver: record not written: {exc}\n")
                    return
                time.sleep(0.01)


# --- pending approval/unknown requests --------------------------------------

_PENDING = {}
_EVENTS = {}
_PENDING_LOCK = threading.Lock()
_ITEM_COUNTER = [0]
_CURRENT_CWD = [None]


def _auto_item(prefix):
    _ITEM_COUNTER[0] += 1
    return "item-" + prefix + "-" + str(_ITEM_COUNTER[0])


# Shapes follow the real Codex 0.149 schema (`codex app-server generate-json-schema`): items carry `id`
# (not `itemId`), errors are `params.error.message`, turn/completed carries `params.turn`. Corrected by Claude
# 2026-11-26 after review: a bridge built against `itemId` would pass here and fail on the real app-server.
def _item_started(thread_id, turn_id, typ, item_id, step):
    item = {"type": typ, "id": item_id}
    if typ == "commandExecution":
        item["command"] = step.get("command", "")
    if typ == "fileChange":
        item["changes"] = [{"path": p} for p in step.get("paths", [])]
    _send({
        "jsonrpc": "2.0",
        "method": "item/started",
        "params": {"threadId": thread_id, "turnId": turn_id, "item": item},
    })


def _item_completed(thread_id, turn_id, typ, item_id, step):
    item = {"type": typ, "id": item_id}
    if typ == "agentMessage":
        item["text"] = step.get("text", "")
    if typ == "reasoning":
        item["summary"] = []
        item["content"] = [step.get("text", "")]
    if typ == "commandExecution":
        item["command"] = step.get("command", "")
        # sprint 17: the real completed item carries these (codex 0.149 schema)
        for key, field in (("output", "aggregatedOutput"), ("exit_code", "exitCode"), ("duration_ms", "durationMs"),
                           ("status", "status"), ("commandActions", "commandActions")):
            if key in step:
                item[field] = step[key]
    if typ == "fileChange":
        item["changes"] = step.get("changes") or [{"path": p} for p in step.get("paths", [])]
        if "status" in step:
            item["status"] = step["status"]
    _send({
        "jsonrpc": "2.0",
        "method": "item/completed",
        "params": {"threadId": thread_id, "turnId": turn_id, "item": item},
    })


def _issue_request(rid, step, payload):
    with _PENDING_LOCK:
        _PENDING[rid] = step
    ev = threading.Event()
    with _PENDING_LOCK:
        _EVENTS[rid] = ev
    _send(payload)
    if step.get("await", True):
        ev.wait()


def _command_approval(thread_id, turn_id, step):
    item_id = step.get("itemId") or _auto_item("cmd")
    if step.get("started", True):
        _item_started(thread_id, turn_id, "commandExecution", item_id, step)
    rid = step["id"]
    params = {
        "threadId": thread_id,
        "turnId": turn_id,
        "itemId": item_id,
        "command": step.get("command", ""),
        "cwd": step.get("cwd", _CURRENT_CWD[0]),
        "reason": step.get("reason", ""),
    }
    if "commandActions" in step:          # real Codex sends the parsed inner command(s) here (sprint 14b)
        params["commandActions"] = step["commandActions"]
    _issue_request(rid, step, {
        "jsonrpc": "2.0",
        "id": rid,
        "method": "item/commandExecution/requestApproval",
        "params": params,
    })


def _file_change_approval(thread_id, turn_id, step):
    item_id = step.get("itemId") or _auto_item("file")
    if step.get("started", True):
        _item_started(thread_id, turn_id, "fileChange", item_id, step)
    rid = step["id"]
    params = {
        "threadId": thread_id,
        "turnId": turn_id,
        "itemId": item_id,
        "reason": step.get("reason", ""),
        "grantRoot": step.get("grantRoot", "/"),
    }
    _issue_request(rid, step, {
        "jsonrpc": "2.0",
        "id": rid,
        "method": "item/fileChange/requestApproval",
        "params": params,
    })


def _unknown_request(thread_id, turn_id, step):
    rid = step["id"]
    params = dict(step.get("params") or {})
    params.setdefault("threadId", thread_id)
    params.setdefault("turnId", turn_id)
    _issue_request(rid, step, {"jsonrpc": "2.0", "id": rid, "method": step["method"], "params": params})


def _perform_accept(step):
    filename = step.get("write_file")
    if not filename:
        return
    content = step.get("write_content", "hello")
    base = _CURRENT_CWD[0] or "."
    path = os.path.join(base, filename)
    dirname = os.path.dirname(path)
    if dirname:
        os.makedirs(dirname, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def _handle_response(msg):
    rid = msg.get("id")
    with _PENDING_LOCK:
        step = _PENDING.get(rid)
        ev = _EVENTS.get(rid)
    if step is not None and "result" in msg:
        if msg["result"].get("decision") == "accept":
            try:
                _perform_accept(step)
            except OSError:
                pass
    if ev is not None:
        ev.set()


# --- turn playback ----------------------------------------------------------

_TURN_INDEX = [0]


def _play_turn(msg, request_id):
    turns = _SCENARIO.get("turns", [])
    idx = _TURN_INDEX[0]
    if idx < len(turns):
        turn = turns[idx]
    else:
        turn = {"steps": []}
    _TURN_INDEX[0] = idx + 1

    turn_id = "turn-" + str(_TURN_INDEX[0])
    thread_id = msg.get("params", {}).get("threadId") or _SCENARIO.get("thread_id", "thread-fake")
    # Like the real app-server: answer turn/start at once, then stream the turn as notifications.
    if request_id is not None:
        _send({"jsonrpc": "2.0", "id": request_id, "result": {"turn": {"id": turn_id, "status": "inProgress"}}})

    for step in turn.get("steps", []):
        kind = step.get("kind")
        if kind == "say":
            item_id = step.get("itemId") or _auto_item("say")
            _item_started(thread_id, turn_id, "agentMessage", item_id, step)
            _item_completed(thread_id, turn_id, "agentMessage", item_id, step)
        elif kind == "reasoning":
            item_id = step.get("itemId") or _auto_item("reason")
            _item_started(thread_id, turn_id, "reasoning", item_id, step)
            _item_completed(thread_id, turn_id, "reasoning", item_id, step)
        elif kind == "command_completed":
            item_id = step.get("itemId") or _auto_item("cmddone")
            _item_started(thread_id, turn_id, "commandExecution", item_id, step)
            _item_completed(thread_id, turn_id, "commandExecution", item_id, step)
        elif kind == "file_completed":                       # sprint 17: a finished fileChange item with diffs
            item_id = step.get("itemId") or _auto_item("filedone")
            _item_completed(thread_id, turn_id, "fileChange", item_id, step)
        elif kind == "plan_update":                          # sprint 17: turn/plan/updated
            _send({"jsonrpc": "2.0", "method": "turn/plan/updated", "params": {
                "threadId": thread_id, "turnId": turn_id, "explanation": step.get("explanation"),
                "plan": step.get("plan", [])}})
        elif kind == "command_approval":
            _command_approval(thread_id, turn_id, step)
        elif kind == "file_change_approval":
            _file_change_approval(thread_id, turn_id, step)
        elif kind == "unknown_request":
            _unknown_request(thread_id, turn_id, step)
        elif kind == "error":
            _send({"jsonrpc": "2.0", "method": "error", "params": {
                "error": {"message": step.get("message", "")}, "threadId": thread_id, "turnId": turn_id,
                "willRetry": False}})
        elif kind == "crash":
            if step.get("stderr"):                       # sprint 18: what a real crash prints before it dies
                sys.stderr.write(step["stderr"] + "\n"); sys.stderr.flush()
            _RECORD_LOCK.acquire()
            try:
                with open(_RECORD_PATH, "w", encoding="utf-8") as f:
                    json.dump(_RECORD, f, indent=2, ensure_ascii=True)
            finally:
                _RECORD_LOCK.release()
            os._exit(int(step.get("exit_code", 1)))
        else:
            _send({
                "jsonrpc": "2.0",
                "method": "error",
                "params": {"error": {"message": "unknown scenario step: " + repr(kind)}, "threadId": thread_id,
                           "turnId": turn_id, "willRetry": False},
            })

    _send({"jsonrpc": "2.0", "method": "turn/completed",
           "params": {"threadId": thread_id, "turn": {"id": turn_id, "status": "completed"}}})


# --- main: reader thread + dispatcher ---------------------------------------

_INBOX = queue.Queue()


def _reader():
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            break
        try:
            msg = json.loads(line.decode("utf-8"))
        except Exception:
            continue
        _record_message(msg)
        if "method" in msg:
            _INBOX.put(msg)
        else:
            _handle_response(msg)
    _INBOX.put(None)


def main():
    reader = threading.Thread(target=_reader, daemon=True)
    reader.start()
    while True:
        msg = _INBOX.get()
        if msg is None:
            break
        method = msg.get("method")
        msg_id = msg.get("id")

        if method == "initialize":
            _send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"protocolVersion": "2024-11-05", "capabilities": {}},
            })
            continue

        if method == "initialized":
            continue

        if method == "thread/start":
            _CURRENT_CWD[0] = msg.get("params", {}).get("cwd")
            _send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"thread": {"id": _SCENARIO.get("thread_id", "thread-fake")}},
            })
            continue

        if method == "turn/start":
            _play_turn(msg, msg_id)
            continue

        if msg_id is not None:
            _send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": "method not found: " + str(method)},
            })


if __name__ == "__main__":
    main()
