"""One Ohm1 per port.

On Windows, SO_REUSEADDR lets a second socket bind a port another program is already listening on, and the two then
share incoming connections. A stale Ohm1 kept answering the phone beside a new one that way (live check 11/30). On
Windows we bind with SO_EXCLUSIVEADDRUSE instead, so a second Ohm1 fails to start with "address in use". Elsewhere
SO_REUSEADDR only lets a restart reuse a port still in TIME_WAIT, which is what we want, so it stays.
"""
from __future__ import annotations

import errno
import os
import socket


class OnePortMixin:
    """Put before the http.server class: `class X(OnePortMixin, ThreadingHTTPServer)`."""

    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if os.name == "nt" and exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()


ALREADY_RUNNING_LINE = "Ohm1 is already running on this PC. Close the other Ohm1 first, then press Start."
_IN_USE = {98, 48, 10048}   # EADDRINUSE on Linux, macOS, and WSAEADDRINUSE on Windows


class AlreadyRunning(OSError):
    """Raised by AppController.start. An OSError (errno EADDRINUSE) so `python -m alnoe` still catches it as a port
    conflict; its text is the plain line the window shows."""

    def __init__(self) -> None:
        super().__init__(errno.EADDRINUSE, ALREADY_RUNNING_LINE)

    def __str__(self) -> str:
        return ALREADY_RUNNING_LINE


def is_port_in_use(exc: BaseException) -> bool:
    return isinstance(exc, OSError) and (exc.errno in _IN_USE or getattr(exc, "winerror", None) == 10048)
