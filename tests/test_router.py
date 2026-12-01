"""Checks agent routing hierarchy, thresholds, holdout accuracy, and approval limits."""
import json
import tempfile
import unittest
from pathlib import Path

from alnoe.approve import ApprovalBroker
from alnoe.confirm import build_card
from alnoe.workspace.router import fold_corrections, record_correction, route
from alnoe.workspace.stream import WorkspaceStream, load_agents

HOLDOUT_40 = [
    # 10 agy (bulk_build)
    ("agy", "sweep all files across the repo and rename the header"),
    ("agy", "bulk migrate every markdown doc in docs folder"),
    ("agy", "generate 20 scaffold templates in one batch"),
    ("agy", "crawl all modules and build an inventory table"),
    ("agy", "convert every png asset across directories"),
    ("agy", "fan out across all surfaces and update manifest"),
    ("agy", "batch rename 30 test fixtures across folders"),
    ("agy", "audit every file in tools for dead imports"),
    ("agy", "bulk export all component schemas to json"),
    ("agy", "apply the header update to many files at once"),
    # 10 codex (code_edit)
    ("codex", "fix the failing unit test in test_approval_card_lifecycle.py"),
    ("codex", "refactor the parser function to handle empty strings"),
    ("codex", "add a timeout check to the python helper"),
    ("codex", "patch the off-by-one bug in the loop"),
    ("codex", "write pytest assertions for the new endpoint"),
    ("codex", "debug why the traceback occurs on Windows"),
    ("codex", "implement input validation in session.py"),
    ("codex", "fix lint warnings and type annotations in detect.py"),
    ("codex", "update the regex in classify.py to catch flags"),
    ("codex", "write a unit test for the qr expiry edge case"),
    # 10 claude (judgement)
    ("claude", "is this architecture right for standalone tier 1"),
    ("claude", "review our security model and find any blind spots"),
    ("claude", "plan the rollout milestones for next week"),
    ("claude", "should we split this module or keep it together"),
    ("claude", "critique the trade-offs between these two designs"),
    ("claude", "evaluate whether this gate actually blocks bad input"),
    ("claude", "what is the risk of merging sprint-9 into main today"),
    ("claude", "compare option A and option B and recommend one"),
    ("claude", "judge if this spec covers all edge cases"),
    ("claude", "help me decide the priority order for the backlog"),
    # 10 ollama (local_quick)
    ("ollama", "quick offline summary of what a sha256 digest is"),
    ("ollama", "keep this private and offline: explain git rebase"),
    ("ollama", "quick local lookup: python dict get default syntax"),
    ("ollama", "offline note: summarize these three bullet points"),
    ("ollama", "no cloud call: what does chmod 755 mean"),
    ("ollama", "quick private check: format this json snippet"),
    ("ollama", "local draft: rewrite this one sentence concisely"),
    ("ollama", "offline quick question: difference between list and tuple"),
    ("ollama", "stay local and private: explain http 401 vs 403"),
    ("ollama", "quick local helper: convert 600 seconds to minutes"),
]

PATTERN_20 = [
    # 5 agy (counts / every / all without "sweep")
    ("agy", "make 12 component stubs in the ui folder"),
    ("agy", "go through every config file and add the header"),
    ("agy", "update all 8 markdown pages with the new link"),
    ("agy", "create 15 test fixtures for the parser"),
    ("agy", "rename every image in the assets directory"),
    # 5 codex (build/tool error questions)
    ("codex", "why does gradle say PKIX path building failed"),
    ("codex", "why did pytest exit with code 2 on windows"),
    ("codex", "how do I fix TypeError in the session module"),
    ("codex", "cargo build failed with linker error"),
    ("codex", "why is mypy complaining about Optional return type"),
    # 5 claude (review/risk without "should")
    ("claude", "check agy's work on the last commit"),
    ("claude", "what are the risks of shipping this branch now"),
    ("claude", "review codex's patch for blind spots"),
    ("claude", "is this design safe for a public repo"),
    ("claude", "weigh the pros and cons of sqlite vs json here"),
    # 5 ollama (plain arithmetic / unit conversions without "quick"/"offline")
    ("ollama", "what is 18 * 24"),
    ("ollama", "1024 + 512 - 128"),
    ("ollama", "how many MB in 4 GB"),
    ("ollama", "convert 120 km to miles"),
    ("ollama", "what is 15% of 240"),
]


