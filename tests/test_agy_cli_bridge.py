"""Checks the agy CLI bridge: setup, session resume, messaging, approvals and errors."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from alnoe import permissions
from alnoe.server import AlnoeServer

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "fake_agy_acp.py"


def _wait(pred, timeout=10.0, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out waiting for " + what)


# ---------------------------------------------------------------- A1 permissions


class TestAgyPermissions(unittest.TestCase):
    def test_fresh_install_leaves_agy_off(self):
        for win in (True, False):
            p = permissions.from_saved(None, windows=win)
            self.assertEqual(p["agy"], {"use": "off", "freedom": "changes"})

    def test_install_from_before_sprint_28_keeps_ide_on_windows(self):
        self.assertEqual(permissions.from_saved({"mode": "tailscale"}, windows=True)["agy"]["use"], "ide")
        self.assertEqual(permissions.from_saved({"mode": "tailscale"}, windows=False)["agy"]["use"], "off")

    def test_sprint_28_install_without_agy_key_keeps_todays_agy(self):
        saved = {"permissions": {"reach": "tailscale", "agents": {"codex": "changes", "claude": "changes"},
                                 "agent_messages": True, "phone_types_into_agy": True, "chosen": True}}
        self.assertEqual(permissions.from_saved(saved, windows=True)["agy"], {"use": "ide", "freedom": "changes"})
        self.assertEqual(permissions.from_saved(saved, windows=False)["agy"], {"use": "off", "freedom": "changes"})

    def test_saved_agy_block_is_validated_field_by_field(self):
        base = {"reach": "this_pc", "agents": {"codex": "everything", "claude": "everything"},
                "agent_messages": False, "phone_types_into_agy": False, "chosen": True}
        ok = dict(base, agy={"use": "cli", "freedom": "folder"})
        self.assertEqual(permissions.from_saved({"permissions": ok}, windows=False)["agy"],
                         {"use": "cli", "freedom": "folder"})
        bad = dict(base, agy={"use": "telepathy", "freedom": "everything"})
        self.assertEqual(permissions.from_saved({"permissions": bad}, windows=True)["agy"],
                         {"use": "off", "freedom": "changes"})
        wrong_type = dict(base, agy="cli")
        self.assertEqual(permissions.from_saved({"permissions": wrong_type}, windows=True)["agy"],
                         {"use": "off", "freedom": "changes"})

    def test_ide_is_off_when_not_on_windows(self):
        saved = {"permissions": {"reach": "this_pc", "agents": {"codex": "everything", "claude": "everything"},
                                 "agent_messages": False, "phone_types_into_agy": False, "chosen": True,
                                 "agy": {"use": "ide", "freedom": "changes"}}}
        self.assertEqual(permissions.from_saved(saved, windows=False)["agy"]["use"], "off")
        self.assertEqual(permissions.from_saved(saved, windows=True)["agy"]["use"], "ide")

    def test_sprint_28_shape_is_unchanged(self):
        self.assertEqual([s["key"] for s in permissions.describe()],
                         ["reach", "agents.codex", "agents.claude", "agent_messages", "phone_types_into_agy"])
        self.assertEqual(set(permissions.from_saved(None)["agents"]), {"codex", "claude"})

    def test_describe_agy_sections_and_rules(self):
        for win, uses in ((True, ["off", "cli", "ide"]), (False, ["off", "cli"])):
            sections = permissions.describe_agy(windows=win)
            self.assertEqual([s["key"] for s in sections], ["agy.use", "agy.freedom"])
            self.assertEqual([o["value"] for o in sections[0]["options"]], uses)
            self.assertEqual([o["value"] for o in sections[1]["options"]], ["changes", "folder", "guarded"])  # S32 appended
            for s in sections:
                self.assertEqual(s["options"][0]["value"], s["safest"], "safest option must be listed first")
                self.assertTrue(s["question"].strip())
                for o in s["options"]:
                    self.assertTrue(o["label"].strip())
                    self.assertLessEqual(len(o["line"]), 120, o["line"])
                    self.assertNotIn("\n", o["line"])

    def test_agy_mode_mapping(self):
        self.assertEqual(permissions.agy_mode("changes"), "default")
        self.assertEqual(permissions.agy_mode("folder"), "auto")
        self.assertEqual(permissions.agy_mode("everything"), "default")
        self.assertEqual(permissions.agy_mode(None), "default")

    def test_ask_agy_in_terminal(self):
        said = []
        self.assertEqual(permissions.ask_agy_in_terminal(ask=lambda _q: "", say=said.append, windows=True),
                         {"use": "off", "freedom": "changes"})
        self.assertTrue(any("agy" in s for s in said))
        answers = iter(["9", "x", "2", "2"])                 # two bad answers are asked again
        self.assertEqual(permissions.ask_agy_in_terminal(ask=lambda _q: next(answers), say=lambda _s: None,
                                                         windows=False),
                         {"use": "cli", "freedom": "folder"})

    def test_ide_cannot_be_picked_off_windows(self):
        answers = iter(["3", "1", "1"])                      # "3" does not exist off Windows -> asked again
        self.assertEqual(permissions.ask_agy_in_terminal(ask=lambda _q: next(answers), say=lambda _s: None,
                                                         windows=False),
                         {"use": "off", "freedom": "changes"})


# ---------------------------------------------------------------- A2 bridge


class _BridgeCase(unittest.TestCase):
    def setUp(self):
        self.srv = AlnoeServer(host="127.0.0.1", port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.root = Path(tempfile.mkdtemp(prefix="s30_"))
        self.bridges = []
        self.addCleanup(lambda: [b.stop() for b in self.bridges])

    def bridge(self, turns=None, freedom="changes", settings=None, start=True, timeout=5.0, **scenario):
        from alnoe.bridge.agy_acp import AgyAcpBridge
        n = len(self.bridges)
        sc, rec = self.root / f"s{n}.json", self.root / f"r{n}.json"
        sc.write_text(json.dumps(dict(scenario, turns=turns or [])), encoding="utf-8")
        ws = self.root / f"ws{n}"
        ws.mkdir(exist_ok=True)
        agy_settings = self.root / f"agy_settings{n}.json"
        if settings is not None:
            agy_settings.write_text(json.dumps(settings), encoding="utf-8")
        b = AgyAcpBridge(self.srv, cwd=str(ws), freedom=freedom,
                         command=[sys.executable, str(FIXTURE), str(sc), str(rec)],
                         session_path=self.root / "agy_session.json",
                         agy_settings_path=agy_settings, decision_timeout_s=timeout)
        self.bridges.append(b)
        if start:
            b.start()
        return b, ws, rec

    def msgs(self, kind=None):
        return [m for m in self.srv.stream.list_messages()
                if m.get("agent") == "agy" and (kind is None or m.get("kind") == kind)]

    def texts(self, kind):
        return [m.get("text") for m in self.msgs(kind)]

    def record(self, rec):
        return json.loads(rec.read_text(encoding="utf-8")) if rec.exists() else []

    def sent(self, rec, method):
        return [m for m in self.record(rec) if m.get("method") == method]

    def answers(self, rec):
        return [m for m in self.record(rec) if "method" not in m]

    def card(self):
        cards = self.msgs("approval_card")
        return cards[-1] if cards else None

    def finished(self, n=1):
        return lambda: self.texts("status").count("agy finished") >= n


class TestStartAndSession(_BridgeCase):
    def test_initialize_offers_no_file_system_or_terminal(self):
        b, _, rec = self.bridge()
        _wait(lambda: "agy is ready" in self.texts("status"), what="ready")
        init = self.sent(rec, "initialize")[0]["params"]
        self.assertEqual(init["clientCapabilities"]["fs"], {"readTextFile": False, "writeTextFile": False})
        self.assertIs(init["clientCapabilities"]["terminal"], False)
        self.assertEqual(b.status()["state"], "ready")

    def test_new_session_is_saved_and_mode_follows_freedom(self):
        _, ws, rec = self.bridge(freedom="folder", new_session_id="s-first")
        _wait(lambda: self.sent(rec, "session/set_mode"), what="set_mode")
        new = self.sent(rec, "session/new")[0]["params"]
        self.assertEqual(Path(new["cwd"]).resolve(), ws.resolve())
        self.assertEqual(self.sent(rec, "session/set_mode")[0]["params"], {"sessionId": "s-first", "modeId": "auto"})
        saved = json.loads((self.root / "agy_session.json").read_text(encoding="utf-8"))
        self.assertEqual(saved.get("sessionId"), "s-first")

    def test_restart_resumes_the_saved_session(self):
        (self.root / "agy_session.json").write_text(json.dumps({"sessionId": "s-old"}), encoding="utf-8")
        _, _, rec = self.bridge(known_sessions=["s-old"])
        _wait(lambda: self.sent(rec, "session/set_mode"), what="set_mode")
        self.assertEqual(self.sent(rec, "session/resume")[0]["params"]["sessionId"], "s-old")
        self.assertEqual(self.sent(rec, "session/new"), [], "a resumable session must not be replaced")
        self.assertEqual(self.sent(rec, "session/set_mode")[0]["params"]["modeId"], "default")

    def test_unknown_saved_session_falls_back_to_new(self):
        (self.root / "agy_session.json").write_text(json.dumps({"sessionId": "s-gone"}), encoding="utf-8")
        _, _, rec = self.bridge(new_session_id="s-fresh")
        _wait(lambda: self.sent(rec, "session/set_mode"), what="set_mode")
        self.assertTrue(self.sent(rec, "session/resume"))
        self.assertTrue(self.sent(rec, "session/new"))
        saved = json.loads((self.root / "agy_session.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["sessionId"], "s-fresh")

    def test_not_signed_in_says_how_and_sends_nothing(self):
        b, _, rec = self.bridge(auth_error=True)
        _wait(lambda: b.status()["state"] == "needs_login", what="needs_login")
        line = [t for t in self.texts("status") if "signed in" in t]
        self.assertTrue(line, self.texts("status"))
        b.send("hello")
        self.assertEqual(self.sent(rec, "session/prompt"), [])

    def test_always_proceed_setting_is_said_plainly(self):
        self.bridge(settings={"toolPermission": "always-proceed"})
        _wait(lambda: "agy is ready" in self.texts("status"), what="ready")
        self.assertTrue([t for t in self.texts("status") if "without asking" in t], self.texts("status"))

    def test_no_warning_when_agy_asks(self):
        self.bridge(settings={"toolPermission": "request-review"})
        _wait(lambda: "agy is ready" in self.texts("status"), what="ready")
        self.assertFalse([t for t in self.texts("status") if "without asking" in t])

    def test_never_edits_agys_settings_file(self):
        _, _, _ = self.bridge(settings={"toolPermission": "always-proceed"})
        _wait(lambda: "agy is ready" in self.texts("status"), what="ready")
        path = self.root / "agy_settings0.json"
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"toolPermission": "always-proceed"})


class TestTalking(_BridgeCase):
    def test_reply_chunks_become_one_bubble_and_thoughts_stay_hidden(self):
        b, _, rec = self.bridge([{"steps": [{"kind": "noise"}, {"kind": "thought", "text": "SECRET-PLAN"},
                                            {"kind": "chunk", "text": "Hello "}, {"kind": "chunk", "text": "from agy."}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("hi")
        _wait(self.finished(), what="finished")
        self.assertEqual(self.texts("say"), ["Hello from agy."])
        self.assertFalse(any("SECRET-PLAN" in str(m) for m in self.msgs()))
        prompt = self.sent(rec, "session/prompt")[0]["params"]
        self.assertEqual(prompt["prompt"], [{"type": "text", "text": "hi"}])

    def test_text_before_a_command_is_posted_before_its_result(self):
        b, _, _ = self.bridge([{"steps": [{"kind": "chunk", "text": "Running it now."},
                                          {"kind": "command", "id": "c1", "command": "echo hi", "output": "hi"},
                                          {"kind": "chunk", "text": "All done."}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("go")
        _wait(self.finished(), what="finished")
        order = [(m["kind"], m.get("text")) for m in self.msgs() if m["kind"] in ("say", "result")]
        self.assertEqual([k for k, _ in order], ["say", "result", "say"])
        self.assertEqual(order[0][1], "Running it now.")
        self.assertEqual(order[2][1], "All done.")

    def test_busy_queues_the_next_message(self):
        b, _, rec = self.bridge([{"steps": [{"kind": "command", "id": "c1", "command": "slow", "ask": True}]},
                                 {"steps": [{"kind": "chunk", "text": "second"}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("first")
        _wait(self.card, what="card")
        b.send("second please")
        self.assertTrue([t for t in self.texts("status") if "queued" in t])
        self.assertEqual(len(self.sent(rec, "session/prompt")), 1)
        self.srv.stream.decide_card(self.card()["id"], approved=False, broker=self.srv.broker)
        _wait(lambda: len(self.sent(rec, "session/prompt")) == 2, what="queued prompt sent")
        _wait(self.finished(2), what="second turn")
        self.assertIn("second", self.texts("say"))

    def test_empty_message_is_refused(self):
        b, _, _ = self.bridge()
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        with self.assertRaises(ValueError):
            b.send("   ")

    def test_prompt_error_is_shown_and_bridge_recovers(self):
        b, _, _ = self.bridge([{"steps": [{"kind": "prompt_error", "message": "quota exceeded"}]},
                               {"steps": [{"kind": "chunk", "text": "back"}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("one")
        _wait(lambda: any("quota exceeded" in t for t in self.texts("status")), what="error shown")
        _wait(lambda: b.status()["state"] == "ready", what="ready again")
        b.send("two")
        _wait(lambda: "back" in self.texts("say"), what="second reply")


class TestApprovals(_BridgeCase):
    def test_command_waits_for_the_card_and_approve_runs_it(self):
        b, ws, rec = self.bridge([{"steps": [{"kind": "command", "id": "c1", "command": "echo hello-ohm1",
                                              "ask": True, "output": "hello-ohm1", "write_file": "ran.txt"}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("run it")
        m = _wait(self.card, what="card")
        self.assertEqual(m["card"]["exact_action"], "echo hello-ohm1")
        self.assertFalse((ws / "ran.txt").exists(), "nothing runs before the yes")
        self.srv.stream.decide_card(m["id"], approved=True, broker=self.srv.broker)
        _wait(lambda: (ws / "ran.txt").exists(), what="ran after approve")
        _wait(lambda: self.msgs("result"), what="result")
        ans = self.answers(rec)[-1]
        self.assertEqual(ans["result"], {"outcome": {"outcome": "selected", "optionId": "allow"}})
        res = self.msgs("result")[-1]
        self.assertEqual(res["result"]["type"], "command")
        self.assertEqual(res["result"]["command"], "echo hello-ohm1")
        self.assertEqual(res["result"]["exit_code"], 0)
        self.assertEqual(res["result"]["full"], ["hello-ohm1"], "only the lines after 'Command output:'")
        self.assertTrue(res["text"].startswith("Ran: echo hello-ohm1"), res["text"])

    def test_deny_answers_reject_and_nothing_runs(self):
        b, ws, rec = self.bridge([{"steps": [{"kind": "command", "id": "c1", "command": "del everything",
                                              "ask": True, "write_file": "ran.txt"}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("go")
        m = _wait(self.card, what="card")
        self.srv.stream.decide_card(m["id"], approved=False, broker=self.srv.broker)
        _wait(self.finished(), what="finished")
        self.assertFalse((ws / "ran.txt").exists())
        self.assertEqual(self.answers(rec)[-1]["result"]["outcome"], {"outcome": "selected", "optionId": "deny"})
        self.assertTrue(self.msgs("result")[-1]["text"].startswith("Failed: del everything"))

    def test_no_reject_option_answers_cancelled(self):
        opts = [{"optionId": "ok", "name": "Allow", "kind": "allow_once"},
                {"optionId": "ok-forever", "name": "Always", "kind": "allow_always"}]
        b, _, rec = self.bridge([{"steps": [{"kind": "command", "id": "c1", "command": "x", "ask": True,
                                             "options": opts}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("go")
        m = _wait(self.card, what="card")
        self.srv.stream.decide_card(m["id"], approved=False, broker=self.srv.broker)
        _wait(lambda: self.answers(rec), what="answer")
        self.assertEqual(self.answers(rec)[-1]["result"]["outcome"], {"outcome": "cancelled"})

    def test_never_picks_always(self):
        opts = [{"optionId": "forever", "name": "Always allow", "kind": "allow_always"},
                {"optionId": "once", "name": "Allow", "kind": "allow_once"},
                {"optionId": "never", "name": "Always deny", "kind": "reject_always"},
                {"optionId": "no", "name": "Deny", "kind": "reject_once"}]
        b, _, rec = self.bridge([{"steps": [{"kind": "command", "id": "c1", "command": "a", "ask": True, "options": opts}]},
                                 {"steps": [{"kind": "command", "id": "c2", "command": "b", "ask": True, "options": opts}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("one")
        self.srv.stream.decide_card(_wait(self.card, what="card 1")["id"], approved=True, broker=self.srv.broker)
        _wait(self.finished(), what="turn 1")
        b.send("two")
        _wait(lambda: len(self.msgs("approval_card")) == 2, what="card 2")
        self.srv.stream.decide_card(self.card()["id"], approved=False, broker=self.srv.broker)
        _wait(self.finished(2), what="turn 2")
        picked = [a["result"]["outcome"].get("optionId") for a in self.answers(rec)]
        self.assertEqual(picked, ["once", "no"])

    def test_no_allow_once_option_is_refused_without_a_card(self):
        opts = [{"optionId": "forever", "name": "Always allow", "kind": "allow_always"},
                {"optionId": "no", "name": "Deny", "kind": "reject_once"}]
        b, _, rec = self.bridge([{"steps": [{"kind": "command", "id": "c1", "command": "a", "ask": True, "options": opts}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("go")
        _wait(self.finished(), what="finished")
        self.assertEqual(self.msgs("approval_card"), [])
        self.assertEqual(self.answers(rec)[-1]["result"]["outcome"].get("optionId"), "no")

    def test_card_that_times_out_answers_no(self):
        b, ws, rec = self.bridge([{"steps": [{"kind": "command", "id": "c1", "command": "late", "ask": True,
                                              "write_file": "ran.txt"}]}], timeout=0.5)
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("go")
        _wait(self.finished(), timeout=15, what="finished after timeout")
        self.assertFalse((ws / "ran.txt").exists())
        self.assertEqual(self.answers(rec)[-1]["result"]["outcome"].get("optionId"), "deny")

    def test_edit_and_other_asks_have_plain_cards(self):
        b, _, _ = self.bridge([{"steps": [{"kind": "ask_edit", "id": "e2", "path": "x.txt"},
                                          {"kind": "ask_other", "id": "o1", "name": "open_browser_url",
                                           "title": "Open https://example.com"}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("go")
        first = _wait(self.card, what="edit card")
        self.assertIn("x.txt", first["card"]["exact_action"])
        self.srv.stream.decide_card(first["id"], approved=False, broker=self.srv.broker)
        _wait(lambda: len(self.msgs("approval_card")) == 2, what="other card")
        second = self.card()
        self.assertEqual(second["card"]["exact_action"], "Open https://example.com")
        self.srv.stream.decide_card(second["id"], approved=False, broker=self.srv.broker)
        _wait(self.finished(), what="finished")

    def test_requests_ohm1_never_offered_are_refused(self):
        b, _, rec = self.bridge([{"steps": [{"kind": "unknown_request", "method": "fs/read_text_file"},
                                            {"kind": "unknown_request", "method": "terminal/create"},
                                            {"kind": "chunk", "text": "ok"}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("go")
        _wait(self.finished(), what="finished")
        errors = [a for a in self.answers(rec) if "error" in a]
        self.assertEqual(len(errors), 2)
        self.assertTrue(all(a["error"]["code"] == -32601 for a in errors))


class TestResults(_BridgeCase):
    def test_edit_without_asking_still_shows_what_changed(self):
        b, ws, _ = self.bridge([{"steps": [{"kind": "edit", "id": "e1", "name": "write_file", "path": "notes.txt",
                                            "slash_drive": True},
                                           {"kind": "edit", "id": "e3", "name": "replace_file_content",
                                            "path": "notes.txt"}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("go")
        _wait(self.finished(), what="finished")
        results = self.msgs("result")
        self.assertEqual([r["result"]["type"] for r in results], ["files", "files"])
        first, second = results[0]["result"]["files"][0], results[1]["result"]["files"][0]
        self.assertEqual(first["path"], "notes.txt", "agy's /C:/ path must be shown relative to the project")
        self.assertEqual(first["kind"], "add")
        self.assertEqual(second["kind"], "update")
        self.assertTrue(results[0]["text"].startswith("Added: notes.txt"))
        self.assertTrue(results[1]["text"].startswith("Changed: notes.txt"))

    def test_failed_command_shows_its_exit_code(self):
        b, _, _ = self.bridge([{"steps": [{"kind": "command", "id": "c1", "command": "git pull", "exit_code": 1,
                                           "output": "fatal: no remote"}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("go")
        _wait(self.finished(), what="finished")
        r = self.msgs("result")[-1]
        self.assertEqual(r["result"]["exit_code"], 1)
        self.assertTrue(r["text"].startswith("Failed: git pull"))
        self.assertIn("fatal: no remote", r["result"]["tail"])

    def test_each_tool_call_is_reported_once(self):
        b, _, _ = self.bridge([{"steps": [{"kind": "command", "id": "c1", "command": "echo a"},
                                          {"kind": "command", "id": "c2", "command": "echo b"}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("go")
        _wait(self.finished(), what="finished")
        self.assertEqual([r["result"]["command"] for r in self.msgs("result")], ["echo a", "echo b"])

    def test_secrets_in_agy_output_are_scrubbed(self):
        secret = "sk-ant-api03-" + "A" * 40
        b, _, _ = self.bridge([{"steps": [{"kind": "chunk", "text": "the key is " + secret},
                                          {"kind": "command", "id": "c1", "command": "echo " + secret,
                                           "output": secret}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("go")
        _wait(self.finished(), what="finished")
        self.assertNotIn(secret, json.dumps(self.msgs()))


class TestLifecycle(_BridgeCase):
    def test_crash_is_said_and_state_is_crashed(self):
        b, _, _ = self.bridge([{"steps": [{"kind": "chunk", "text": "x"}, {"kind": "crash", "exit_code": 3}]}])
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.send("go")
        _wait(lambda: b.status()["state"] == "crashed", what="crashed")
        self.assertTrue([t for t in self.texts("status") if "agy stopped" in t], self.texts("status"))

    def test_stop_is_idempotent(self):
        b, _, _ = self.bridge()
        _wait(lambda: b.status()["state"] == "ready", what="ready")
        b.stop()
        b.stop()
        self.assertEqual(b.status()["state"], "stopped")


class TestFindAgy(unittest.TestCase):
    def test_prefers_path_then_known_install_folder(self):
        from alnoe.bridge import agy_acp
        with mock.patch.object(agy_acp.shutil, "which", return_value="/usr/bin/agy"):
            self.assertEqual(agy_acp.find_agy(), "/usr/bin/agy")
        home = Path(tempfile.mkdtemp(prefix="s30_home_"))
        if os.name == "nt":
            exe = home / "agy" / "bin" / "agy.exe"
            env = {"LOCALAPPDATA": str(home)}
        else:
            exe = home / ".local" / "bin" / "agy"
            env = {"HOME": str(home)}
        exe.parent.mkdir(parents=True)
        exe.write_text("", encoding="utf-8")
        with mock.patch.object(agy_acp.shutil, "which", return_value=None), mock.patch.dict(os.environ, env):
            self.assertEqual(Path(agy_acp.find_agy()).resolve(), exe.resolve())
        exe.unlink()
        with mock.patch.object(agy_acp.shutil, "which", return_value=None), mock.patch.dict(os.environ, env):
            self.assertIsNone(agy_acp.find_agy())


# ---------------------------------------------------------------- A3 app controller


class TestController(unittest.TestCase):
    def _controller(self, state: Path):
        from alnoe.app_core import AppController
        c = AppController(state, port=0, tailscale_lookup=lambda: "127.0.0.1",
                          agy_brain_dir=Path(tempfile.mkdtemp(prefix="s30_brain_")))
        self.addCleanup(c.stop)
        return c

    def _state(self, agy, project=True):
        state = Path(tempfile.mkdtemp(prefix="s30_state_"))
        settings = {"mode": "local",
                    "permissions": {"reach": "this_pc", "agents": {"codex": "everything", "claude": "everything"},
                                    "agent_messages": False, "phone_types_into_agy": False, "chosen": True,
                                    "agy": agy}}
        if project:
            settings["project_dir"] = str(Path(tempfile.mkdtemp(prefix="s30_proj_")))
        (state / "app.json").write_text(json.dumps(settings), encoding="utf-8")
        return state

    def _fakes(self):
        seen = {"acp": [], "ide": []}

        class Fake:
            def __init__(self, server, *a, **kw):
                self.kw = kw
                seen[self.which].append(kw)

            def start(self):
                return {}

            def stop(self):
                return {}

            def send(self, text):
                return {}

        class FakeAcp(Fake):
            which = "acp"

        class FakeIde(Fake):
            which = "ide"

        class FakeCodex(Fake):
            which = "acp"

            def __init__(self, server, *a, **kw):
                pass

        return seen, FakeAcp, FakeIde, FakeCodex

    def _start(self, state, found="agy-path"):
        import alnoe.app_core as core
        import alnoe.bridge.agy_acp as acp
        import alnoe.bridge.codex_appserver as cx
        seen, FakeAcp, FakeIde, FakeCodex = self._fakes()
        with mock.patch.object(acp, "AgyAcpBridge", FakeAcp), mock.patch.object(acp, "find_agy", return_value=found), \
                mock.patch.object(core, "AgyBridge", FakeIde), mock.patch.object(cx, "CodexBridge", FakeCodex):
            c = self._controller(state)
            c.start()
        return c, seen

    def test_cli_starts_the_acp_bridge_with_the_freedom(self):
        state = self._state({"use": "cli", "freedom": "folder"})
        c, seen = self._start(state)
        self.assertEqual(len(seen["acp"]), 1)
        self.assertEqual(seen["ide"], [])
        kw = seen["acp"][0]
        self.assertEqual(kw.get("freedom"), "folder")
        self.assertEqual(Path(kw["session_path"]).parent.resolve(), state.resolve())

    def test_off_starts_no_agy_bridge(self):
        _, seen = self._start(self._state({"use": "off", "freedom": "changes"}))
        self.assertEqual(seen, {"acp": [], "ide": []})

    @unittest.skipUnless(os.name == "nt", "the IDE bridge exists only on Windows")
    def test_ide_still_starts_the_watch_bridge(self):
        _, seen = self._start(self._state({"use": "ide", "freedom": "changes"}))
        self.assertEqual(len(seen["ide"]), 1)
        self.assertEqual(seen["acp"], [])

    def test_cli_without_agy_installed_says_so(self):
        c, seen = self._start(self._state({"use": "cli", "freedom": "changes"}), found=None)
        self.assertEqual(seen["acp"], [])
        lines = [m.get("text") for m in c._server.stream.list_messages() if m.get("agent") == "agy"]
        self.assertTrue([t for t in lines if t and "not found" in t], lines)

    def test_cli_without_a_project_folder_says_so(self):
        c, seen = self._start(self._state({"use": "cli", "freedom": "changes"}, project=False))
        self.assertEqual(seen["acp"], [])
        lines = [m.get("text") for m in c._server.stream.list_messages() if m.get("agent") == "agy"]
        self.assertTrue([t for t in lines if t and "project folder" in t], lines)

    def test_set_permissions_without_agy_keeps_the_agy_choice(self):
        state = self._state({"use": "cli", "freedom": "folder"})
        c = self._controller(state)
        c.set_permissions({"reach": "this_pc", "agents": {"codex": "changes", "claude": "changes"},
                           "agent_messages": False, "phone_types_into_agy": False})
        self.assertEqual(c.permissions()["agy"], {"use": "cli", "freedom": "folder"})
        c.set_permissions({"reach": "this_pc", "agents": {"codex": "changes", "claude": "changes"},
                           "agent_messages": False, "phone_types_into_agy": False,
                           "agy": {"use": "off", "freedom": "changes"}})
        saved = json.loads((state / "app.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["permissions"]["agy"], {"use": "off", "freedom": "changes"})


if __name__ == "__main__":
    unittest.main()
