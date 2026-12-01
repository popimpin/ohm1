"""Checks install permission choices, Codex freedom policy, and agent messaging gates."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from alnoe import permissions
from alnoe.agent_door import AgentDoor
from alnoe.server import AlnoeServer

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "fake_codex_appserver.py"

SAFEST = {
    "reach": "this_pc",
    "agents": {"codex": "everything", "claude": "everything"},
    "agent_messages": False,
    "phone_types_into_agy": False,
}
TODAY = {
    "reach": "tailscale",
    "agents": {"codex": "changes", "claude": "changes"},
    "agent_messages": True,
    "phone_types_into_agy": True,
}


def _wait(pred, timeout=10.0, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out waiting for " + what)


def _strip(p: dict) -> dict:
    return {k: p[k] for k in ("reach", "agents", "agent_messages", "phone_types_into_agy")}


class TestPermissionModel(unittest.TestCase):
    def test_fresh_install_is_safest_and_not_chosen(self):
        p = permissions.from_saved(None)
        self.assertEqual(_strip(p), SAFEST)
        self.assertIs(p["chosen"], False)

    def test_existing_install_without_permissions_keeps_todays_behaviour(self):
        p = permissions.from_saved({"project_dir": "C:\\x", "mode": "tailscale"})
        self.assertEqual(_strip(p), TODAY)
        self.assertIs(p["chosen"], True)

    def test_existing_local_mode_maps_to_this_pc(self):
        p = permissions.from_saved({"mode": "local"})
        self.assertEqual(p["reach"], "this_pc")
        self.assertIs(p["chosen"], True)

    def test_saved_choices_are_kept(self):
        chosen = {"reach": "tailscale", "agents": {"codex": "folder", "claude": "changes"},
                  "agent_messages": True, "phone_types_into_agy": False}
        p = permissions.from_saved({"mode": "tailscale", "permissions": dict(chosen, chosen=True)})
        self.assertEqual(_strip(p), chosen)
        self.assertIs(p["chosen"], True)

    def test_unknown_or_broken_values_fall_back_to_safest_per_field(self):
        p = permissions.from_saved({"permissions": {"reach": "internet", "agents": {"codex": "root", "claude": 7},
                                                    "agent_messages": "yes", "phone_types_into_agy": None,
                                                    "chosen": True}})
        self.assertEqual(_strip(p), SAFEST)

    def test_every_option_has_one_plain_line(self):
        sections = permissions.describe()
        self.assertEqual([s["key"] for s in sections],
                         ["reach", "agents.codex", "agents.claude", "agent_messages", "phone_types_into_agy"])
        for s in sections:
            self.assertTrue(s["question"].strip(), s)
            self.assertGreaterEqual(len(s["options"]), 2, s)
            self.assertEqual(s["options"][0]["value"], s["safest"], f"safest option must be listed first: {s}")
            for o in s["options"]:
                self.assertTrue(o["label"].strip(), o)
                line = o["line"]
                self.assertTrue(line.strip(), o)
                self.assertLessEqual(len(line), 120, o)
                self.assertNotIn("\n", line, o)

    def test_codex_thread_params_per_freedom(self):
        def core(freedom):   # sandbox keys only; the Git-panel note (11/30) is tested in test_codex_git_panel_note
            params = permissions.codex_thread_params(freedom, "C:\\p")
            return {k: params[k] for k in ("cwd", "approvalPolicy", "sandbox")}
        self.assertEqual(core("everything"),
                         {"cwd": "C:\\p", "approvalPolicy": "untrusted", "sandbox": "read-only"})
        self.assertEqual(core("changes"),
                         {"cwd": "C:\\p", "approvalPolicy": "untrusted", "sandbox": "workspace-write"})
        self.assertEqual(core("folder"),
                         {"cwd": "C:\\p", "approvalPolicy": "never", "sandbox": "workspace-write"})
        self.assertEqual(permissions.codex_thread_params("bogus", "C:\\p"),
                         permissions.codex_thread_params("everything", "C:\\p"))


class TestTerminalSetup(unittest.TestCase):
    def test_enter_on_every_question_gives_safest_and_counts_as_chosen(self):
        said = []
        p = permissions.ask_in_terminal(ask=lambda _q: "", say=said.append)
        self.assertEqual(_strip(p), SAFEST)
        self.assertIs(p["chosen"], True)
        self.assertTrue(said, "setup must print the questions and their one-line meanings")

    def test_numbers_pick_options_in_listed_order(self):
        # reach=2 (tailscale), codex=3 (folder), claude=2 (changes), messages=2 (on), typing=1 (off)
        answers = iter(["2", "3", "2", "2", "1"])
        p = permissions.ask_in_terminal(ask=lambda _q: next(answers), say=lambda _s: None)
        self.assertEqual(_strip(p), {"reach": "tailscale", "agents": {"codex": "folder", "claude": "changes"},
                                     "agent_messages": True, "phone_types_into_agy": False})

    def test_bad_answer_is_asked_again(self):
        answers = iter(["9", "x", "2", "", "", "", ""])
        p = permissions.ask_in_terminal(ask=lambda _q: next(answers), say=lambda _s: None)
        self.assertEqual(p["reach"], "tailscale")


class TestAppController(unittest.TestCase):
    def _controller(self, state: Path, lookup):
        from alnoe.app_core import AppController
        c = AppController(state, port=0, tailscale_lookup=lookup)
        self.addCleanup(c.stop)
        return c

    def test_fresh_install_binds_this_pc_even_with_tailscale_available(self):
        state = Path(tempfile.mkdtemp(prefix="s28_fresh_"))
        lookup = mock.Mock(return_value="127.0.0.1")
        c = self._controller(state, lookup)
        self.assertIs(c.permissions()["chosen"], False)
        c.start()
        lookup.assert_not_called()
        self.assertEqual(c._host, "127.0.0.1")

    def test_existing_tailscale_install_still_uses_tailscale(self):
        state = Path(tempfile.mkdtemp(prefix="s28_existing_"))
        (state / "app.json").write_text(json.dumps({"mode": "tailscale"}), encoding="utf-8")
        lookup = mock.Mock(return_value="127.0.0.1")
        c = self._controller(state, lookup)
        c.start()
        lookup.assert_called()

    def test_set_permissions_saves_and_survives_restart(self):
        state = Path(tempfile.mkdtemp(prefix="s28_save_"))
        c = self._controller(state, lambda: "127.0.0.1")
        c.set_permissions({"reach": "tailscale", "agents": {"codex": "folder", "claude": "changes"},
                           "agent_messages": True, "phone_types_into_agy": False})
        saved = json.loads((state / "app.json").read_text(encoding="utf-8"))
        self.assertIs(saved["permissions"]["chosen"], True)
        self.assertEqual(saved["mode"], "tailscale", "reach and the old 'mode' setting must agree")
        c2 = self._controller(state, lambda: "127.0.0.1")
        self.assertEqual(c2.permissions()["agents"]["codex"], "folder")

    def test_codex_gets_the_chosen_freedom(self):
        state = Path(tempfile.mkdtemp(prefix="s28_codex_"))
        proj = Path(tempfile.mkdtemp(prefix="s28_proj_"))
        (state / "app.json").write_text(json.dumps({
            "mode": "local", "project_dir": str(proj),
            "permissions": {"reach": "this_pc", "agents": {"codex": "folder", "claude": "everything"},
                            "agent_messages": False, "phone_types_into_agy": False, "chosen": True},
        }), encoding="utf-8")
        seen = {}

        class FakeCodex:
            def __init__(self, server, **kw):
                seen.update(kw)

            def start(self):
                pass

            def stop(self):
                pass

            def send(self, text):
                pass

        import alnoe.bridge.codex_appserver as cx
        with mock.patch.object(cx, "CodexBridge", FakeCodex):
            c = self._controller(state, lambda: "127.0.0.1")
            c.start()
        self.assertEqual(seen.get("freedom"), "folder")


class TestCodexBridgeFreedom(unittest.TestCase):
    def test_thread_start_carries_the_freedom(self):
        from alnoe.bridge.codex_appserver import CodexBridge
        srv = AlnoeServer(host="127.0.0.1", port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        root = Path(tempfile.mkdtemp(prefix="s28_cx_"))
        ws = root / "ws"
        ws.mkdir()
        sc, rec = root / "s.json", root / "r.json"
        sc.write_text(json.dumps({"thread_id": "t", "turns": []}), encoding="utf-8")
        b = CodexBridge(srv, cwd=str(ws), command=[sys.executable, str(FIXTURE), str(sc), str(rec)],
                        freedom="everything")
        self.addCleanup(b.stop)
        b.start()
        recs = _wait(lambda: rec.exists() and [m for m in json.loads(rec.read_text(encoding="utf-8"))
                                               if m.get("method") == "thread/start"], what="thread/start")
        params = recs[0]["params"]
        self.assertEqual(params["approvalPolicy"], "untrusted")
        self.assertEqual(params["sandbox"], "read-only")


def _door_req(door, method, path, token, body=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{door.port}{path}", method=method,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        data=None if body is None else json.dumps(body).encode("utf-8"))
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


class TestDoorPolicy(unittest.TestCase):
    def _door(self, policy):
        self.srv = AlnoeServer(host="127.0.0.1", port=0, project_dir="C:\\proj")
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        state = Path(tempfile.mkdtemp(prefix="s28_door_"))
        door = AgentDoor(self.srv, state, port=0, policy=lambda: policy)
        door.start()
        self.addCleanup(door.stop)
        token = (state / "agent_token").read_text(encoding="utf-8").strip()
        return door, token

    def test_policy_route_tells_an_agent_its_freedom(self):
        pol = dict(SAFEST, agents={"codex": "everything", "claude": "folder"}, chosen=True)
        door, token = self._door(pol)
        status, body = _door_req(door, "GET", "/agent/policy?agent=claude", token)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["freedom"], "folder")
        self.assertEqual(body["project_dir"], "C:\\proj")
        self.assertIs(body["agent_messages"], False)

    def test_policy_route_needs_the_token(self):
        door, _token = self._door(dict(SAFEST, chosen=True))
        status, _ = _door_req(door, "GET", "/agent/policy?agent=claude", "wrong-token")
        self.assertEqual(status, 401)

    def test_agent_to_agent_message_refused_when_off(self):
        door, token = self._door(dict(SAFEST, chosen=True))
        status, body = _door_req(door, "POST", "/agent/say", token, {"agent": "claude", "to": "codex", "text": "hi"})
        self.assertEqual(status, 403, body)
        self.assertEqual(body.get("error"), "agent_messages_off")

    def test_message_to_the_phone_and_cards_still_work_when_off(self):
        door, token = self._door(dict(SAFEST, chosen=True))
        status, body = _door_req(door, "POST", "/agent/say", token, {"agent": "claude", "text": "done"})
        self.assertEqual(status, 200, body)
        status, body = _door_req(door, "POST", "/agent/card", token,
                                 {"agent": "claude", "tool": "Bash", "readable_action": "git status",
                                  "exact_action": "git status"})
        self.assertEqual(status, 200, body)

    def test_agent_to_agent_message_allowed_when_on(self):
        door, token = self._door(dict(TODAY, chosen=True))
        status, body = _door_req(door, "POST", "/agent/say", token, {"agent": "claude", "to": "codex", "text": "hi"})
        self.assertEqual(status, 200, body)


class TestAgyTyping(unittest.TestCase):
    def _bridge(self, allow):
        from alnoe.bridge.agy import AgyBridge
        srv = AlnoeServer(host="127.0.0.1", port=0)
        self.addCleanup(srv.server_close)
        typed = []
        b = AgyBridge(srv, Path(tempfile.mkdtemp(prefix="s28_agy_")), injector=typed.append, allow_typing=allow)
        return b, typed

    def test_typing_off_never_reaches_the_window(self):
        b, typed = self._bridge(False)
        with self.assertRaises(PermissionError) as cm:
            b.send("rm -rf build")
        self.assertEqual(typed, [])
        self.assertIn("Settings", str(cm.exception))

    def test_typing_on_reaches_the_window(self):
        b, typed = self._bridge(True)
        b.send("git status")
        self.assertEqual(typed, ["git status"])


if __name__ == "__main__":
    unittest.main()
