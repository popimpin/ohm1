"""Checks that Codex is told the project's .git is read-only in its sandbox and commits go through the Git panel."""
import unittest

from alnoe import permissions


class TestCodexLeavesCommitsToTheGitPanel(unittest.TestCase):
    def test_workspace_write_tiers_tell_codex_to_leave_commits_to_the_git_panel(self):
        for freedom in ("changes", "folder", "guarded"):
            params = permissions.codex_thread_params(freedom, r"C:\p")
            self.assertEqual(params["sandbox"], "workspace-write", freedom)
            note = params.get("developerInstructions") or ""
            self.assertIn("Git panel", note, freedom)
            self.assertIn("read-only", note, freedom)

    def test_read_only_tier_needs_no_git_note(self):
        params = permissions.codex_thread_params("everything", r"C:\p")
        self.assertEqual(params["sandbox"], "read-only")
        self.assertNotIn("developerInstructions", params)

    def test_the_note_is_one_short_plain_paragraph(self):
        note = permissions.codex_thread_params("guarded", r"C:\p")["developerInstructions"]
        self.assertLess(len(note), 400)
        self.assertNotIn("\n", note)


if __name__ == "__main__":
    unittest.main()
