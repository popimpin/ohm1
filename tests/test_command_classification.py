"""Checks command classification for reads, writes, and smuggling attempts."""
import unittest

from alnoe.cli.classify import classify_action


class TestClassifyAction(unittest.TestCase):
    def test_explicit_safe_reads_classify_as_read(self) -> None:
        for cmd in ("git status", "git diff HEAD", "git log -n 5", "ls -la", "pwd"):
            res = classify_action(cmd)
            self.assertEqual(res["kind"], "read", f"Expected read for {cmd!r}: {res}")

    def test_negative_control_unknown_command_fails_closed_as_write(self) -> None:
        """Negative control: anything unknown must classify as write_or_spend (fail closed)."""
        for cmd in ("frobnicate --all", "apply patch to main.py", "ask claude to refactor"):
            res = classify_action(cmd)
            self.assertEqual(res["kind"], "write_or_spend", f"Expected fail-closed write_or_spend for {cmd!r}: {res}")

    def test_negative_control_write_commands_classify_as_write(self) -> None:
        """Negative control: explicit write/spend commands classify as write_or_spend."""
        for cmd in ("git push origin sprint-1", "rm -rf build/", "pip install requests", "echo hi > out.txt"):
            res = classify_action(cmd)
            self.assertEqual(res["kind"], "write_or_spend", f"Expected write_or_spend for {cmd!r}: {res}")

    def test_probe_wrapped_writes_still_classify_as_write(self) -> None:
        """Probe cases: writes wrapped in sh -c, sudo, ssh, cmd /c, powershell, env, or chained with &&."""
        wrapped_writes = [
            'sh -c "git push origin sprint-1"',
            "bash -c 'rm -rf build/'",
            "sudo rm -rf /tmp/test",
            'ssh buildbox "git push origin main"',
            "cmd /c del build\\app.exe",
            'powershell -Command "Remove-Item build"',
            "env FOO=1 pip install requests",
            "git status && rm -rf build/",
            "git log | tee out.txt",
        ]
        for cmd in wrapped_writes:
            res = classify_action(cmd)
            self.assertEqual(res["kind"], "write_or_spend", f"Wrapped write slipped through: {cmd!r} -> {res}")

    def test_negative_control_newline_smuggling_and_output_flags_gated(self) -> None:
        """Negative control: newline/NUL smuggling and output-writing flags must classify as write_or_spend."""
        bypasses = [
            "git status\nrm x",
            "ls -la\r\nrm x",
            "git diff --output=x.txt",
            "git diff --output x.txt",
            "git log -o out.txt",
            "git status\x00rm x",
            "git status\u2028rm x",
        ]
        for cmd in bypasses:
            res = classify_action(cmd)
            self.assertEqual(res["kind"], "write_or_spend", f"Bypass slipped through: {cmd!r} -> {res}")


if __name__ == "__main__":
    unittest.main()
