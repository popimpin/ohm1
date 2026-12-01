"""Checks per-turn git diff snapshots, limits, redaction, and say/status exclusion."""
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

HAVE_GIT = shutil.which("git") is not None


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout


def make_repo():
    d = Path(tempfile.mkdtemp(prefix="s24_"))
    git(d, "init", "-q")
    git(d, "config", "user.email", "t@example.invalid")
    git(d, "config", "user.name", "t")
    git(d, "config", "core.autocrlf", "false")
    (d / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8", newline="\n")
    (d / "b.txt").write_text("keep\n", encoding="utf-8", newline="\n")
    git(d, "add", "-A")
    git(d, "commit", "-q", "-m", "init")
    return d


def state(d):
    return (git(d, "status", "--porcelain"), git(d, "stash", "list"), git(d, "for-each-ref"))


@unittest.skipUnless(HAVE_GIT, "git not on PATH")
class TurnDiff(unittest.TestCase):
    def setUp(self):
        from alnoe.workspace import diff as D
        self.D = D
        self.repo = make_repo()

    def test_f1_snapshot_touches_nothing(self):
        (self.repo / "b.txt").write_text("keep\ndirty before turn\n", encoding="utf-8", newline="\n")
        before = state(self.repo)
        snap = self.D.snapshot(str(self.repo))
        self.assertIsInstance(snap, dict)
        self.assertRegex(snap["commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(state(self.repo), before, "status, stash list and refs unchanged")

    def test_f1_not_a_repo_is_none(self):
        self.assertIsNone(self.D.snapshot(tempfile.mkdtemp(prefix="s24_plain_")))

    def test_f2_reports_only_this_turn(self):
        (self.repo / "b.txt").write_text("keep\ndirty before turn\n", encoding="utf-8", newline="\n")
        base = self.D.snapshot(str(self.repo))
        (self.repo / "a.txt").write_text("one\nTWO\nthree\nfour\n", encoding="utf-8", newline="\n")
        (self.repo / "new.txt").write_text("hello\nworld\n", encoding="utf-8", newline="\n")
        d = self.D.turn_diff(str(self.repo), base)
        files = {f["path"]: f for f in d["files"]}
        self.assertEqual(set(files), {"a.txt", "new.txt"}, "b.txt was dirty before the turn: not this turn's change")
        a = files["a.txt"]
        self.assertEqual((a["status"], a["added"], a["removed"]), ("modified", 2, 1))
        self.assertTrue(a["hunks"] and a["hunks"][0]["header"].startswith("@@ "))
        self.assertIn("+TWO", a["hunks"][0]["lines"])
        self.assertIn("-two", a["hunks"][0]["lines"])
        n = files["new.txt"]
        self.assertEqual((n["status"], n["added"], n["removed"]), ("added", 2, 0))
        self.assertEqual((d["added"], d["removed"], d["truncated"]), (4, 1, False))

    def test_f2_no_change_and_no_base_are_none(self):
        base = self.D.snapshot(str(self.repo))
        self.assertIsNone(self.D.turn_diff(str(self.repo), base))
        self.assertIsNone(self.D.turn_diff(str(self.repo), None))

    def test_f2_path_with_space_in_subfolder_is_exact(self):
        # found in review: git ends '--- a/x y.txt' header lines with a TAB for names with spaces; it leaked into "path"
        (self.repo / "sub dir").mkdir()
        (self.repo / "sub dir" / "has space.txt").write_text("a\nb\n", encoding="utf-8", newline="\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "spaced")
        base = self.D.snapshot(str(self.repo))
        (self.repo / "sub dir" / "has space.txt").write_text("a\nB\n", encoding="utf-8", newline="\n")
        (self.repo / "new one.txt").write_text("x\n", encoding="utf-8", newline="\n")
        paths = sorted(f["path"] for f in self.D.turn_diff(str(self.repo), base)["files"])
        self.assertEqual(paths, ["new one.txt", "sub dir/has space.txt"])

    def test_f2_deleted_file(self):
        base = self.D.snapshot(str(self.repo))
        (self.repo / "b.txt").unlink()
        f = self.D.turn_diff(str(self.repo), base)["files"][0]
        self.assertEqual((f["path"], f["status"], f["removed"]), ("b.txt", "deleted", 1))

    def test_f3_limits_truncate_but_counts_stay_exact(self):
        base = self.D.snapshot(str(self.repo))
        for i in range(5):
            (self.repo / f"f{i}.txt").write_text("".join(f"line {j}\n" for j in range(50)), encoding="utf-8", newline="\n")
        d = self.D.turn_diff(str(self.repo), base, max_files=3, max_lines=60)
        self.assertTrue(d["truncated"])
        self.assertLessEqual(len(d["files"]), 3)
        self.assertLessEqual(sum(len(h["lines"]) for f in d["files"] for h in f["hunks"]), 60)
        self.assertEqual(d["added"], 250, "totals count every line even when the view is cut")

    def test_f3_binary(self):
        base = self.D.snapshot(str(self.repo))
        (self.repo / "img.bin").write_bytes(bytes(range(256)) * 4)
        f = self.D.turn_diff(str(self.repo), base)["files"][0]
        self.assertTrue(f["binary"])
        self.assertEqual(f["hunks"], [])

    def test_f4_secrets_scrubbed(self):
        from alnoe.cli.session import scrub_secrets
        secret = "sk-ant-api03-" + "A" * 40
        self.assertNotIn(secret, scrub_secrets(f"key = {secret}"), "precondition: scrub_secrets catches this shape")
        base = self.D.snapshot(str(self.repo))
        (self.repo / "cfg.txt").write_text(f"key = {secret}\n", encoding="utf-8", newline="\n")
        d = self.D.turn_diff(str(self.repo), base)
        flat = "\n".join(l for f in d["files"] for h in f["hunks"] for l in h["lines"])
        self.assertTrue(flat, "the file's line is present")
        self.assertNotIn(secret, flat)


@unittest.skipUnless(HAVE_GIT, "git not on PATH")
class Wiring(unittest.TestCase):
    def setUp(self):
        from alnoe.server import AlnoeServer
        self.srv = AlnoeServer(host="127.0.0.1", port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.repo = make_repo()

    def test_w1_default_project_dir_none_and_mark_is_noop(self):
        self.assertIsNone(self.srv.project_dir)
        self.srv.mark_turn_start("codex")
        m = self.srv.post_agent("codex", kind="result", text="done", result={"kind": "edit"}, sender="codex")
        self.assertNotIn("diff", m)

    def test_w2_w3_result_carries_this_turns_diff_then_base_moves(self):
        self.srv.project_dir = str(self.repo)
        self.srv.mark_turn_start("codex")
        (self.repo / "a.txt").write_text("one\nTWO\nthree\n", encoding="utf-8", newline="\n")
        m = self.srv.post_agent("codex", kind="result", text="edited a.txt", result={"kind": "edit"}, sender="codex")
        self.assertEqual(m["text"], "edited a.txt")
        self.assertEqual([f["path"] for f in m["diff"]["files"]], ["a.txt"])
        m2 = self.srv.post_agent("codex", kind="result", text="nothing new", result={"kind": "edit"}, sender="codex")
        self.assertNotIn("diff", m2, "the base moved: no new change, no diff")

    def test_w3_say_and_status_never_get_a_diff(self):
        self.srv.project_dir = str(self.repo)
        self.srv.mark_turn_start("codex")
        (self.repo / "a.txt").write_text("changed\n", encoding="utf-8", newline="\n")
        for kind in ("say", "status"):
            self.assertNotIn("diff", self.srv.post_agent("codex", kind=kind, text="hi", sender="codex"))


if __name__ == "__main__":
    unittest.main()
