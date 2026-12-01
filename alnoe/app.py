"""Plain Tkinter front door for Ohm1 PC and its Start-menu shortcut."""
from __future__ import annotations

import argparse
import base64
import ctypes
import math
import os
import subprocess
import sys
import traceback
import time
from pathlib import Path
from typing import Any, Callable, Optional

if os.name == "nt":
    from ctypes import wintypes

try:
    import tkinter as tk
    import tkinter.font as tkfont
    from tkinter import filedialog, messagebox
    HAVE_TK = True
except ModuleNotFoundError:
    tk = None  # type: ignore[assignment]
    tkfont = None  # type: ignore[assignment]
    filedialog = None  # type: ignore[assignment]
    messagebox = None  # type: ignore[assignment]
    HAVE_TK = False

from alnoe.app_core import AppController
from alnoe.permissions import describe as describe_permissions, describe_agy, run_hint


SURFACE = "#0B0E14"
SURFACE_2 = "#121722"
SURFACE_3 = "#1A2130"
TEXT = "#E6EDF3"
DIM = "#9AA6B6"
FAINT = "#5E6B7D"
BORDER = "#232B3A"
OK = "#3FB950"
DANGER = "#F2555A"
FONT_FOLDER = Path(__file__).resolve().parent / "assets" / "fonts"


def _read_xrdb() -> Optional[str]:
    try:
        return subprocess.run(["xrdb", "-query"], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def detect_ui_scale(*, os_name: Optional[str] = None, xrdb_output: Any = ..., env: Optional[dict] = None) -> float:
    """How much bigger to draw than 96 DPI. Windows: always 1.0 (unchanged). Linux: the desktop's own scale.

    Every size in this window is in pixels, and Tk stays at 96 DPI under Xwayland. On a 2880x1800 laptop panel
    GNOME asks X apps for Xft.dpi 192 (2x), so unscaled text came out at half size (2026-11-28).
    Order: OHM1_UI_SCALE (the person's override) > Xft.dpi / 96 > GDK_SCALE > 1.0, clamped to 1.0-3.0.
    """
    if (os.name if os_name is None else os_name) == "nt":
        return 1.0
    env = os.environ if env is None else env

    def clamp(v: float) -> float:
        return max(1.0, min(3.0, round(v, 2)))

    raw = str(env.get("OHM1_UI_SCALE") or "").strip()
    if raw:
        try:
            return clamp(float(raw))
        except ValueError:
            pass
    out = _read_xrdb() if xrdb_output is ... else xrdb_output
    for line in (out or "").splitlines():
        name, _, value = line.partition(":")
        if name.strip() == "Xft.dpi":
            try:
                return clamp(float(value.strip()) / 96.0)
            except ValueError:
                break
    try:
        return clamp(float(str(env.get("GDK_SCALE") or "").strip()))
    except ValueError:
        return 1.0


_UI_SCALE = 1.0


def _s(n: float) -> int:
    """A pixel size at the desktop's scale (set once in main())."""
    return int(round(n * _UI_SCALE))


def register_fonts(folder) -> list[str]:
    """Privately register bundled fonts, then report the current Tk font families."""
    if os.name == "nt":
        try:
            gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
            add_font = gdi32.AddFontResourceExW
            add_font.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID]
            add_font.restype = wintypes.INT
            for path in sorted(Path(folder).resolve().glob("*.ttf")):
                add_font(str(path), 0x10, 0)
        except (AttributeError, OSError):
            pass
    root = getattr(tk, "_default_root", None)
    if root is None:
        return []
    try:
        return list(tkfont.families(root))
    except tk.TclError:
        return []


def shortcut_path() -> Path:
    roaming = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    return roaming / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Ohm1 PC.lnk"


def _ps_literal(value: Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def install_shortcut(python_exe, repo_dir) -> Path:
    pythonw = Path(python_exe)
    if pythonw.name.lower() == "python.exe":
        pythonw = pythonw.with_name("pythonw.exe")
    destination = shortcut_path()
    script = "\n".join(
        [
            "$shell = New-Object -ComObject WScript.Shell",
            f"$shortcut = $shell.CreateShortcut({_ps_literal(destination)})",
            f"$shortcut.TargetPath = {_ps_literal(pythonw)}",
            "$shortcut.Arguments = '-m alnoe.app'",
            f"$shortcut.WorkingDirectory = {_ps_literal(Path(repo_dir))}",
            "$shortcut.Description = 'Ohm1 PC'",
            "$shortcut.Save()",
        ]
    )
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        check=True,
        capture_output=True,
        text=True,
    )
    return destination


