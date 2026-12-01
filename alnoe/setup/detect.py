"""Agent Setup Mode v0: detect installed coding CLIs and local Ollama models.

Standard library only. Zero hardcoded IPs, ports, or credentials.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
from typing import Any, Dict, List, Optional

CLI_NAMES = ("claude", "agy", "codex", "ollama")


def _probe_version(binary_path: str, timeout_s: float = 3.0) -> Optional[str]:
    """Return the first line of `<cli> --version` if available, else None."""
    try:
        proc = subprocess.run(
            [binary_path, "--version"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode == 0 and out:
            return out.splitlines()[0].strip()[:120]
    except Exception:
        pass
    return None


def parse_ollama_list(stdout: str) -> List[Dict[str, str]]:
    """Parse tabular output from `ollama list` into [{name, id, size}]."""
    models: List[Dict[str, str]] = []
    for idx, raw_line in enumerate(stdout.splitlines()):
        line = raw_line.strip()
        if not line:
            continue
        if idx == 0 and line.upper().startswith("NAME"):
            continue
        parts = re.split(r"\s{2,}", line)
        if not parts:
            continue
        entry: Dict[str, str] = {"name": parts[0]}
        if len(parts) >= 2:
            entry["id"] = parts[1]
        if len(parts) >= 3:
            entry["size"] = parts[2]
        models.append(entry)
    return models


def detect_ollama_models(ollama_path: Optional[str], timeout_s: float = 5.0) -> List[Dict[str, str]]:
    """Query local models via `ollama list` when ollama is present on PATH."""
    if not ollama_path:
        return []
    try:
        proc = subprocess.run(
            [ollama_path, "list"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        if proc.returncode == 0 and proc.stdout:
            return parse_ollama_list(proc.stdout)
    except Exception:
        pass
    return []


def detect_all(path_override: Optional[str] = None, check_versions: bool = True) -> Dict[str, Any]:
    """Detect installed CLIs (claude, agy, codex, ollama) and local Ollama models.

    When `path_override` is provided, only that PATH string is searched (useful for
    hermetic tests and negative controls).
    """
    search_path = path_override if path_override is not None else os.environ.get("PATH", "")
    clis: Dict[str, Dict[str, Any]] = {}
    installed_count = 0

    for name in CLI_NAMES:
        resolved = shutil.which(name, path=search_path) if search_path else None
        is_installed = resolved is not None
        if is_installed:
            installed_count += 1
        clis[name] = {
            "installed": is_installed,
            "path": resolved,
            "version": _probe_version(resolved) if (is_installed and check_versions and resolved) else None,
        }

    ollama_path = clis["ollama"]["path"]
    local_models = detect_ollama_models(ollama_path)

    return {
        "schema_version": 1,
        "platform": platform.system().lower(),
        "clis": clis,
        "installed_count": installed_count,
        "local_models": local_models,
        "local_model_count": len(local_models),
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Ohm1 setup: detect installed agent CLIs and local models.")
    parser.add_argument("--no-version", action="store_true", help="Skip running --version on detected binaries")
    parser.add_argument("--compact", action="store_true", help="Print compact single-line JSON")
    args = parser.parse_args(argv)

    report = detect_all(check_versions=not args.no_version)
    print(json.dumps(report, indent=None if args.compact else 2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
