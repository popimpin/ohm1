"""Checks QR quiet-zone/integer scaling and pair dialog styling."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

try:
    import tkinter as tk
    from alnoe.app import Ohm1App, PAIR_QR_MAX_BOX, PairDialog, _style_window, qr_layout
    HAVE_TK = True
except ModuleNotFoundError:
    tk = None  # type: ignore[assignment]
    HAVE_TK = False
# Tk installed is not enough: over SSH / on a server there is no screen and Tk() raises TclError.
HAVE_TK = HAVE_TK and (os.name == "nt" or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")))

from alnoe.app_core import AppController


@unittest.skipUnless(HAVE_TK, "needs tkinter and a display")
class TestSprint18bTitleBar(unittest.TestCase):
    def test_style_window_returns_s_ok_and_styles_pair_dialog(self):
        c = AppController(Path(tempfile.mkdtemp()), port=0)
        c.set_mode("local")
        root = tk.Tk()
        try:
            app = Ohm1App(root, c)
            root.update()
            hr = _style_window(root)
            if os.name == "nt":
                self.assertEqual(hr, 0)
            app.start()
            dlg = PairDialog(root, c)
            try:
                root.update()
                dlg_hr = _style_window(dlg.top)
                if os.name == "nt":
                    self.assertEqual(dlg_hr, 0)
            finally:
                dlg.close()
        finally:
            c.stop()
            root.destroy()


@unittest.skipUnless(HAVE_TK, "needs tkinter and a display")
class TestSprint18bQrSizing(unittest.TestCase):
    def test_qr_layout_uses_4_module_quiet_zone_and_largest_integer_scale(self):
        scale, side, offset = qr_layout(65, 160)
        self.assertEqual(scale, 2)
        self.assertEqual(offset, 8)
        self.assertEqual(side, (65 + 8) * 2)

    def test_pair_panel_qr_uses_4_module_quiet_zone_and_integer_scale(self):
        c = AppController(Path(tempfile.mkdtemp()), port=0)
        c.set_mode("local")
        root = tk.Tk()
        try:
            app = Ohm1App(root, c)
            app.start()
            root.update()
            canvas = app.pair_panel.canvas
            rects = canvas.find_all()
            self.assertGreater(len(rects), 0)
            modules = len(app.pair_panel.matrix)
            self.assertGreater(modules, 0)
            expected_scale = max(1, PAIR_QR_MAX_BOX // (modules + 8))
            expected_side = (modules + 8) * expected_scale
            expected_quiet = 4 * expected_scale

            cw = int(canvas.cget("width"))
            ch = int(canvas.cget("height"))
            self.assertEqual(cw, expected_side)
            self.assertEqual(ch, expected_side)

            coords = [canvas.coords(item) for item in rects]
            widths = {round(x1 - x0) for x0, y0, x1, y1 in coords}
            heights = {round(y1 - y0) for x0, y0, x1, y1 in coords}
            self.assertEqual(widths, {expected_scale})
            self.assertEqual(heights, {expected_scale})

            min_x = min(x0 for x0, _, _, _ in coords)
            min_y = min(y0 for _, y0, _, _ in coords)
            max_x = max(x1 for _, _, x1, _ in coords)
            max_y = max(y1 for _, _, _, y1 in coords)
            self.assertEqual(min_x, expected_quiet)
            self.assertEqual(min_y, expected_quiet)
            self.assertEqual(cw - max_x, expected_quiet)
            self.assertEqual(ch - max_y, expected_quiet)

            # Expired greying preserves exact layout
            app.pair_panel.expired = True
            app.pair_panel._draw()
            fills = {canvas.itemcget(item, "fill") for item in canvas.find_all()}
            self.assertEqual(fills, {"#c8c8c8"})
        finally:
            c.stop()
            root.destroy()


if __name__ == "__main__":
    unittest.main()