def uninstall_shortcut() -> Path:
    destination = shortcut_path()
    try:
        destination.unlink()
    except FileNotFoundError:
        pass
    return destination


PAIR_QR_MAX_BOX = 240
QUIET_ZONE_MODULES = 4


def qr_layout(modules: int, max_box: int, quiet_modules: int = QUIET_ZONE_MODULES) -> tuple[int, int, int]:
    """Return (module_px, canvas_side_px, quiet_offset_px) for a 4-module quiet zone."""
    total = modules + 2 * quiet_modules
    scale = max(1, max_box // total)
    side = total * scale
    offset = quiet_modules * scale
    return scale, side, offset


class PairDialog:
    def __init__(self, parent: tk.Misc, controller: AppController) -> None:
        self.controller = controller
        self.original_phone_ids = {phone["device_id"] for phone in controller.phones()}
        self.expires_at = 0.0
        self.matrix: list[list[bool]] = []
        self.expired = False
        self.closed = False
        self.top = tk.Toplevel(parent)
        self.top.title("Pair a phone")
        self.top.configure(background=SURFACE)
        self.top.resizable(False, False)
        _style_window(self.top)
        self.top.protocol("WM_DELETE_WINDOW", self.close)
        families = set(register_fonts(FONT_FOLDER))
        ui_family = "Inter Tight" if "Inter Tight" in families else "Segoe UI"
        title_font = tkfont.Font(root=self.top, family=ui_family, size=-_s(15), weight="bold")
        body_font = tkfont.Font(root=self.top, family=ui_family, size=-_s(13))
        button_font = tkfont.Font(root=self.top, family=ui_family, size=-_s(12), weight="bold")
        frame = tk.Frame(self.top, background=SURFACE, padx=18, pady=18)
        frame.pack()
        tk.Label(frame, text="Pair a phone", background=SURFACE, foreground=TEXT, font=title_font).pack()
        self.canvas = tk.Canvas(
            frame, width=340, height=340, background="white", highlightthickness=0, borderwidth=0
        )
        self.canvas.pack(pady=(10, 0))
        self.countdown = tk.Label(frame, text="", background=SURFACE, foreground=DIM, font=body_font)
        self.countdown.pack(pady=(10, 10))
        self.new_code_button = tk.Button(
            frame,
            text="New code",
            command=self.new_code,
            background=TEXT,
            foreground=SURFACE,
            activebackground=TEXT,
            activeforeground=SURFACE,
            disabledforeground=FAINT,
            font=button_font,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            padx=12,
            pady=6,
            cursor="hand2",
        )
        self.new_code_button.pack()
        self.new_code()
        self.top.after(250, self._tick)

    def new_code(self) -> None:
        try:
            code = self.controller.new_pair_code()
        except Exception as exc:
            messagebox.showerror("Pair a phone", str(exc), parent=self.top)
            return
        self.matrix = code["matrix"]
        self.expires_at = float(code["expires_at"])
        self.expired = False
        self._draw(expired=False)
        self._update_countdown()

    def _draw(self, *, expired: bool) -> None:
        self.canvas.delete("all")
        if not self.matrix:
            return
        scale, side, offset = qr_layout(len(self.matrix), 340)
        self.canvas.configure(width=side, height=side, background="white")
        colour = "#c8c8c8" if expired else "black"
        for y, row in enumerate(self.matrix):
            for x, dark in enumerate(row):
                if dark:
                    left = offset + x * scale
                    top = offset + y * scale
                    self.canvas.create_rectangle(left, top, left + scale, top + scale, fill=colour, width=0)

    def _update_countdown(self) -> None:
        seconds = max(0, math.ceil(self.expires_at - time.time()))
        self.countdown.configure(text=f"Code expires in {seconds} seconds")

    def _tick(self) -> None:
        if self.closed:
            return
        remaining = self.expires_at - time.time()
        if remaining <= 0:
            if not self.expired:
                self.expired = True
                self._draw(expired=True)
            self.countdown.configure(text="Expired - tap New code")
        else:
            self._update_countdown()
        try:
            current_phone_ids = {phone["device_id"] for phone in self.controller.phones()}
        except Exception:
            current_phone_ids = self.original_phone_ids
        if current_phone_ids - self.original_phone_ids:
            self.close()
            return
        self.top.after(250, self._tick)

    def close(self) -> None:
        self.closed = True
        self.top.destroy()


class PairPanel:
    def __init__(
        self,
        parent: tk.Misc,
        controller: AppController,
        root: tk.Tk,
        body_font: tkfont.Font,
        title_font: tkfont.Font,
        mono_font: tkfont.Font,
    ) -> None:
        self.controller = controller
        self.root = root
        self.matrix: list[list[bool]] = []
        self.expires_at = 0.0
        self.expired = False
        self.running = False
        self.outer = tk.Frame(parent, background=BORDER, padx=1, pady=1)
        inner = tk.Frame(self.outer, background=SURFACE, padx=12, pady=12)
        inner.pack(fill="both", expand=True)
        self.inner = inner
        self.stopped_label = tk.Label(
            inner,
            text="Start Ohm1 to pair a phone",
            background=SURFACE,
            foreground=DIM,
            font=body_font,
            pady=20,
        )
        self.running_frame = tk.Frame(inner, background=SURFACE)
        self.canvas = tk.Canvas(
            self.running_frame,
            width=PAIR_QR_MAX_BOX,
            height=PAIR_QR_MAX_BOX,
            background="white",
            highlightthickness=0,
            borderwidth=0,
        )
        self.canvas.pack(pady=(0, 10))
        footer = tk.Frame(self.running_frame, background=SURFACE)
        footer.pack(fill="x")
        copy = tk.Frame(footer, background=SURFACE)
        copy.pack(side="left", fill="x", expand=True)
        tk.Label(
            copy,
            text="Pair a phone",
            background=SURFACE,
            foreground=TEXT,
            font=title_font,
        ).pack(anchor="w")
        self.countdown = tk.Label(
            copy,
            text="New code ready",
            background=SURFACE,
            foreground=DIM,
            font=body_font,
        )
        self.countdown.pack(anchor="w", pady=(2, 0))
        self.new_code_button = tk.Button(
            footer,
            text="New code",
            command=self.new_code,
            background=TEXT,
            foreground=SURFACE,
            activebackground=TEXT,
            activeforeground=SURFACE,
            disabledforeground=FAINT,
            font=mono_font,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            padx=12,
            pady=6,
            cursor="hand2",
        )
        self.new_code_button.pack(side="right", anchor="s")
        self.set_running(False)

    def set_running(self, running: bool) -> None:
        self.running = running
        if running:
            self.stopped_label.pack_forget()
            self.running_frame.pack(fill="x")
            return
        self.matrix = []
        self.expires_at = 0.0
        self.canvas.delete("all")
        self.running_frame.pack_forget()
        self.stopped_label.pack(fill="x")

    def new_code(self) -> None:
        if not self.controller.status()["running"]:
            return
        try:
            code = self.controller.new_pair_code()
        except Exception as exc:
            messagebox.showerror("Pair a phone", str(exc), parent=self.root)
            return
        self.matrix = code["matrix"]
        self.expires_at = float(code["expires_at"])
        self.expired = False
        self._draw()
        self.tick()

    def _draw(self) -> None:
        self.canvas.delete("all")
        if not self.matrix:
            return
        scale, side, offset = qr_layout(len(self.matrix), PAIR_QR_MAX_BOX)
        self.canvas.configure(width=side, height=side, background="white")
        colour = "#c8c8c8" if self.expired else "black"
        for y, row in enumerate(self.matrix):
            for x, dark in enumerate(row):
                if dark:
                    left = offset + x * scale
                    top = offset + y * scale
                    self.canvas.create_rectangle(left, top, left + scale, top + scale, fill=colour, width=0)

    def tick(self) -> None:
        if not self.running or not self.expires_at:
            return
        seconds = max(0, math.ceil(self.expires_at - time.time()))
        if seconds <= 0:
            if not self.expired:
                self.expired = True
                self._draw()
            self.countdown.configure(text="Expired - tap New code")
        else:
            self.countdown.configure(text=f"Scan in Ohm1 · {seconds // 60}:{seconds % 60:02d} left")


class PermissionsDialog:
    """First-run and Settings -> Permissions dialog."""

    def __init__(
        self,
        parent: tk.Misc,
        controller: AppController,
        fonts: dict[str, tkfont.Font],
        *,
        on_saved: Optional[Callable[[], None]] = None,
    ) -> None:
        self.controller = controller
        self.on_saved = on_saved
        self.top = tk.Toplevel(parent)
        self.top.title("Choose what Ohm1 may do")
        self.top.configure(background=SURFACE)
        self.top.transient(parent)
        self.top.resizable(True, True)
        _style_window(self.top)

        current = controller.permissions()
        # The button sits in a footer outside the scroll area, so it is always on screen however many
        # sections there are (seven since Sprint 30 - taller than a laptop screen at desktop scale).
        footer = tk.Frame(self.top, background=SURFACE, padx=18, pady=10)
        footer.pack(side="bottom", fill="x")
        body = tk.Frame(self.top, background=SURFACE)
        body.pack(side="top", fill="both", expand=True)
        canvas = tk.Canvas(body, background=SURFACE, highlightthickness=0, borderwidth=0)
        scrollbar = tk.Scrollbar(body, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        outer = tk.Frame(canvas, background=SURFACE, padx=18, pady=16)
        window_id = canvas.create_window((0, 0), window=outer, anchor="nw")
        outer.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window_id, width=e.width))

        def _wheel(event: Any) -> None:
            if getattr(event, "num", None) == 4:
                canvas.yview_scroll(-1, "units")
            elif getattr(event, "num", None) == 5:
                canvas.yview_scroll(1, "units")
            elif event.delta:
                canvas.yview_scroll(int(-event.delta / 120) or (-1 if event.delta > 0 else 1), "units")

        self.top.bind("<MouseWheel>", _wheel)        # Windows / macOS
        self.top.bind("<Button-4>", _wheel)          # Linux (X11) wheel up
        self.top.bind("<Button-5>", _wheel)          # Linux (X11) wheel down
        self._canvas = canvas
        self._outer = outer

        self.vars: dict[str, tk.StringVar] = {}
        self.value_maps: dict[str, dict[str, Any]] = {}
        for section in describe_permissions() + describe_agy():
            key = section["key"]
            tk.Label(
                outer,
                text=section["question"],
                background=SURFACE,
                foreground=TEXT,
                font=fonts["pair_title"],
                anchor="w",
            ).pack(fill="x", pady=(8, 2))
            var = tk.StringVar()
            val_map: dict[str, Any] = {}
            cur_val = self._current_value(current, key)
            for opt in section["options"]:
                token = str(opt["value"])
                val_map[token] = opt["value"]
                tk.Radiobutton(
                    outer,
                    text=opt["label"],
                    value=token,
                    variable=var,
                    font=fonts["body_large"],
                    background=SURFACE,
                    foreground=TEXT,
                    activebackground=SURFACE,
                    activeforeground=TEXT,
                    selectcolor=SURFACE_3,
                    highlightthickness=0,
                    borderwidth=0,
                    anchor="w",
                ).pack(fill="x", padx=(6, 0))
                tk.Label(
                    outer,
                    text=opt["line"],
                    background=SURFACE,
                    foreground=DIM,
                    font=fonts["body"],
                    wraplength=_s(390),
                    justify="left",
                    anchor="w",
                ).pack(fill="x", padx=(24, 0), pady=(0, 3))
            var.set(str(cur_val))
            self.vars[key] = var
            self.value_maps[key] = val_map

        tk.Button(
            footer,
            text="Use these",
            command=self._save,
            background=TEXT,
            foreground=SURFACE,
            activebackground=TEXT,
            activeforeground=SURFACE,
            font=fonts["button"],
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            padx=14,
            pady=7,
            cursor="hand2",
        ).pack(anchor="w", pady=(0, 4))
        tk.Label(
            footer,
            text="Changes take effect on the next Start.",
            background=SURFACE,
            foreground=DIM,
            font=fonts["body"],
            anchor="w",
        ).pack(fill="x")
        # Size to the content, but never taller than 85% of the screen (the rest scrolls).
        self.top.update_idletasks()
        want_h = outer.winfo_reqheight() + footer.winfo_reqheight()
        max_h = int(self.top.winfo_screenheight() * 0.85)
        width = outer.winfo_reqwidth() + scrollbar.winfo_reqwidth()
        self.top.geometry(f"{width}x{min(want_h, max_h)}")
        self.top.protocol("WM_DELETE_WINDOW", self.top.destroy)
        self.top.grab_set()

    @staticmethod
    def _current_value(perms: dict, key: str) -> Any:
        if key == "reach":
            return perms["reach"]
        if key == "agents.codex":
            return perms["agents"]["codex"]
        if key == "agents.claude":
            return perms["agents"]["claude"]
        if key == "agent_messages":
            return perms["agent_messages"]
        if key == "phone_types_into_agy":
            return perms["phone_types_into_agy"]
        if key == "agy.use":
            return perms.get("agy", {}).get("use", "off")
        if key == "agy.freedom":
            return perms.get("agy", {}).get("freedom", "changes")
        return None

    def _save(self) -> None:
        picked = {
            "reach": self.value_maps["reach"][self.vars["reach"].get()],
            "agents": {
                "codex": self.value_maps["agents.codex"][self.vars["agents.codex"].get()],
                "claude": self.value_maps["agents.claude"][self.vars["agents.claude"].get()],
            },
            "agent_messages": self.value_maps["agent_messages"][self.vars["agent_messages"].get()],
            "phone_types_into_agy": self.value_maps["phone_types_into_agy"][self.vars["phone_types_into_agy"].get()],
            "agy": {
                "use": self.value_maps["agy.use"][self.vars["agy.use"].get()],
                "freedom": self.value_maps["agy.freedom"][self.vars["agy.freedom"].get()],
            },
        }
        self.controller.set_permissions(picked)
        if self.on_saved is not None:
            self.on_saved()
        self.top.destroy()