class TestWorkspaceRouter(unittest.TestCase):
    def test_agents_json_hierarchy_and_negative_controls(self) -> None:
        agents = load_agents()
        leads = [aid for aid, info in agents.items() if info.get("role") == "lead"]
        self.assertEqual(leads, ["claude"])
        for aid, info in agents.items():
            self.assertIn(info.get("role"), ("lead", "worker"))
            self.assertTrue(isinstance(info.get("good_at"), list) and info["good_at"])
            self.assertIn(info.get("cost"), ("free", "paid", "scarce"))

        with tempfile.TemporaryDirectory() as td:
            zero_lead = Path(td) / "zero.json"
            zero_lead.write_text(json.dumps({
                "agy": {"label": "Agy", "colour": "#56B4E9", "daylight_colour": "#0A588A", "badge": "AGY", "role": "worker", "good_at": ["bulk_build"], "cost": "paid"}
            }), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_agents(zero_lead)

            two_leads = Path(td) / "two.json"
            two_leads.write_text(json.dumps({
                "claude": {"label": "Claude", "colour": "#F08A4B", "daylight_colour": "#8C3405", "badge": "CLD", "role": "lead", "good_at": ["judgement"], "cost": "scarce"},
                "agy": {"label": "Agy", "colour": "#56B4E9", "daylight_colour": "#0A588A", "badge": "AGY", "role": "lead", "good_at": ["bulk_build"], "cost": "paid"},
            }), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_agents(two_leads)

    def test_routing_order_and_tie_or_below_threshold_returns_none_no_lead_fallback(self) -> None:
        self.assertIsNone(route("hello there"))
        ws = WorkspaceStream()
        # No open ask, ambiguous text -> returns None (person taps an agent; never falls back to lead)
        sug = ws.suggest_route("hello there")
        self.assertIsNone(sug["agent"])
        self.assertEqual(sug["reason"], "tap_agent")

        # Open ask beats router
        ws.post_agent("ollama", kind="ask", text="Confirm local model?", sender="ollama")
        sug2 = ws.suggest_route("fix the unit test bug")
        self.assertEqual(sug2["agent"], "ollama")

        # Explicit name beats open ask
        sug3 = ws.suggest_route("Codex, fix the unit test bug")
        self.assertEqual(sug3["agent"], "codex")

    def test_negative_control_code_arithmetic_not_routed_to_ollama(self) -> None:
        """Negative control: code-looking arithmetic like console.log(1 + 2); must not route to ollama."""
        res = route("Fix the error in the following line of code: 'console.log(1 + 2);'")
        got = res["agent"] if res else None
        self.assertNotEqual(got, "ollama", f"Code arithmetic misrouted to ollama: {res}")

    def test_negative_control_external_holdout_zero_wrong_routes(self) -> None:
        """Negative control: external Ollama holdout must produce ZERO wrong-agent routes (None is safe)."""
        ext_path = Path(__file__).resolve().parent / "holdout_external.json"
        if not ext_path.exists():   # the holdout set is private routing know-how; public copies run without it
            self.skipTest("holdout_external.json is not shipped in public copies")
        cases = json.loads(ext_path.read_text(encoding="utf-8"))["cases"]
        wrong = []
        for c in cases:
            res = route(c["text"])
            got = res["agent"] if res else None
            if got is not None and got != c["seat"]:
                wrong.append((c["seat"], got, c["text"], res))
        self.assertEqual(wrong, [], f"Wrong routes on external holdout: {wrong}")

    def test_lead_cannot_decide_approval_card(self) -> None:
        """Negative control: lead agent cannot decide an approval card (person only)."""
        broker = ApprovalBroker()
        ws = WorkspaceStream()
        card = build_card(
            cli="codex",
            why_stopped="Codex wants to push.",
            exact_action="git push origin sprint-10",
            target="origin/sprint-10",
        )
        msg = ws.post_approval_card("codex", card, broker=broker, sender="codex")
        with self.assertRaises(ValueError):
            ws.decide_card(msg["id"], approved=True, broker=broker, via="claude")
        self.assertEqual(broker.status(msg["card_id"])["status"], "pending")

    def test_corrections_log_and_manual_fold(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            corr_path = td_path / "route_corrections.jsonl"
            pack_path = td_path / "route_words.json"
            src_pack = Path(__file__).resolve().parent.parent / "alnoe" / "workspace" / "route_words.json"
            pack_path.write_text(src_pack.read_text(encoding="utf-8"), encoding="utf-8")

            record_correction("quasar calibration", routed="claude", chosen="ollama", path=corr_path, ts=1000.0)
            self.assertEqual(len(corr_path.read_text(encoding="utf-8").splitlines()), 1)

            # Before manual fold, word pack is untouched
            self.assertIsNone(route("quasar calibration", word_pack_path=pack_path))

            added = fold_corrections(corr_path, pack_path)
            self.assertGreaterEqual(added, 1)
            res = route("quasar calibration", word_pack_path=pack_path)
            self.assertIsNotNone(res)
            self.assertEqual(res["agent"], "ollama")

    def test_holdout_40_prompts_accuracy(self) -> None:
        self.assertEqual(len(HOLDOUT_40), 40)
        per_seat = {k: {"right": 0, "total": 0} for k in ("agy", "codex", "claude", "ollama")}
        misses = []
        for want, text in HOLDOUT_40:
            res = route(text)
            got = res["agent"] if res else "claude"  # None falls back to lead (claude)
            per_seat[want]["total"] += 1
            if got == want:
                per_seat[want]["right"] += 1
            else:
                misses.append((want, got, text))
        total_right = sum(v["right"] for v in per_seat.values())
        self.assertGreaterEqual(total_right, 36, f"Holdout accuracy too low ({total_right}/40): {misses}")

    def test_no_wrong_agent_on_60_prompts_and_pattern_coverage(self) -> None:
        """No prompt in HOLDOUT_40 + PATTERN_20 may ever route to the wrong agent (None is safe; wrong is forbidden)."""
        for want, text in HOLDOUT_40 + PATTERN_20:
            res = route(text)
            got = res["agent"] if res else None
            self.assertIn(got, (want, None), f"WRONG AGENT on {text!r}: got={got}, want={want} ({res})")

        pat_right = 0
        pat_misses = []
        for want, text in PATTERN_20:
            res = route(text)
            got = res["agent"] if res else None
            if got == want:
                pat_right += 1
            else:
                pat_misses.append((want, got, text))
        self.assertGreaterEqual(pat_right, 18, f"Pattern coverage too low ({pat_right}/20): {pat_misses}")

    def test_lead_present_for_dispatch_but_not_routing_fallback(self) -> None:
        agents = load_agents()
        leads = [aid for aid, info in agents.items() if info.get("role") == "lead"]
        self.assertEqual(leads, ["claude"])
        self.assertNotIn("fallback_order", agents["claude"])


if __name__ == "__main__":
    unittest.main()
