"""Headless CLI entry point for Ohm1 (`python -m alnoe`): one command, one scan."""
from __future__ import annotations

import argparse
import errno
import socket
import sys
from pathlib import Path
from typing import Optional, Sequence

from alnoe.app_core import AppController
from alnoe.pair.terminal_qr import render
from alnoe.permissions import ask_agy_in_terminal, ask_in_terminal, ask_project_in_terminal, run_hint
from alnoe.server import tailscale_ipv4

ALREADY_RUNNING_MSG = "Ohm1 is already running on this PC - use its window, or pass --port"
QUIET_SAFEST_MSG = (
    "Using the safest settings - your phone can't connect yet. "
    f"Run '{run_hint()} setup' to change."
)
SCAN_PROMPT = (
    "Scan with the Ohm1 phone app. "
    "Code expires in 60 s - press Enter for a new one, Ctrl+C to stop."
)

_PORT_IN_USE_ERRNOS = {errno.EADDRINUSE, errno.EACCES, 10048, 10013}


def _configure_utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _is_port_listening(host: str, port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.2)
    try:
        return sock.connect_ex((host, port)) == 0
    except OSError:
        return False
    finally:
        sock.close()


def _port_already_held(port: int, mode: str) -> bool:
    if port <= 0:
        return False
    hosts = ["127.0.0.1"]
    if mode == "tailscale":
        try:
            ts_ip = tailscale_ipv4()
            if ts_ip and ts_ip not in hosts:
                hosts.append(ts_ip)
        except RuntimeError:
            pass
    return any(_is_port_listening(host, port) for host in hosts)


def _is_port_conflict(exc: OSError) -> bool:
    return exc.errno in _PORT_IN_USE_ERRNOS or getattr(exc, "winerror", None) in {10048, 10013}


def _print_pair_qr(controller: AppController) -> None:
    code = controller.new_pair_code()
    print(render(code["payload"]), flush=True)
    print(SCAN_PROMPT, flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m alnoe",
        description="Start Ohm1 headless and print a pairing QR code for the phone app.",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=("setup",),
        help="Optional command: 'setup' chooses first-run permissions in the terminal.",
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path.home() / ".ohm-alnoe",
        help="State folder shared with the Ohm1 PC app (default: ~/.ohm-alnoe).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="HTTPS port to listen on (default: 8765).",
    )
    parser.add_argument(
        "--print-qr",
        action="store_true",
        help="Print a pairing QR code on startup (always on; kept for scripts and tests).",
    )
    parser.add_argument(
        "--exit",
        action="store_true",
        help="Start, print status and one pairing QR, then stop and exit 0.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    _configure_utf8_stdout()
    args = build_parser().parse_args(argv)
    controller = AppController(args.state_dir, port=args.port)
    if args.command == "setup":
        chosen = ask_in_terminal()
        chosen["agy"] = ask_agy_in_terminal()
        controller.set_permissions(chosen)
        folder = ask_project_in_terminal(current=controller.settings().get("project_dir"))
        if folder:
            controller.set_project_dir(folder)
        print("Saved Ohm1 permissions.", flush=True)
        return 0
    perms = controller.permissions()
    mode = controller.settings()["mode"]

    if _port_already_held(args.port, mode):
        print(ALREADY_RUNNING_MSG, flush=True)
        return 2

    try:
        status = controller.start()
    except OSError as exc:
        if _is_port_conflict(exc):
            print(ALREADY_RUNNING_MSG, flush=True)
            return 2
        print(f"Could not start Ohm1: {exc}", file=sys.stderr, flush=True)
        return 1
    except RuntimeError as exc:
        print(f"Could not start Ohm1: {exc}", file=sys.stderr, flush=True)
        return 1

    try:
        if not perms.get("chosen"):
            print(QUIET_SAFEST_MSG, flush=True)
        print(f"Ohm1 running ({status['address_kind']}, mode={status['mode']})", flush=True)
        _print_pair_qr(controller)
        if args.exit:
            return 0
        while True:
            try:
                input()
            except EOFError:
                break
            _print_pair_qr(controller)
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        controller.stop()


if __name__ == "__main__":
    raise SystemExit(main())
