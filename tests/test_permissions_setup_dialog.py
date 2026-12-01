"""Checks terminal setup saves permissions and the dialog shows the agy sections."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import alnoe.__main__ as cli_main
from alnoe import permissions


class TestSprint30SetupAndUi(unittest.TestCase):
    def test_terminal_setup_saves_both_standard_and_agy_permissions(self):
        state = Path(tempfile.mkdtemp(prefix="s30_cli_setup_"))
        with mock.patch.object(
            cli_main,
            "ask_in_terminal",
            return_value={
                "reach": "tailscale",
                "agents": {"codex": "changes", "claude": "folder"},
                "agent_messages": True,
                "phone_types_into_agy": False,
                "chosen": True,
            },
        ), mock.patch.object(
            cli_main,
            "ask_agy_in_terminal",
            return_value={"use": "cli", "freedom": "folder"},
        ), mock.patch.object(cli_main, "ask_project_in_terminal", return_value=None):
            rc = cli_main.main(["--state-dir", str(state), "setup"])
        self.assertEqual(rc, 0)
        saved = json.loads((state / "app.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["permissions"]["agy"], {"use": "cli", "freedom": "folder"})
        self.assertEqual(saved["permissions"]["agents"]["claude"], "folder")

    def test_permissions_dialog_renders_agy_sections_without_old_info_line(self):
        from alnoe import app as app_mod

        if not app_mod.HAVE_TK:
            self.skipTest("tkinter not available")
        state = Path(tempfile.mkdtemp(prefix="s30_tk_perm_"))
        from alnoe.app_core import AppController

        controller = AppController(state, port=0)
        try:
            root = app_mod.tk.Tk()
        except app_mod.tk.TclError as exc:      # headless Linux: tkinter installed, no display
            self.skipTest(f"no display: {exc}")
        root.withdraw()
        self.addCleanup(root.destroy)
        fonts = {
            "body": app_mod.tkfont.Font(root=root, size=10),
            "body_large": app_mod.tkfont.Font(root=root, size=11),
            "pair_title": app_mod.tkfont.Font(root=root, size=12, weight="bold"),
            "button": app_mod.tkfont.Font(root=root, size=10, weight="bold"),
        }
        dlg = app_mod.PermissionsDialog(root, controller, fonts)
        self.addCleanup(lambda: dlg.top.winfo_exists() and dlg.top.destroy())
        self.assertIn("agy.use", dlg.vars)
        self.assertIn("agy.freedom", dlg.vars)
        labels = []

        def walk(widget):                         # every label in the window, at any depth (the questions
            for child in widget.winfo_children():  # sit inside a scroll area since the window-fit fix)
                if isinstance(child, app_mod.tk.Label):
                    labels.append(child.cget("text"))
                walk(child)
        walk(dlg.top)
        self.assertIn("How do you use agy?", labels)   # proves the walk reaches the questions
        self.assertNotIn(permissions.AGY_INFO_LINE, labels)
        dlg.vars["agy.use"].set("cli")
        dlg.vars["agy.freedom"].set("folder")
        dlg._save()
        self.assertEqual(controller.permissions()["agy"], {"use": "cli", "freedom": "folder"})


if __name__ == "__main__":
    unittest.main()
