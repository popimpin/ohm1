"""Checks agent registry cues, reply routing safeguards, target suggestion, and approval resolution."""
import unittest

from alnoe.approve import ApprovalBroker
from alnoe.confirm import build_card
from alnoe.workspace.stream import (
    AmbiguousReplyError,
    IdentityError,
    WorkspaceStream,
    contrast_ratio,
    load_agents,
)


class TestWorkspaceStream(unittest.TestCase):
    def test_agents_registry_has_accessible_colours_and_second_cue(self) -> None:
        agents = load_agents()
        self.assertGreaterEqual(len(agents), 4)
        bg = "#0B0E14"
        day_bg = "#F7F8FA"
        seen_colours = set()
        seen_day_colours = set()
        seen_badges = set()
        for aid, info in agents.items():
            self.assertIn("colour", info)
            self.assertIn("daylight_colour", info)
            self.assertIn("badge", info)
            self.assertGreaterEqual(contrast_ratio(info["colour"], bg), 4.5, f"Low dark contrast for {aid}: {info}")
            self.assertGreaterEqual(contrast_ratio(info["daylight_colour"], day_bg), 7.0, f"Low daylight contrast for {aid}: {info}")
            seen_colours.add(info["colour"].upper())
            seen_day_colours.add(info["daylight_colour"].upper())
            seen_badges.add(info["badge"])
        self.assertEqual(len(seen_colours), len(agents), "Agent colours must be distinct")
        self.assertEqual(len(seen_day_colours), len(agents), "Daylight agent colours must be distinct")
        self.assertEqual(len(seen_badges), len(agents), "Agent badges (second cue) must be distinct")

    def test_ordered_stream_and_explicit_or_reply_to_routing(self) -> None:
        now = [1000.0]
        ws = WorkspaceStream(clock=lambda: now[0])
        m1 = ws.post_agent("claude", kind="ask", text="Should I run the unit tests?", sender="claude")
        now[0] += 1.0
        m2 = ws.post_agent("codex", kind="say", text="Indexed 12 files.", sender="codex")

        self.assertEqual(m1["colour"], load_agents()["claude"]["colour"])
        self.assertEqual(m2["colour"], load_agents()["codex"]["colour"])

        # Reply by reply_to resolves unambiguously to claude
        r1 = ws.reply("Yes, run them.", reply_to=m1["id"])
        self.assertEqual(r1["target_agent"], "claude")
        self.assertEqual(r1["reply_to"], m1["id"])

        # Reply by explicit target_agent resolves unambiguously to codex
        r2 = ws.reply("Check tests next.", target_agent="codex")
        self.assertEqual(r2["target_agent"], "codex")

        stream = ws.list_messages()
        self.assertEqual([m["id"] for m in stream], [m1["id"], m2["id"], r1["id"], r2["id"]])

    def test_negative_control_agent_cannot_spoof_identity_or_colour(self) -> None:
        """Negative control: an agent cannot post as another agent or supply a custom colour."""
        ws = WorkspaceStream()
        with self.assertRaises(IdentityError):
            ws.post_agent("claude", kind="say", text="hi", sender="codex")
        with self.assertRaises(IdentityError):
            ws.post_agent("unknown_bot", kind="say", text="hi", sender="unknown_bot")
        with self.assertRaises(IdentityError):
            ws.post_agent("claude", kind="say", text="hi", sender="claude", colour="#FF0000")

    def test_negative_control_bare_reply_without_target_refused(self) -> None:
        """Negative control: a bare reply with no resolvable target is refused, never guessed."""
        ws = WorkspaceStream()
        ws.post_agent("claude", kind="ask", text="Approve push?", sender="claude")
        with self.assertRaises(AmbiguousReplyError):
            ws.reply("go ahead")

    def test_negative_control_two_agents_asking_bare_reply_refused(self) -> None:
        """Negative control: with 2+ agents asking at once, a bare reply is refused."""
        ws = WorkspaceStream()
        m1 = ws.post_agent("claude", kind="ask", text="Run tests?", sender="claude")
        m2 = ws.post_agent("agy", kind="ask", text="Update docs?", sender="agy")
        with self.assertRaises(AmbiguousReplyError):
            ws.reply("yes")
        # Targeting one explicitly succeeds
        r = ws.reply("yes", reply_to=m2["id"])
        self.assertEqual(r["target_agent"], "agy")
        self.assertNotEqual(r["reply_to"], m1["id"])

    def test_negative_control_mismatched_reply_to_and_target_agent_refused(self) -> None:
        """Negative control: reply_to agent disagreeing with target_agent must raise AmbiguousReplyError."""
        ws = WorkspaceStream()
        m_agy = ws.post_agent("agy", kind="ask", text="Which branch?", sender="agy")
        with self.assertRaises(AmbiguousReplyError):
            ws.reply("ok", reply_to=m_agy["id"], target_agent="codex")
        with self.assertRaises(AmbiguousReplyError):
            ws.reply("@codex ok", reply_to=m_agy["id"])

    def test_suggest_target_nothing_open_returns_none(self) -> None:
        ws = WorkspaceStream()
        ws.post_agent("claude", kind="say", text="Tests passed.", sender="claude")
        self.assertIsNone(ws.suggest_target())

    def test_suggest_target_one_ask_prelocks_and_two_asks_auto_advance(self) -> None:
        now = [1000.0]
        ws = WorkspaceStream(clock=lambda: now[0])
        ws.post_agent("agy", kind="ask", text="Which branch?", sender="agy")
        self.assertEqual(ws.suggest_target(), "agy")

        now[0] += 1.0
        ws.post_agent("codex", kind="ask", text="Run lint?", sender="codex")
        # 2 asks -> oldest unanswered first
        self.assertEqual(ws.suggest_target(), "agy")
        self.assertEqual([q["agent"] for q in ws.waiting_queue()], ["agy", "codex"])

        # Answer agy using shown_target -> auto-advances to codex
        ws.reply("sprint-9", target_agent="agy", shown_target="agy")
        self.assertEqual(ws.suggest_target(), "codex")
        self.assertEqual([q["agent"] for q in ws.waiting_queue()], ["codex"])

        # Answer codex -> queue empty -> None
        ws.reply("yes", target_agent="codex", shown_target="codex")
        self.assertIsNone(ws.suggest_target())
        self.assertEqual(ws.waiting_queue(), [])

    def test_suggest_target_leading_name_prefix_overrides_open_ask(self) -> None:
        ws = WorkspaceStream()
        ws.post_agent("agy", kind="ask", text="Which branch?", sender="agy")
        self.assertEqual(ws.suggest_target("Codex, check status"), "codex")
        self.assertEqual(ws.suggest_target("claude: hold on"), "claude")

    def test_negative_control_unknown_leading_name_refused_not_rerouted(self) -> None:
        """Negative control: explicit @unknown is refused; plain words like Ok:/Main, go to waiting agent."""
        ws = WorkspaceStream()
        ws.post_agent("agy", kind="ask", text="Which branch?", sender="agy")
        # Plain words with : or , are NOT unknown agents — they route to the waiting agent
        self.assertEqual(ws.suggest_target("Ok: main"), "agy")
        self.assertEqual(ws.suggest_target("Main, then rebase"), "agy")
        # Explicit @unknown is still refused, not rerouted
        with self.assertRaises(AmbiguousReplyError):
            ws.suggest_target("@mallory run")
        with self.assertRaises(AmbiguousReplyError):
            ws.reply("@mallory run")

    def test_negative_control_target_changed_between_show_and_send_refused(self) -> None:
        """Negative control: if shown_target disagrees with resolved target, reply() refuses."""
        ws = WorkspaceStream()
        ws.post_agent("agy", kind="ask", text="Which branch?", sender="agy")
        with self.assertRaises(AmbiguousReplyError):
            ws.reply("Codex, run tests", shown_target="agy")
        with self.assertRaises(AmbiguousReplyError):
            ws.reply("ok", target_agent="codex", shown_target="agy")

    def test_approval_card_message_resolves_through_broker_decide(self) -> None:
        broker = ApprovalBroker()
        ws = WorkspaceStream()
        card = build_card(
            cli="codex",
            why_stopped="Codex wants to commit changes.",
            exact_action="git commit -m wip",
            target="sprint-6",
        )
        msg = ws.post_approval_card("codex", card, broker=broker, sender="codex")
        self.assertEqual(msg["kind"], "approval_card")
        card_id = msg["card_id"]
        self.assertEqual(broker.status(card_id)["status"], "pending")

        # Phone resolves the card through ApprovalBroker.decide()
        dec = ws.decide_card(msg["id"], approved=True, broker=broker, via="phone")
        self.assertEqual(dec["decision"]["status"], "approved")
        self.assertEqual(broker.status(card_id)["status"], "approved")
        self.assertEqual(ws.list_messages()[-1]["kind"], "status")


if __name__ == "__main__":
    unittest.main()
