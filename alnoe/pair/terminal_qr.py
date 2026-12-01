"""Render a QR code for a dark terminal using Unicode half-block characters.

Standard library only (uses the vendored qrcodegen module, ECC MEDIUM).
Light modules and the 4-module quiet zone are drawn with block characters;
dark modules are blank spaces so the code scans cleanly on dark terminals.
"""
from __future__ import annotations

from alnoe.vendor.qrcodegen import QrCode

QUIET_ZONE = 4

_BLOCKS = {
    (False, False): " ",
    (True, False): "▀",
    (False, True): "▄",
    (True, True): "█",
}


def render(text: str, quiet_zone: int = QUIET_ZONE) -> str:
    """Return `text` encoded as a MEDIUM-ECC QR code using two module rows per line."""
    qr = QrCode.encode_text(text, QrCode.Ecc.MEDIUM)
    size = qr.get_size()
    full = size + 2 * quiet_zone

    def is_light(x: int, y: int) -> bool:
        qx = x - quiet_zone
        qy = y - quiet_zone
        if 0 <= qx < size and 0 <= qy < size:
            return not qr.get_module(qx, qy)
        return True

    lines: list[str] = []
    for y in range(0, full, 2):
        has_bottom = (y + 1) < full
        row_chars = [
            _BLOCKS[(is_light(x, y), is_light(x, y + 1) if has_bottom else False)]
            for x in range(full)
        ]
        lines.append("".join(row_chars))
    return "\n".join(lines)
