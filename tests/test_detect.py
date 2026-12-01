"""Checks local CLI detection, Ollama list parsing, and JSON CLI output."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from alnoe.setup.detect import CLI_NAMES, detect_all, parse_ollama_list


class TestDetect(unittest.TestCase):
    def test_negative_control_empty_path_reports_none_found(self) -> None:
        """Negative control: a fake empty PATH must report zero installed CLIs and no local models."""
        with tempfile.TemporaryDirectory() as empty_dir:
            report = detect_all(path_override=empty_dir)

        self.assertEqual(report["installed_count"], 0, f"Expected 0 installed on empty PATH: {report}")
        self.assertEqual(len(report["clis"]), len(CLI_NAMES))
        for name in CLI_NAMES:
            entry = report["clis"][name]
            self.assertFalse(entry["installed"], f"{name} unexpectedly marked installed on empty PATH")
            self.assertIsNone(entry["path"])
        self.assertEqual(report["local_models"], [])

    def test_positive_control_finds_fake_cli_on_path(self) -> None:
        """Positive control: a dummy executable named 'claude' on a temp PATH is detected."""
        with tempfile.TemporaryDirectory() as fake_bin:
            if os.name == "nt":
                bat = Path(fake_bin) / "claude.cmd"
                bat.write_text("@echo off\r\necho claude 1.0.0\r\n", encoding="utf-8")
            else:
                sh = Path(fake_bin) / "claude"
                sh.write_text("#!/bin/sh\necho 'claude 1.0.0'\n", encoding="utf-8")
                sh.chmod(0o755)

            report = detect_all(path_override=fake_bin)

        self.assertTrue(report["clis"]["claude"]["installed"])
        self.assertIsNotNone(report["clis"]["claude"]["path"])
        self.assertEqual(report["installed_count"], 1)
        self.assertFalse(report["clis"]["ollama"]["installed"])

    def test_parse_ollama_list_output(self) -> None:
        sample = (
            "NAME                        ID              SIZE      MODIFIED\n"
            "qwen2.5-coder:3b            f72c60cabf62    1.9 GB    3 weeks ago\n"
            "llama3.2:latest             a80c4f17acd5    2.0 GB    2 days ago\n"
        )
        models = parse_ollama_list(sample)
        self.assertEqual(len(models), 2)
        self.assertEqual(models[0]["name"], "qwen2.5-coder:3b")
        self.assertEqual(models[0]["size"], "1.9 GB")
        self.assertEqual(models[1]["name"], "llama3.2:latest")

    def test_cli_entrypoint_prints_valid_json(self) -> None:
        with tempfile.TemporaryDirectory() as empty_dir:
            env = dict(os.environ, PATH=empty_dir)
            proc = subprocess.run(
                [sys.executable, "-m", "alnoe.setup.detect"],
                cwd=str(Path(__file__).resolve().parent.parent),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["installed_count"], 0)
        self.assertIn("ollama", data["clis"])


if __name__ == "__main__":
    unittest.main()
