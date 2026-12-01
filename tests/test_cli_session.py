"""Checks CLI session lifecycle, approval gating, and missing-CLI failure."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from alnoe.approve import ApprovalBroker, ApprovalError
from alnoe.cli.session import CLISession
from alnoe.confirm import build_card


def _make_fake_cli(bin_dir: Path, name: str, log_file: Path) -> None:
    """Create a fake interactive CLI script on a temp PATH using Python."""
    py_script = bin_dir / f"_fake_{name}.py"
    py_script.write_text(
        "import sys\n"
        f"log_path = {str(log_file)!r}\n"
        f"print('{name.upper()}_READY', flush=True)\n"
        "for line in sys.stdin:\n"
        "    msg = line.rstrip('\\r\\n')\n"
        "    with open(log_path, 'a', encoding='utf-8') as f:\n"
        "        f.write(msg + '\\n')\n"
        f"    print('{name.upper()}_ACK: ' + msg, flush=True)\n"
        "    if msg == '__EXIT__':\n"
        "        break\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        wrapper = bin_dir / f"{name}.cmd"
        wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n', encoding="utf-8")
    else:
        wrapper = bin_dir / name
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{py_script}" "$@"\n', encoding="utf-8")
        wrapper.chmod(0o755)


class TestCLISession(unittest.TestCase):
    def test_codex_lifecycle_with_external_broker_approval(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            log_file = td_path / "codex_received.log"
            _make_fake_cli(td_path, "codex", log_file)

            broker = ApprovalBroker()
            sess = CLISession("codex", path_override=str(td_path))
            self.assertEqual(sess.status()["state"], "idle")
            sess.start()
            try:
                self.assertEqual(sess.status()["state"], "running")
                card = build_card(
                    cli="codex",
                    why_stopped="Codex wants to edit main.py.",
                    exact_action="apply patch to main.py",
                    target="main.py",
                )
                card_id = broker.issue(card)
                broker.decide(card_id, approved=True, via="phone")
                sess.send("apply patch to main.py", card_id=card_id, broker=broker)

                deadline = time.time() + 4.0
                out = ""
                while time.time() < deadline:
                    out = "\n".join(sess.read())
                    if "CODEX_ACK: apply patch to main.py" in out:
                        break
                    time.sleep(0.05)

                self.assertIn("CODEX_ACK: apply patch to main.py", out)
                self.assertIn("apply patch to main.py", log_file.read_text(encoding="utf-8"))

                # Negative control: reusing the same approved card_id must fail and write nothing
                with self.assertRaises(ApprovalError):
                    sess.send("apply patch to main.py", card_id=card_id, broker=broker)
                self.assertEqual(len(log_file.read_text(encoding="utf-8").splitlines()), 1)
            finally:
                sess.stop()
            self.assertEqual(sess.status()["state"], "stopped")

    def test_safe_read_allowed_without_card_unless_strict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            log_file = td_path / "codex_received.log"
            _make_fake_cli(td_path, "codex", log_file)

            sess = CLISession("codex", path_override=str(td_path))
            sess.start()
            try:
                sess.send("git status")
                time.sleep(0.15)
                self.assertIn("git status", log_file.read_text(encoding="utf-8"))

                # strict=True makes the gate stricter even for a read
                with self.assertRaises(ApprovalError):
                    sess.send("git status", strict=True)
            finally:
                sess.stop()

    def test_negative_control_fabricated_card_id_refused(self) -> None:
        """Negative control: a card_id made up by the caller is refused and writes nothing."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            log_file = td_path / "codex_received.log"
            _make_fake_cli(td_path, "codex", log_file)

            broker = ApprovalBroker()
            sess = CLISession("codex", path_override=str(td_path))
            sess.start()
            try:
                with self.assertRaises(ApprovalError):
                    sess.send("git push origin main", card_id="card_fake_123", broker=broker)
                time.sleep(0.1)
                self.assertFalse(log_file.exists(), "CLI received input with fabricated card_id!")
            finally:
                sess.stop()

    def test_negative_control_unknown_and_wrapped_writes_gated(self) -> None:
        """Negative control: unknown commands and wrapped writes are gated and refused without approval."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            log_file = td_path / "claude_received.log"
            _make_fake_cli(td_path, "claude", log_file)

            broker = ApprovalBroker()
            sess = CLISession("claude", path_override=str(td_path))
            sess.start()
            try:
                for cmd in ("frobnicate --all", 'sh -c "git push origin main"', "sudo rm -rf /tmp/x"):
                    with self.assertRaises(ApprovalError):
                        sess.send(cmd, broker=broker)
                time.sleep(0.1)
                self.assertFalse(log_file.exists(), "CLI received gated command without approval!")
            finally:
                sess.stop()

    def test_negative_control_missing_cli_on_empty_path_fails(self) -> None:
        """Negative control: starting a CLI missing from PATH raises FileNotFoundError."""
        with tempfile.TemporaryDirectory() as empty_dir:
            sess = CLISession("codex", path_override=empty_dir)
            with self.assertRaises(FileNotFoundError):
                sess.start()


if __name__ == "__main__":
    unittest.main()
