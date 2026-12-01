"""Checks terminal QR rendering, CLI output/errors, and README/reuse docs."""
import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from alnoe.vendor.qrcodegen import QrCode  # noqa: E402

BLOCKS = {" ", "▀", "▄", "█"}   # space, upper half, lower half, full


def _decode(text):
    """Text -> light/dark matrix: a drawn half is LIGHT (T2), blank is dark."""
    rows = []
    for line in text.splitlines():
        top, bot = [], []
        for ch in line:
            top.append(ch in ("▀", "█"))
            bot.append(ch in ("▄", "█"))
        rows.append(top)
        rows.append(bot)
    return rows


class TerminalQR(unittest.TestCase):
    PAYLOAD = '{"v":1,"url":"https://127.0.0.1:8765","nonce":"abc123","expires_at":1795800000.0}'

    def setUp(self):
        from alnoe.pair import terminal_qr
        self.render = terminal_qr.render
        self.qr = QrCode.encode_text(self.PAYLOAD, QrCode.Ecc.MEDIUM)
        self.size = self.qr.get_size()
        self.out = self.render(self.PAYLOAD)

    def test_t1_only_block_characters_two_rows_per_line(self):
        self.assertTrue(set(self.out) - {"\n"} <= BLOCKS, set(self.out) - BLOCKS - {"\n"})
        self.assertEqual(len(self.out.splitlines()), (self.size + 8 + 1) // 2)

    def test_t2_equal_width_with_quiet_zone_drawn(self):
        lines = self.out.splitlines()
        self.assertEqual({len(l) for l in lines}, {self.size + 8})
        self.assertEqual(lines[0], "█" * (self.size + 8), "the top quiet zone is light (drawn)")
        full_rows = lines if (self.size + 8) % 2 == 0 else lines[:-1]   # an odd last line has only a top half
        for l in full_rows:
            self.assertEqual(l[:4], "█" * 4, "the left quiet zone is light (drawn)")
            self.assertEqual(l[-4:], "█" * 4, "the right quiet zone is light (drawn)")

    def test_t3_round_trip_matches_qrcodegen_module_for_module(self):
        m = _decode(self.out)
        full = self.size + 8
        for y in range(full):
            for x in range(full):
                qy, qx = y - 4, x - 4
                dark = 0 <= qy < self.size and 0 <= qx < self.size and self.qr.get_module(qx, qy)
                self.assertEqual(m[y][x], not dark, f"module ({qx},{qy})")

    def test_t3_negative_control_a_different_payload_differs(self):
        self.assertNotEqual(self.render(self.PAYLOAD), self.render(self.PAYLOAD + " "))


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class OneCommand(unittest.TestCase):
    def _run(self, *args, timeout=90):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        return subprocess.run([sys.executable, "-m", "alnoe", *args], cwd=ROOT, env=env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=timeout)

    def test_c1_c3_prints_status_and_a_scannable_qr_then_exits(self):
        with tempfile.TemporaryDirectory() as d:
            cp = self._run("--state-dir", d, "--port", str(_free_port()), "--print-qr", "--exit")
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            out = cp.stdout
            qr_lines = [l for l in out.splitlines() if l and set(l) <= BLOCKS and "█" in l]
            self.assertGreaterEqual(len(qr_lines), 12, "a QR block is printed")
            self.assertIn("Scan with the Ohm1 phone app", out)
            self.assertIn("60 s", out)

    def test_c5_no_secret_material_printed(self):
        with tempfile.TemporaryDirectory() as d:
            cp = self._run("--state-dir", d, "--port", str(_free_port()), "--print-qr", "--exit")
            text = cp.stdout + cp.stderr
            # not vacuous: the run must have succeeded and printed a QR before "nothing secret printed" means anything
            self.assertEqual(cp.returncode, 0, text)
            self.assertIn("Scan with the Ohm1 phone app", text)
            secrets_checked = 0
            for f in Path(d).rglob("*"):
                if f.is_file() and f.suffix in ("", ".txt", ".key", ".pem") and f.stat().st_size < 10000:
                    secret = f.read_text(encoding="utf-8", errors="ignore").strip()
                    if len(secret) >= 16 and "BEGIN CERTIFICATE" not in secret:
                        secrets_checked += 1
                        self.assertNotIn(secret, text, f"{f.name} content printed")
            self.assertGreaterEqual(secrets_checked, 1, "the state folder holds at least one secret to check against")
            self.assertNotRegex(text, r"PRIVATE KEY")

    def test_c4_port_taken_is_one_plain_line_exit_2(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        try:
            with tempfile.TemporaryDirectory() as d:
                cp = self._run("--state-dir", d, "--port", str(port), "--print-qr", "--exit")
            self.assertEqual(cp.returncode, 2, cp.stdout + cp.stderr)
            self.assertIn("already running", (cp.stdout + cp.stderr).lower())
            self.assertNotIn("Traceback", cp.stdout + cp.stderr)
        finally:
            s.close()


class Docs(unittest.TestCase):
    def test_d1_readme_leads_with_one_command(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        qs = readme[readme.lower().index("quick start"):]
        first_cmd = re.search(r"```(?:bash|sh|powershell)?\s*\n(.+?)\n", qs).group(1).strip()
        self.assertEqual(first_cmd, "python -m alnoe")

    def test_d2_reuse_map_has_no_stale_new_rows_and_no_dead_paths(self):
        if not (ROOT / "docs" / "REUSE_MAP.md").exists():   # internal map; public copies do not ship it
            self.skipTest("docs/REUSE_MAP.md is not shipped in public copies")
        text = (ROOT / "docs" / "REUSE_MAP.md").read_text(encoding="utf-8")
        stale = []
        for line in text.splitlines():
            if "**NEW**" not in line:
                continue
            for p in re.findall(r"`(alnoe/[\w/.]+\.py)`", line):
                if (ROOT / p).exists():
                    stale.append(p)
        self.assertEqual(stale, [], "rows marked NEW whose file exists")
        self.assertNotIn("planned", text.lower(), "no 'planned' rows for things that are built")
        dead = [p for p in re.findall(r"`(alnoe/[\w/.]+\.py)`", text) if not (ROOT / p).exists()]
        self.assertEqual(dead, [], "BUILT rows must name real files")
        self.assertIn("terminal_qr.py", text)


if __name__ == "__main__":
    unittest.main()
