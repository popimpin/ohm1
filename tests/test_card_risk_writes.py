"""Checks risk levels assigned to shell-write and harmless approval cards."""
from __future__ import annotations

import unittest

from alnoe.confirm import build_card, infer_risk

WRITES = [
    "echo should-not-run > denied.txt",
    "echo x>f.txt",
    "cat a.txt >> log.txt",
    "dir 2> err.txt",
    "python make.py 1> out.txt",
    "echo hi | tee out.txt",
    "echo hi | tee -a out.txt",
    "sed -i s/a/b/ notes.txt",
    "sort names.txt -o names.txt",
    'powershell -Command "Get-Date > now.txt"',      # the write is real even inside a -Command string
    'echo x > "my file.txt"',                         # a quoted target (any path with a space)
    "echo x >'f.txt'",
    "make &> build.log",                              # bash: both streams into a file
    "echo x 2>> err.log",
    "cat <<EOF > conf.ini",
]

NOT_WRITES = [
    "npm test 2>&1",
    "make >&2",
    "ls > /dev/null",
    "dir > nul",
    "Get-Process > $null",
    'echo "a > b"',
    "echo 'x >> y'",
    'python -c "print(1 if 3>2 else 0)"',
    "test 3 -gt 2",
    "if (a >= b) echo ok",
    "node -e \"[1].map(x => x)\"",
    "git status",
    "Get-ChildItem | Where-Object { $_.Length -gt 5 }",
    "dir 2>nul",
    "ls 2>/dev/null",
    "grep -c '>' file.txt",
    "awk '$1 > 5' data.txt",
    "echo '<b>bold</b>'",
]


class TestWritesAreNotLowRisk(unittest.TestCase):
    def test_shell_writes_are_at_least_medium(self):
        for cmd in WRITES:
            with self.subTest(cmd=cmd):
                self.assertIn(infer_risk(cmd), ("medium", "high"), cmd)

    def test_harmless_text_stays_low(self):
        for cmd in NOT_WRITES:
            with self.subTest(cmd=cmd):
                self.assertEqual(infer_risk(cmd), "low", cmd)

    def test_the_card_from_the_live_check(self):
        card = build_card(cli="agy", why_stopped="agy wants to run a command",
                          exact_action="echo should-not-run > denied.txt", target="this PC: proj")
        self.assertEqual(card["risk"], "medium")

    def test_high_still_wins(self):
        self.assertEqual(infer_risk("rm -rf build > log.txt"), "high")


if __name__ == "__main__":
    unittest.main()
