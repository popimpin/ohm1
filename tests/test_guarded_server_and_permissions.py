"""Checks the server answering routine stops itself, auto rows, and the guarded freedom setting."""
import os
import tempfile
import unittest

from alnoe import permissions
from alnoe.confirm import build_card
from alnoe.server import AlnoeServer

PROJECT = os.path.join(tempfile.gettempdir(), "ohm1_s32_project")


def _card(readable, exact=None):
    return build_card(cli="Codex", why_stopped="Codex wants to run a command", exact_action=exact or readable,
                      readable_action=readable, target="this PC")


class TestGuardedServer(unittest.TestCase):
    def setUp(self):
        self.srv = AlnoeServer(host="127.0.0.1", port=0, project_dir=PROJECT)
        self.freedom = {"codex": "guarded", "claude": "changes"}
        self.srv.freedom_for = lambda agent: self.freedom.get(agent)

    def tearDown(self):
        self.srv.server_close()

    def _status(self, msg):
        return self.srv.broker.status(msg["card_id"])

    def test_routine_stop_is_approved_by_the_rule_not_a_person(self):
        msg = self.srv.post_approval_card("codex", _card("npm test"), action_kind="command")
        snap = self._status(msg)
        self.assertEqual(snap["status"], "approved")
        self.assertEqual(snap["via"], "rule")
        self.assertTrue(msg.get("auto"))
        # The bridge then consumes it exactly as it would a phone approval.
        self.assertEqual(self.srv.broker.consume(msg["card_id"], "npm test")["status"], "consumed")

    def test_regret_stop_waits_for_the_phone_with_reasons(self):
        msg = self.srv.post_approval_card("codex", _card("git push origin main"), action_kind="command")
        self.assertEqual(self._status(msg)["status"], "pending")
        self.assertFalse(msg.get("auto"))
        self.assertTrue(msg["card"].get("asks_because"))

    def test_other_freedom_levels_are_untouched(self):
        msg = self.srv.post_approval_card("claude", _card("npm test"), action_kind="command")
        self.assertEqual(self._status(msg)["status"], "pending")
        self.assertNotIn("asks_because", msg["card"])
        self.srv.freedom_for = None
        msg = self.srv.post_approval_card("codex", _card("npm test"), action_kind="command")
        self.assertEqual(self._status(msg)["status"], "pending")

    def test_snapshot_keeps_auto_rows_marked(self):
        self.srv.post_approval_card("codex", _card("npm test"), action_kind="command")
        with self.srv.lock:
            snap = self.srv.snapshot_locked()
        cards = [m for m in snap["messages"] if m.get("kind") == "approval_card"]
        self.assertTrue(cards[-1].get("auto"))
        self.assertEqual(cards[-1]["card_status"], "approved")

    def test_unknown_tool_kind_asks(self):
        msg = self.srv.post_approval_card("codex", _card("mcp__browser__click"), action_kind="tool")
        self.assertEqual(self._status(msg)["status"], "pending")


class TestGuardedPermissions(unittest.TestCase):
    def test_guarded_is_a_freedom_choice_with_plain_words(self):
        self.assertIn("guarded", permissions.FREEDOM_VALUES)
        self.assertIn("guarded", permissions.AGY_FREEDOM_VALUES)
        labels = {o["value"]: o["label"] for o in permissions._freedom_options()}
        self.assertEqual(labels["guarded"], "Free, except what you'd regret")

    def test_guarded_agents_stop_on_everything_so_the_rule_sees_it(self):
        params = permissions.codex_thread_params("guarded", "/p")
        self.assertEqual(params["approvalPolicy"], "untrusted")
        # Not the read-only fallback: routine edits must be able to happen once the rule says yes.
        self.assertEqual(params["sandbox"], "workspace-write")
        self.assertEqual(permissions.agy_mode("guarded"), "default")

    def test_saved_guarded_choice_survives_a_reload(self):
        saved = permissions.from_saved({"permissions": {"agents": {"codex": "guarded", "claude": "guarded"},
                                                        "agy": {"use": "cli", "freedom": "guarded"}}}, windows=False)
        self.assertEqual(saved["agents"]["codex"], "guarded")
        self.assertEqual(saved["agents"]["claude"], "guarded")
        self.assertEqual(saved["agy"]["freedom"], "guarded")


if __name__ == "__main__":
    unittest.main()