class Ohm1App:
    def __init__(self, root: tk.Tk, controller: AppController) -> None:
        self.root = root
        self.controller = controller
        self.pair_dialog: Optional[PairDialog] = None
        self.phone_signature: Optional[list[tuple]] = None
        self.refresh_ticks = 0
        families = set(register_fonts(FONT_FOLDER))
        ui_family = "Inter Tight" if "Inter Tight" in families else "Segoe UI"
        mono_family = "JetBrains Mono" if "JetBrains Mono" in families else "Consolas"
        for default_name in ("TkDefaultFont", "TkTextFont", "TkHeadingFont", "TkMenuFont"):
            tkfont.nametofont(default_name, root=root).configure(family=ui_family)
        self.fonts = {
            "body": tkfont.Font(root=root, family=ui_family, size=-_s(12)),
            "body_large": tkfont.Font(root=root, family=ui_family, size=-_s(13)),
            "button": tkfont.Font(root=root, family=ui_family, size=-_s(12), weight="bold"),
            "status": tkfont.Font(root=root, family=ui_family, size=-_s(32), weight="bold"),
            "pair_title": tkfont.Font(root=root, family=ui_family, size=-_s(15), weight="bold"),
            "mono": tkfont.Font(root=root, family=mono_family, size=-_s(11)),
            "mono_bold": tkfont.Font(root=root, family=mono_family, size=-_s(12), weight="bold"),
            "label": tkfont.Font(root=root, family=mono_family, size=-_s(11), weight="bold"),
        }
        self.root.title("Ohm1 PC")
        self.root.configure(background=SURFACE)
        self.root.geometry(f"{_s(400)}x{_s(760)}")
        self.root.minsize(_s(400), _s(680))
        self.root.resizable(False, True)
        _style_window(self.root)
        self.root.protocol("WM_DELETE_WINDOW", self._close_window)

        settings = controller.settings()
        self.status_text = tk.StringVar(value="Stopped")
        self.connection_text = tk.StringVar(value="")
        self.project_text = tk.StringVar(value=settings["project_dir"] or "(not selected)")
        self.mode_text = tk.StringVar(value=settings["mode"])

        outer = tk.Frame(root, background=SURFACE, padx=18, pady=18)
        outer.pack(fill="both", expand=True)
        status_row = tk.Frame(outer, background=SURFACE)
        status_row.pack(fill="x")
        self.status_dot = tk.Canvas(
            status_row, width=12, height=12, background=SURFACE, highlightthickness=0, borderwidth=0
        )
        self.status_dot.pack(side="left", padx=(0, 10))
        self.status_dot_circle = self.status_dot.create_oval(0, 0, 12, 12, fill=FAINT, width=0)
        self._label(status_row, style="status", textvariable=self.status_text).pack(side="left")
        self.stop_button = self._button(status_row, "Stop", self.stop)
        self.start_button = self._button(status_row, "Start", self.start)
        self._label(outer, style="body_large", colour=DIM, textvariable=self.connection_text, anchor="w").pack(
            fill="x", pady=(2, 0)
        )
        self.safest_notice = tk.StringVar(value="")
        self.safest_label = self._label(
            outer,
            style="body",
            colour=DIM,
            textvariable=self.safest_notice,
            wraplength=_s(364),
            justify="left",
            anchor="w",
        )
        self.safest_label.pack(fill="x", pady=(4, 0))
        settings_row = tk.Frame(outer, background=SURFACE)
        settings_row.pack(fill="x", pady=(6, 0))
        self.permissions_button = self._button(settings_row, "Settings → Permissions", self.open_permissions)
        self.permissions_button.pack(side="left")

        self.pair_panel = PairPanel(
            outer, controller, root, self.fonts["body_large"], self.fonts["pair_title"], self.fonts["button"]
        )
        self.pair_panel.outer.pack(fill="x", pady=(14, 0))

        self._label(outer, "PROJECT FOLDER", style="label", colour=DIM, anchor="w").pack(fill="x", pady=(14, 6))
        project_row = tk.Frame(outer, background=SURFACE)
        project_row.pack(fill="x")
        self._label(
            project_row, style="mono", textvariable=self.project_text, anchor="w", justify="left", wraplength=_s(270)
        ).pack(side="left", fill="x", expand=True)
        self.change_button = self._button(project_row, "Change…", self.change_project)
        self.change_button.pack(side="right", padx=(8, 0))

        self._label(outer, "ROUTE", style="label", colour=DIM, anchor="w").pack(fill="x", pady=(14, 6))
        route_row = tk.Frame(outer, background=SURFACE)
        route_row.pack(fill="x")
        radio_options = {
            "font": self.fonts["body_large"],
            "background": SURFACE,
            "foreground": TEXT,
            "activebackground": SURFACE,
            "activeforeground": TEXT,
            "selectcolor": SURFACE_3,
            "disabledforeground": FAINT,
            "highlightthickness": 0,
            "borderwidth": 0,
            "variable": self.mode_text,
            "command": self.change_mode,
        }
        self.tailscale_radio = tk.Radiobutton(
            route_row, text="Tailscale", value="tailscale", **radio_options
        )
        self.tailscale_radio.pack(side="left")
        self.local_radio = tk.Radiobutton(
            route_row, text="This PC only", value="local", **radio_options
        )
        self.local_radio.pack(side="left", padx=(12, 0))
        self._label(
            outer,
            "This PC only works over the USB cable, and antivirus web protection can block it. "
            "Use Tailscale to reach the PC from anywhere.",
            colour=DIM,
            wraplength=_s(364),
            justify="left",
        ).pack(fill="x", pady=(4, 0))

        self._label(outer, "PAIRED PHONES", style="label", colour=DIM, anchor="w").pack(fill="x", pady=(14, 6))
        self.phones_frame = tk.Frame(outer, background=SURFACE)
        self.phones_frame.pack(fill="both", expand=True)
        self.refresh()
        if controller.status()["running"]:
            self.pair_panel.new_code()
        self.root.after(250, self._periodic_refresh)
        self.root.after(500, self._autostart_tick, 0)
        if not controller.permissions().get("chosen"):
            self.root.after(50, self.open_permissions)

    AUTOSTART_RETRY_MS = 10_000
    AUTOSTART_TRIES = 30  # about 5 minutes: Tailscale can come up well after login

    def _autostart_tick(self, attempt: int) -> None:
        """Left running last time: start again on launch. No pairing code is shown - nobody may be at the screen."""
        started, error = self.controller.try_autostart()
        self.refresh()
        if started or error is None:
            return
        if attempt + 1 < self.AUTOSTART_TRIES:
            self.status_text.set(f"Starting... waiting ({error})")
            self.root.after(self.AUTOSTART_RETRY_MS, self._autostart_tick, attempt + 1)
        else:
            self.status_text.set(f"Could not start: {error}")

    def _label(self, parent, text="", *, style="body", colour=TEXT, **kwargs):
        return tk.Label(
            parent,
            text=text,
            background=SURFACE,
            foreground=colour,
            font=self.fonts[style],
            **kwargs,
        )

    def _button(self, parent, text, command, *, solid=False):
        return tk.Button(
            parent,
            text=text,
            command=command,
            background=TEXT if solid else SURFACE,
            foreground=SURFACE if solid else TEXT,
            activebackground=SURFACE_3 if not solid else TEXT,
            activeforeground=TEXT if not solid else SURFACE,
            disabledforeground=FAINT,
            font=self.fonts["button"],
            relief="flat" if solid else "solid",
            borderwidth=0 if solid else 1,
            highlightthickness=0,
            padx=12,
            pady=6,
            cursor="hand2",
        )
    def start(self) -> None:
        started = False
        try:
            self.controller.start()
            started = True
            self.controller.set_autostart(True)
        except Exception as exc:
            messagebox.showerror("Ohm1 PC", str(exc), parent=self.root)
        self.refresh()
        if started:
            self.pair_panel.new_code()

    def stop(self) -> None:
        try:
            self.controller.set_autostart(False)
            self.controller.stop()
        except Exception as exc:
            messagebox.showerror("Ohm1 PC", str(exc), parent=self.root)
        self.refresh()

    def change_project(self) -> None:
        selected = filedialog.askdirectory(parent=self.root, title="Project folder")
        if not selected:
            return
        try:
            self.controller.set_project_dir(selected)
        except Exception as exc:
            messagebox.showerror("Project folder", str(exc), parent=self.root)
        self.refresh()

    def change_mode(self) -> None:
        try:
            self.controller.set_mode(self.mode_text.get())
        except Exception as exc:
            messagebox.showerror("Route", str(exc), parent=self.root)
            self.mode_text.set(self.controller.settings()["mode"])
        self.refresh()

    def open_permissions(self) -> None:
        PermissionsDialog(self.root, self.controller, self.fonts, on_saved=self.refresh)

    def pair_phone(self) -> None:
        if self.pair_dialog is not None and self.pair_dialog.top.winfo_exists():
            self.pair_dialog.top.lift()
            return
        self.pair_dialog = PairDialog(self.root, self.controller)

    def remove_phone(self, phone: dict) -> None:
        name = phone["device_name"]
        prompt = f"Remove {name}? It will stop working immediately."
        if not messagebox.askyesno("Remove phone", prompt, parent=self.root):
            return
        try:
            self.controller.remove_phone(phone["device_id"])
        except Exception as exc:
            messagebox.showerror("Remove phone", str(exc), parent=self.root)
        self.refresh()

    def _refresh_phones(self) -> None:
        phones = self.controller.phones()
        signature = [tuple(phone.items()) for phone in phones]
        if signature == self.phone_signature:
            return
        self.phone_signature = signature
        for child in self.phones_frame.winfo_children():
            child.destroy()
        if not phones:
            self._label(self.phones_frame, "No paired phones.", colour=DIM).pack(anchor="w", pady=8)
            return
        for phone in phones:
            tk.Frame(self.phones_frame, background=BORDER, height=1).pack(fill="x")
            row = tk.Frame(self.phones_frame, background=SURFACE, padx=0, pady=8)
            row.pack(fill="x")
            copy = tk.Frame(row, background=SURFACE)
            copy.pack(side="left", fill="x", expand=True)
            self._label(copy, phone["device_name"], style="body_large").pack(anchor="w")
            seen = str(phone["last_seen"])
            clock = seen.rsplit(" ", 1)[-1]
            if len(clock) != 5 or clock[2] != ":":
                clock = seen
            self._label(copy, f"last seen {clock}", style="mono", colour=DIM).pack(anchor="w", pady=(2, 0))
            tk.Button(
                row,
                text="Remove",
                command=lambda item=phone: self.remove_phone(item),
                background=SURFACE,
                foreground=DANGER,
                activebackground=SURFACE,
                activeforeground=DANGER,
                font=self.fonts["button"],
                relief="flat",
                borderwidth=0,
                highlightthickness=0,
                padx=4,
                pady=4,
                cursor="hand2",
            ).pack(side="right")
    def refresh(self) -> None:
        status = self.controller.status()
        perms = self.controller.permissions()
        running = status["running"]
        self.status_text.set("Running" if running else "Stopped")
        if perms.get("chosen"):
            self.safest_notice.set("")
        else:
            self.safest_notice.set(
                "Using the safest settings — your phone can't connect yet. Settings → Permissions to change."
            )
        if status["mode"] == "tailscale":
            self.connection_text.set("Tailscale · phones can reach this PC from anywhere")
        else:
            self.connection_text.set("This PC only · works over the USB cable")
        self.status_dot.itemconfigure(self.status_dot_circle, fill=OK if running else FAINT)
        self.project_text.set(status["project_dir"] or "(not selected)")
        self.mode_text.set(status["mode"])
        editable = tk.DISABLED if running else tk.NORMAL
        self.start_button.configure(state=editable)
        self.stop_button.configure(state=tk.NORMAL if running else tk.DISABLED)
        self.change_button.configure(state=editable)
        self.tailscale_radio.configure(state=editable)
        self.local_radio.configure(state=editable)
        self.start_button.pack_forget()
        self.stop_button.pack_forget()
        if running:
            self.stop_button.pack(side="right")
        else:
            self.start_button.pack(side="right")
        self.pair_panel.set_running(running)
        self._refresh_phones()

    def _periodic_refresh(self) -> None:
        self.pair_panel.tick()
        self.refresh_ticks = (self.refresh_ticks + 1) % 4
        if self.refresh_ticks == 0:
            self.refresh()
        self.root.after(250, self._periodic_refresh)
    def _close_window(self) -> None:
        if not self.controller.status()["running"]:
            self.root.destroy()
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Ohm1 PC")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        _style_window(dialog)
        tk.Label(dialog, text="Stop Ohm1? Your phone will disconnect.", padx=16, pady=16).pack()
        buttons = tk.Frame(dialog, padx=12, pady=12)
        buttons.pack()

        def stop_and_close() -> None:
            try:
                self.controller.set_autostart(False)
                self.controller.stop()
            except Exception as exc:
                messagebox.showerror("Ohm1 PC", str(exc), parent=dialog)
                return
            dialog.destroy()
            self.root.destroy()

        def keep_running() -> None:
            dialog.destroy()
            self.root.iconify()

        tk.Button(buttons, text="Stop", command=stop_and_close).pack(side="left", padx=4)
        tk.Button(buttons, text="Keep running in the taskbar", command=keep_running).pack(side="left", padx=4)
        dialog.protocol("WM_DELETE_WINDOW", keep_running)
        dialog.grab_set()


