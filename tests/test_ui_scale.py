"""Checks UI scale detection, override clamping, scaled fonts/wraplengths, and resizable setup window."""
from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "alnoe" / "app.py"


def _detect():
    # app.py imports tkinter at the top only behind a guard; the scale helper must not need a display.
    import importlib
    try:
        mod = importlib.import_module("alnoe.app")
    except SystemExit:  # no Tk on this machine: the module exits with the install hint
        raise unittest.SkipTest("tkinter not installed")
    return mod.detect_ui_scale


class TestDetectUiScale(unittest.TestCase):
    def test_windows_is_always_1(self):
        d = _detect()
        self.assertEqual(d(os_name="nt", xrdb_output="Xft.dpi:\t192\n", env={"GDK_SCALE": "2"}), 1.0)

    def test_gnome_xft_dpi_192_is_2x(self):
        d = _detect()
        self.assertEqual(d(os_name="posix", xrdb_output="Xft.antialias:\t1\nXft.dpi:\t192\n", env={}), 2.0)

    def test_xft_dpi_144_is_1_5x(self):
        d = _detect()
        self.assertEqual(d(os_name="posix", xrdb_output="Xft.dpi: 144\n", env={}), 1.5)

    def test_gdk_scale_when_no_xft_dpi(self):
        d = _detect()
        self.assertEqual(d(os_name="posix", xrdb_output="", env={"GDK_SCALE": "2"}), 2.0)

    def test_override_wins_and_is_clamped(self):
        d = _detect()
        self.assertEqual(d(os_name="posix", xrdb_output="Xft.dpi: 192\n", env={"OHM1_UI_SCALE": "1.25"}), 1.25)
        self.assertEqual(d(os_name="posix", xrdb_output="", env={"OHM1_UI_SCALE": "9"}), 3.0)
        self.assertEqual(d(os_name="posix", xrdb_output="", env={"OHM1_UI_SCALE": "0.2"}), 1.0)

    def test_nothing_known_is_1_and_garbage_is_ignored(self):
        d = _detect()
        self.assertEqual(d(os_name="posix", xrdb_output=None, env={}), 1.0)
        self.assertEqual(d(os_name="posix", xrdb_output="Xft.dpi: lots\n", env={"GDK_SCALE": "x"}), 1.0)


class TestNoUnscaledSizesLeft(unittest.TestCase):
    """Source check: a pixel size added later without the scale would bring the tiny text back."""

    def test_every_font_size_and_wraplength_goes_through_the_scale(self):
        src = APP.read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"size=-\d", src), [], "font size in raw pixels - wrap it in _s()")
        self.assertEqual(re.findall(r"wraplength=\d", src), [], "wraplength in raw pixels - wrap it in _s()")
        self.assertEqual(re.findall(r'geometry\("\d', src), [], "fixed window geometry - scale it")
        self.assertEqual(re.findall(r"minsize\(\d", src), [], "fixed minsize - scale it")

    def test_setup_window_can_be_resized(self):
        tree = ast.parse(APP.read_text(encoding="utf-8"))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "PermissionsDialog")
        calls = [n for n in ast.walk(cls) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "resizable"]
        self.assertTrue(calls, "PermissionsDialog must call resizable(True, True)")
        for c in calls:
            vals = [a.value for a in c.args if isinstance(a, ast.Constant)]
            self.assertEqual(vals, [True, True], ast.unparse(c))


if __name__ == "__main__":
    unittest.main()
