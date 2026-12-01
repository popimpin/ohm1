"""Checks task-based model selection, rule overrides, and fallback behavior."""
import json
import tempfile
import unittest
from pathlib import Path

from alnoe.setup.select import select_model


def _report(*, clis_installed=(), models=()):
    all_clis = ("claude", "agy", "codex", "ollama")
    return {
        "schema_version": 1,
        "clis": {
            name: {"installed": name in clis_installed, "path": f"/bin/{name}" if name in clis_installed else None}
            for name in all_clis
        },
        "local_models": [{"name": m, "size": "1.9 GB"} for m in models],
    }


class TestModelSelector(unittest.TestCase):
    def test_picks_preferred_local_model_for_local_task(self) -> None:
        rep = _report(
            clis_installed=("claude", "ollama"),
            models=("nomic-embed-text:latest", "qwen2.5-coder:3b"),
        )
        choice = select_model("test_triage", detect_report=rep)
        self.assertEqual(choice["provider"], "local")
        self.assertEqual(choice["model"], "qwen2.5-coder:3b")

    def test_picks_cloud_for_heavy_task_when_cli_installed(self) -> None:
        rep = _report(
            clis_installed=("claude", "ollama"),
            models=("qwen2.5-coder:3b",),
        )
        choice = select_model("multi_file_refactor", detect_report=rep)
        self.assertEqual(choice["provider"], "cloud")
        self.assertEqual(choice["cli"], "claude")

    def test_custom_json_rule_file_overrides_selection(self) -> None:
        rep = _report(clis_installed=("codex", "ollama"), models=("qwen2.5-coder:3b",))
        with tempfile.TemporaryDirectory() as td:
            rules_path = Path(td) / "rules.json"
            rules_path.write_text(
                json.dumps({
                    "local_tasks": [],
                    "cloud_tasks": ["test_triage"],
                    "cloud_cli_priority": ["codex", "claude"],
                    "exclude_model_substrings": ["embed"],
                    "local_model_priority": ["qwen"],
                }),
                encoding="utf-8",
            )
            choice = select_model("test_triage", detect_report=rep, rules_path=rules_path)
        self.assertEqual(choice["provider"], "cloud")
        self.assertEqual(choice["cli"], "codex")

    def test_negative_control_no_usable_local_model_falls_back_to_cloud(self) -> None:
        """Negative control: embed-only or empty local_models must fall back to cloud, never pick embed."""
        rep = _report(clis_installed=("claude", "ollama"), models=("nomic-embed-text:latest",))
        choice = select_model("test_triage", detect_report=rep)
        self.assertEqual(choice["provider"], "cloud")
        self.assertEqual(choice["cli"], "claude")

    def test_negative_control_nothing_installed_returns_none(self) -> None:
        """Negative control: empty PC with no local models and no CLIs returns provider='none'."""
        rep = _report(clis_installed=(), models=())
        choice = select_model("test_triage", detect_report=rep)
        self.assertEqual(choice["provider"], "none")
        self.assertIsNone(choice["model"])


if __name__ == "__main__":
    unittest.main()
