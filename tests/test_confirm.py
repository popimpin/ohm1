"""Checks confirmation cards require exact action and reason and render plain English."""
import unittest

from alnoe.confirm import build_card


class TestConfirmCard(unittest.TestCase):
    def test_valid_action_builds_plain_english_card(self) -> None:
        card = build_card(
            cli="claude",
            why_stopped="Claude wants to run git push to origin sprint-1.",
            exact_action="git push origin sprint-1",
            target="origin/sprint-1",
            recent_actions=["ran unit tests (4/4 ok)", "committed 53d2739"],
            risk="medium",
        )
        expected_keys = {"headline", "why_stopped", "exact_action", "target", "recent_actions", "risk"}
        self.assertEqual(set(card.keys()), expected_keys)
        self.assertIn("claude", card["headline"].lower())
        self.assertEqual(card["why_stopped"], "Claude wants to run git push to origin sprint-1.")
        self.assertEqual(card["exact_action"], "git push origin sprint-1")
        self.assertEqual(card["target"], "origin/sprint-1")
        self.assertEqual(len(card["recent_actions"]), 2)
        self.assertEqual(card["risk"], "medium")

    def test_negative_control_missing_why_stopped_refused(self) -> None:
        """Negative control: missing or blank why_stopped must raise ValueError."""
        with self.assertRaises(ValueError):
            build_card(
                cli="claude",
                why_stopped="   ",
                exact_action="rm -rf build/",
                target="build/",
            )

    def test_negative_control_missing_exact_action_refused(self) -> None:
        """Negative control: missing or blank exact_action must raise ValueError."""
        with self.assertRaises(ValueError):
            build_card(
                cli="codex",
                why_stopped="Codex paused for approval.",
                exact_action="",
                target="repo",
            )


if __name__ == "__main__":
    unittest.main()
