"""Rule-based 1-PC model selector for Ohm-Alnoe.

Reads `alnoe.setup.detect` output and a JSON rules file (`routing_rules.json`)
to pick either an installed local Ollama model or `"cloud"` (an installed paid CLI),
with zero model calls.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from alnoe.setup.detect import detect_all

DEFAULT_RULES_PATH = Path(__file__).resolve().with_name("routing_rules.json")


def load_rules(rules_path: Optional[Path] = None) -> Dict[str, Any]:
    path = Path(rules_path) if rules_path else DEFAULT_RULES_PATH
    return json.loads(path.read_text(encoding="utf-8"))


def _pick_local_model(local_models: List[Dict[str, Any]], rules: Dict[str, Any]) -> Optional[str]:
    excluded = [s.lower() for s in rules.get("exclude_model_substrings", [])]
    usable = [
        str(m.get("name", "")).strip()
        for m in local_models
        if m.get("name") and not any(bad in str(m.get("name", "")).lower() for bad in excluded)
    ]
    if not usable:
        return None
    for hint in rules.get("local_model_priority", []):
        h = hint.lower()
        for name in usable:
            if h in name.lower():
                return name
    return usable[0]


def _pick_cloud_cli(clis: Dict[str, Dict[str, Any]], rules: Dict[str, Any]) -> Optional[str]:
    for cli_name in rules.get("cloud_cli_priority", []):
        info = clis.get(cli_name) or {}
        if info.get("installed"):
            return cli_name
    return None


def select_model(
    task_kind: str,
    *,
    detect_report: Optional[Dict[str, Any]] = None,
    rules_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Select local model or cloud CLI for `task_kind` using deterministic JSON rules."""
    report = detect_report if detect_report is not None else detect_all(check_versions=False)
    rules = load_rules(rules_path)

    clis = report.get("clis") or {}
    local_models = report.get("local_models") or []

    local_choice = _pick_local_model(local_models, rules)
    cloud_cli = _pick_cloud_cli(clis, rules)

    cloud_tasks = set(rules.get("cloud_tasks", []))
    prefer_cloud = task_kind in cloud_tasks

    if prefer_cloud:
        if cloud_cli:
            return {"provider": "cloud", "cli": cloud_cli, "model": None, "reason": f"rule:cloud_tasks({task_kind})"}
        if local_choice:
            return {"provider": "local", "cli": "ollama", "model": local_choice, "reason": "fallback:no_cloud_cli"}
        return {"provider": "none", "cli": None, "model": None, "reason": "no_cli_or_local_model"}

    if local_choice:
        return {"provider": "local", "cli": "ollama", "model": local_choice, "reason": f"rule:local_preferred({task_kind})"}
    if cloud_cli:
        return {"provider": "cloud", "cli": cloud_cli, "model": None, "reason": "fallback:no_usable_local_model"}
    return {"provider": "none", "cli": None, "model": None, "reason": "no_cli_or_local_model"}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Select local model or cloud CLI via routing_rules.json")
    parser.add_argument("--task", default="test_triage", help="Task kind (e.g. test_triage, multi_file_refactor)")
    parser.add_argument("--rules", default=None, help="Optional path to custom routing_rules.json")
    args = parser.parse_args(argv)

    choice = select_model(args.task, rules_path=Path(args.rules) if args.rules else None)
    print(json.dumps(choice, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
