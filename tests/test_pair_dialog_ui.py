"""Checks inline QR sizing and pair dialog dark design tokens."""
from __future__ import annotations

import os

import json
import tempfile
import unittest
from pathlib import Path

try:
    import tkinter as tk
    from alnoe.app import DIM, Ohm1App, PAIR_QR_MAX_BOX, PairDialog, SURFACE, TEXT, qr_layout
    HAVE_TK = True
except ModuleNotFoundError:
    tk = None  # type: ignore[assignment]
    HAVE_TK = False
# Tk installed is not enough: over SSH / on a server there is no screen and Tk() raises TclError.
HAVE_TK = HAVE_TK and (os.name == "nt" or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")))

from alnoe.app_core import AppController
from alnoe.vendor.qrcodegen import QrCode


def _sample_260_char_payload() -> str:
    payload = {
        "v": 1,
        "base_url": "https://192.0.2.10:65535",
        "server_id": "pc_" + "a" * 32,
        "bootstrap_nonce": "b" * 32,
        "tls_pin": "c" * 64,
        "expires_at": 1800000000.0,
    }
    raw = json.dumps(payload, separators=(",", ":"))
    if len(raw) < 260:
        payload["pad"] = "x" * (260 - len(raw) - 9)
        raw = json.dumps(payload, separators=(",", ":"))
    return raw[:260]


@unittest.skipUnless(HAVE_TK, "needs tkinter and a display")
class TestSprint19UI(unittest.TestCase):
    def test_inline_qr_scale_at_least_3px_for_260_char_payload(self):
        payload = _sample_260_char_payload()
        self.assertEqual(len(payload), 260)
        qr = QrCode.encode_text(payload, QrCode.Ecc.MEDIUM)
        scale, side, offset = qr_layout(qr.get_size(), PAIR_QR_MAX_BOX)
        self.assertGreaterEqual(scale, 3)
        self.assertEqual(offset, 4 * scale)
        self.assertEqual(side, (qr.get_size() + 8) * scale)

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
            coords = [canvas.coords(item) for item in rects]
            widths = {round(x1 - x0) for x0, y0, x1, y1 in coords}
            self.assertEqual(len(widths), 1)
            self.assertGreaterEqual(next(iter(widths)), 3)
        finally:
            c.stop()
            root.destroy()

    def test_pair_dialog_matches_dark_design_tokens(self):
        c = AppController(Path(tempfile.mkdtemp()), port=0)
        c.set_mode("local")
        root = tk.Tk()
        try:
            app = Ohm1App(root, c)
            app.start()
            dlg = PairDialog(root, c)
            try:
                root.update()
                self.assertEqual(dlg.top.cget("background"), SURFACE)
                self.assertEqual(dlg.countdown.cget("background"), SURFACE)
                self.assertEqual(dlg.countdown.cget("foreground"), DIM)
                self.assertTrue(hasattr(dlg, "new_code_button"))
                self.assertEqual(dlg.new_code_button.cget("background"), TEXT)
                self.assertEqual(dlg.new_code_button.cget("foreground"), SURFACE)
                self.assertEqual(dlg.new_code_button.cget("relief"), "flat")
            finally:
                dlg.close()
        finally:
            c.stop()
            root.destroy()


if __name__ == "__main__":
    unittest.main()