LOG_LIMIT_BYTES = 1_000_000
ICON = Path(__file__).resolve().parent / "assets" / "ohm1.ico"


def _style_window(win) -> Optional[int]:
    """Dark Windows title bar (DWMWA_USE_IMMERSIVE_DARK_MODE = 20) and the Ohm1 icon instead of Tk's feather."""
    try:
        if ICON.exists():
            win.iconbitmap(default=str(ICON))
    except Exception:
        pass
    if os.name != "nt":
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetParent.argtypes = [wintypes.HWND]
        user32.GetParent.restype = wintypes.HWND
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        dwmapi.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, wintypes.LPCVOID, wintypes.DWORD]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        was_mapped = bool(win.winfo_ismapped())
        win.update_idletasks()
        hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()
        on = ctypes.c_int(1)
        hr = int(dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), ctypes.sizeof(on)))
        if hr != 0:
            hr = int(dwmapi.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(on), ctypes.sizeof(on)))
        # Match caption bar (#0B0E14) and title text (#E6EDF3) in Windows 11 COLORREF (0x00BBGGRR)
        caption_bgr = ctypes.c_int(0x00140E0B)
        text_bgr = ctypes.c_int(0x00F3EDE6)
        dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption_bgr), ctypes.sizeof(caption_bgr))
        dwmapi.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(text_bgr), ctypes.sizeof(text_bgr))
        user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)
        if was_mapped:
            win.withdraw()
            win.update_idletasks()
            win.deiconify()
        return hr
    except Exception:
        return None


