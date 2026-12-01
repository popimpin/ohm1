"""Checks single-use approval card issue, decide, consume, and refusal cases."""
import unittest

from alnoe.approve import ApprovalBroker, ApprovalError
from alnoe.confirm import build_card


class TestApprovalBroker(unittest.TestCase):
    def _sample_card(self, action: str = "git push origin sprint-1") -> dict:
        return build_card(
            cli="claude",
            why_stopped="Claude wants to push sprint-1.",
            exact_action=action,
            target="origin/sprint-1",
        )

    def test_issue_decide_consume_single_use_lifecycle(self) -> None:
        now = [1000.0]
        broker = ApprovalBroker(ttl_seconds=900.0, clock=lambda: now[0])
        card = self._sample_card()
        card_id = broker.issue(card)
        self.assertEqual(broker.status(card_id)["status"], "pending")

        # External person decision approves it
        dec = broker.decide(card_id, approved=True, via="phone")
        self.assertEqual(dec["status"], "approved")

        # First consume succeeds
        broker.consume(card_id, "git push origin sprint-1")
        self.assertEqual(broker.status(card_id)["status"], "consumed")

        # Negative control: second consume of same card_id is refused
        with self.assertRaises(ApprovalError):
            broker.consume(card_id, "git push origin sprint-1")

    def test_negative_control_fabricated_card_id_refused(self) -> None:
        """Negative control: an approval id made up by the caller must be refused."""
        broker = ApprovalBroker()
        with self.assertRaises(ApprovalError):
            broker.consume("card_made_up_by_agent", "git push origin sprint-1")

    def test_negative_control_pending_or_declined_refused(self) -> None:
        """Negative control: pending and declined cards must be refused on consume."""
        broker = ApprovalBroker()
        cid_pending = broker.issue(self._sample_card("git commit -m test"))
        with self.assertRaises(ApprovalError):
            broker.consume(cid_pending, "git commit -m test")

        cid_declined = broker.issue(self._sample_card("rm -rf build"))
        broker.decide(cid_declined, approved=False, via="phone")
        with self.assertRaises(ApprovalError):
            broker.consume(cid_declined, "rm -rf build")

    def test_negative_control_action_mismatch_refused(self) -> None:
        """Negative control: approving action A cannot be used to consume action B."""
        broker = ApprovalBroker()
        cid = broker.issue(self._sample_card("git status"))
        broker.decide(cid, approved=True, via="keyboard")
        with self.assertRaises(ApprovalError):
            broker.consume(cid, "rm -rf /")

    def test_negative_control_expired_card_refused(self) -> None:
        """Negative control: an expired approval card cannot be consumed."""
        now = [1000.0]
        broker = ApprovalBroker(ttl_seconds=60.0, clock=lambda: now[0])
        cid = broker.issue(self._sample_card())
        broker.decide(cid, approved=True, via="phone")
        now[0] = 1061.0
        with self.assertRaises(ApprovalError):
            broker.consume(cid, "git push origin sprint-1")


if __name__ == "__main__":
    unittest.main()
