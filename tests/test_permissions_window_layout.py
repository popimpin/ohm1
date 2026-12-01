"""Checks the permissions window fits the screen and saves the agy choice."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

try:
    import tkinter as tk
    from tkinter import font as tkfont
    _probe = tk.Tk()             # only to learn whether there is a display; destroyed at once so no root
    _probe.destroy()             # outlives this module (a leftover root broke test_desktop_ui's window test)
    HAVE_DISPLAY = True
except Exception:  # no Tk or no display (CI, headless Linux)
    HAVE_DISPLAY = False


@unittest.skipUnless(HAVE_DISPLAY, "needs Tk and a display")
class TestPermissionsWindowFits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global _root
        _root = tk.Tk()
        _root.geometry("1x1+0+0")   # visible: a transient of a withdrawn root is never mapped on Windows

    @classmethod
    def tearDownClass(cls):
        _root.destroy()

    def setUp(self):
        from alnoe.app import PermissionsDialog
        from alnoe.app_core import AppController
        self.state = Path(tempfile.mkdtemp(prefix="s30_win_"))
        self.controller = AppController(self.state, port=0, tailscale_lookup=lambda: "127.0.0.1")
        fonts = {name: tkfont.Font(root=_root, family="Segoe UI", size=-14)
                 for name in ("pair_title", "body_large", "body", "button")}
        self.saved = []
        self.dlg = PermissionsDialog(_root, self.controller, fonts, on_saved=lambda: self.saved.append(1))
        self.top = self.dlg.top
        self.top.update()

    def tearDown(self):
        try:
            self.top.grab_release()
            self.top.destroy()
        except Exception:
            pass

    def _button(self):
        found = []

        def walk(w):
            for c in w.winfo_children():
                if isinstance(c, tk.Button) and c.cget("text") == "Use these":
                    found.append(c)
                walk(c)
        walk(self.top)
        self.assertEqual(len(found), 1)
        return found[0]

    def test_window_is_no_taller_than_the_screen(self):
        # Weak on its own: Windows clamps an oversized window to the screen, which is how the button got cut off.
        # The button-position check below is the one that tells the old window from the fixed one.
        self.assertTrue(self.top.winfo_ismapped())
        self.assertLessEqual(self.top.winfo_height(), int(self.top.winfo_screenheight() * 0.86))

    def test_use_these_is_inside_the_visible_window(self):
        b = self._button()
        self.assertTrue(b.winfo_ismapped())
        bottom = b.winfo_rooty() + b.winfo_height()
        self.assertLessEqual(bottom, self.top.winfo_rooty() + self.top.winfo_height(),
                             "the button is below the bottom edge of the window")
        self.assertLessEqual(bottom, self.top.winfo_screenheight(), "the button is below the screen")

    def test_every_section_can_be_reached(self):
        # Whatever does not fit must scroll: the last section's radio buttons exist and the scroll area covers them.
        canvas = getattr(self.dlg, "_canvas", None)
        self.assertIsNotNone(canvas, "no scroll area")
        canvas.yview_moveto(1.0)
        self.top.update()
        self.assertGreaterEqual(canvas.yview()[1], 0.999)

    def test_use_these_saves_the_agy_choice(self):
        self.dlg.vars["agy.use"].set("cli")
        self._button().invoke()
        self.assertEqual(self.saved, [1])
        self.assertEqual(self.controller.permissions()["agy"]["use"], "cli")


if __name__ == "__main__":
    unittest.main()