def setup_logging(state_dir: Path) -> Path:
    """Send everything the app and its in-process server print, and any crash, to a log file, written at once.

    A Start-menu launch runs under pythonw with no console, so without this a failure leaves no trace (found in
    the 16b Fold test). An over-size log is rotated to .1 when the app starts."""
    from alnoe.tls import private_dir
    private_dir(state_dir)                      # first thing the window does: make the folder private
    log_dir = Path(state_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "ohm1-pc.log"
    if log_path.exists() and log_path.stat().st_size > LOG_LIMIT_BYTES:
        os.replace(log_path, log_path.with_name(log_path.name + ".1"))
    stream = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
    stream.write(f"--- Ohm1 PC started {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
    sys.stdout = stream
    sys.stderr = stream

    def _log_crash(exc_type, exc, tb):
        traceback.print_exception(exc_type, exc, tb, file=stream)
        stream.flush()

    sys.excepthook = _log_crash
    return log_path


def main() -> None:
    if not HAVE_TK:
        print(
            "Ohm1 PC window needs tkinter. Install it: sudo apt install python3-tk\n"
            "Or run headless in the terminal: python3 -m alnoe setup && python3 -m alnoe",
            file=sys.stderr,
        )
        raise SystemExit(2)
    parser = argparse.ArgumentParser(description="Ohm1 PC")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--install-shortcut", action="store_true")
    actions.add_argument("--uninstall-shortcut", action="store_true")
    args = parser.parse_args()
    repo_dir = Path(__file__).resolve().parent.parent
    if args.install_shortcut:
        print(install_shortcut(sys.executable, repo_dir))
        return
    if args.uninstall_shortcut:
        print(uninstall_shortcut())
        return
    state_dir = Path.home() / ".ohm-alnoe"
    setup_logging(state_dir)
    register_fonts(FONT_FOLDER)
    global _UI_SCALE
    _UI_SCALE = detect_ui_scale()
    root = tk.Tk()
    if _UI_SCALE != 1.0:
        root.tk.call("tk", "scaling", _UI_SCALE * 96.0 / 72.0)   # Tk's own point-sized defaults follow too
    root.report_callback_exception = lambda *exc: sys.excepthook(*exc)     # errors inside Tk callbacks too
    Ohm1App(root, AppController(state_dir))
    root.mainloop()


if __name__ == "__main__":
    main()
