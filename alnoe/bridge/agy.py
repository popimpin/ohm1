"""Watch-and-talk bridge for an active Antigravity (agy) IDE session.

Standard library only. Watches the newest conversation transcript under `~/.gemini/antigravity/brain`
and injects phone replies addressed to `agy` into the Antigravity window via ctypes `SendInput`
without touching the clipboard.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import secrets
import sys
import threading
import time
from collections import deque
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

from alnoe.cli.session import scrub_secrets

DEFAULT_BRAIN_DIR = Path.home() / ".gemini" / "antigravity" / "brain"
HONESTY_STATUS = "agy runs its own commands; phone approvals are not available for agy yet."

_DLV_TAG_RE = re.compile(r"\[DLV-[a-zA-Z0-9_-]+\]")
_QUIET_TOOLS = frozenset(
    {
        "read_file",
        "update_focus",
        "update_steps",
        "manage_task",
        "enter_plan_mode",
        "exit_plan_mode",
        "ask_question",
        "list_dir",
        "find_by_name",
        "grep_search",
        "view_file",
        "view_file_outline",
        "view_code_item",
    }
)
_IGNORED_STEP_TYPES = frozenset({"EPHEMERAL_MESSAGE", "SYSTEM_MESSAGE", "CHECKPOINT", "USER_INPUT"})


def _extract_or_add_delivery_tag(text: str) -> tuple[str, str]:
    match = _DLV_TAG_RE.search(text)
    if match:
        return match.group(0), text
    tag = f"[DLV-{secrets.token_hex(5)}]"
    return tag, f"{tag} {text}"


def _find_newest_transcript(brain_dir: Path) -> Optional[Path]:
    if not brain_dir.exists() or not brain_dir.is_dir():
        return None
    newest_path: Optional[Path] = None
    newest_mtime = -1
    try:
        for conv_dir in brain_dir.iterdir():
            if not conv_dir.is_dir():
                continue
            for rel in (
                Path(".system_generated") / "logs" / "transcript.jsonl",
                Path("transcript.jsonl"),
            ):
                candidate = conv_dir / rel
                try:
                    st = candidate.stat()
                except OSError:
                    continue
                if st.st_mtime_ns > newest_mtime:
                    newest_mtime = st.st_mtime_ns
                    newest_path = candidate
    except OSError:
        return newest_path
    return newest_path


def _confirm_delivery_in_transcript(
    brain_dir: Path,
    tag: str,
    send_t0: float,
    timeout: float = 8.0,
) -> bool:
    if not tag or not brain_dir.exists():
        return False
    t_end = time.monotonic() + max(0.5, float(timeout))
    min_mtime = send_t0 - 1.0
    while time.monotonic() < t_end:
        try:
            conv_dirs = [d for d in brain_dir.iterdir() if d.is_dir()]
            conv_dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
            for conv_dir in conv_dirs[:4]:
                for rel in (
                    Path(".system_generated") / "logs" / "transcript.jsonl",
                    Path("transcript.jsonl"),
                ):
                    tfile = conv_dir / rel
                    if not tfile.exists():
                        continue
                    stat = tfile.stat()
                    if stat.st_mtime < min_mtime or stat.st_size <= 0:
                        continue
                    with open(tfile, "rb") as handle:
                        handle.seek(0, os.SEEK_END)
                        size = handle.tell()
                        handle.seek(max(0, size - 262144))
                        tail_bytes = handle.read()
                    for line in reversed(tail_bytes.decode("utf-8", errors="replace").splitlines()):
                        if not line.strip():
                            continue
                        try:
                            step = json.loads(line)
                            if step.get("type") == "USER_INPUT" and tag in str(step.get("content") or ""):
                                return True
                        except ValueError:
                            if '"USER_INPUT"' in line and tag in line:
                                return True
        except OSError:
            pass
        time.sleep(0.25)
    return False


# ── Windows ctypes SendInput & foreground window helpers ─────────────────────────

_TH32CS_SNAPPROCESS = 0x00000002
_SW_RESTORE = 9
_GWL_STYLE = -16
_WS_MAXIMIZEBOX = 0x00010000
_WS_THICKFRAME = 0x00040000
_MIN_APP_AREA = 350 * 350
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_VK_SHIFT = 0x10
_VK_MENU = 0x12
_VK_RETURN = 0x0D


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def _win32_apis() -> tuple[Any, Any]:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
    user32.keybd_event.restype = None
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    return user32, kernel32


def _agy_pids_win32() -> set[int]:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    snap = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snap == ctypes.c_void_p(-1).value or snap == 0:
        return set()
    pids: set[int] = set()
    entry = _PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
    try:
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                if (entry.szExeFile or "").lower() == "antigravity.exe":
                    pids.add(int(entry.th32ProcessID))
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return pids


def _enum_windows_win32(user32: Any) -> List[tuple[int, str, int, int, bool, bool]]:
    found: List[tuple[int, str, int, int, bool, bool]] = []
    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_proc_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    def _callback(hwnd: int, _lparam: int) -> bool:
        handle = wintypes.HWND(hwnd)
        if not user32.IsWindowVisible(handle):
            return True
        length = user32.GetWindowTextLengthW(handle)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(handle, buf, length + 1)
        title = (buf.value or "").strip()
        if not title:
            return True
        rect = wintypes.RECT()
        if not user32.GetWindowRect(handle, ctypes.byref(rect)):
            return True
        width = max(0, int(rect.right - rect.left))
        height = max(0, int(rect.bottom - rect.top))
        style = int(user32.GetWindowLongW(handle, _GWL_STYLE))
        resizable = bool(style & _WS_THICKFRAME)
        maximizable = bool(style & _WS_MAXIMIZEBOX)
        found.append((int(hwnd), title, width, height, resizable, maximizable))
        return True

    user32.EnumWindows(enum_proc_type(_callback), 0)
    return found


def _find_antigravity_window() -> Optional[int]:
    if os.name != "nt":
        return None
    user32, _ = _win32_apis()
    pids = _agy_pids_win32()
    windows = _enum_windows_win32(user32)
    if pids:
        best_area = -1
        best_hwnd: Optional[int] = None
        for hwnd, _title, width, height, _res, _max in windows:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
            if pid.value in pids:
                area = width * height
                if area > best_area:
                    best_area = area
                    best_hwnd = hwnd
        if best_hwnd is not None:
            return best_hwnd
    needle = os.environ.get("OHM_ANTIGRAVITY_WINDOW_TITLE", "Antigravity").strip().lower() or "antigravity"
    exact = [hwnd for hwnd, title, *_ in windows if title.lower() == needle]
    if exact:
        return exact[0]
    partial = [hwnd for hwnd, title, *_ in windows if needle in title.lower()]
    return partial[0] if partial else None


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def _process_name_of_window(user32: Any, hwnd: Any) -> Optional[str]:
    """Executable name of the process that owns a window. Never the title: titles can hold private text."""
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(260)
        size = wintypes.DWORD(260)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return buf.value.replace("/", "\\").split("\\")[-1] or None
    finally:
        kernel32.CloseHandle(handle)


def _idle_ms() -> int:
    """Milliseconds since the last real keyboard/mouse input on this PC (any app)."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    info = _LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return -1
    return int((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF)


def _foreground_lock_timeout_ms() -> int:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    value = wintypes.DWORD()
    if not user32.SystemParametersInfoW(0x2000, 0, ctypes.byref(value), 0):  # SPI_GETFOREGROUNDLOCKTIMEOUT
        return -1
    return int(value.value)


def _attempt_foreground(user32: Any, kernel32: Any, handle: Any, info: Dict[str, Any]) -> None:
    cur = kernel32.GetCurrentThreadId()
    fg = user32.GetForegroundWindow()
    fg_thread = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tgt_thread = user32.GetWindowThreadProcessId(handle, None)
    attached = [t for t in {fg_thread, tgt_thread} if t and t != cur]
    info["attach"] = {}
    for tid in attached:
        info["attach"][str(tid)] = bool(user32.AttachThreadInput(cur, tid, True))
    try:
        user32.keybd_event(_VK_MENU, 0, 0, 0)
        user32.BringWindowToTop(handle)
        ctypes.set_last_error(0)
        info["setfg"] = bool(user32.SetForegroundWindow(handle))
        info["setfg_err"] = ctypes.get_last_error()
        user32.keybd_event(_VK_MENU, 0, _KEYEVENTF_KEYUP, 0)
    finally:
        for tid in attached:
            user32.AttachThreadInput(cur, tid, False)


def _foreground_is(hwnd: int) -> bool:
    user32, _ = _win32_apis()
    return int(user32.GetForegroundWindow() or 0) == int(hwnd)


def _focus_in_process(hwnd: int) -> tuple[bool, Dict[str, Any]]:
    """One attempt from this process. Returns (ok, what happened); names processes, never window titles."""
    info: Dict[str, Any] = {"ok": False}
    user32, kernel32 = _win32_apis()
    handle = wintypes.HWND(hwnd)
    if user32.IsIconic(handle):
        user32.ShowWindow(handle, _SW_RESTORE)
        time.sleep(0.15)
    info["fg_process"] = _process_name_of_window(user32, user32.GetForegroundWindow())
    info["idle_ms"] = _idle_ms()
    info["lock_timeout_ms"] = _foreground_lock_timeout_ms()
    info.setdefault("attach", {})
    info["setfg"] = None
    info["setfg_err"] = None
    _attempt_foreground(user32, kernel32, handle, info)
    time.sleep(0.2)
    info["ok"] = _foreground_is(hwnd)
    if not info["ok"]:
        info["reason"] = "window did not come to the front"
    return bool(info["ok"]), info


def _helper_python() -> str:
    """python.exe beside pythonw.exe when there is one, so the helper's stdout is a real pipe."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return str(exe)


def _run_focus_helper(hwnd: int) -> tuple[bool, Dict[str, Any]]:
    """Windows refuses the foreground to a long-running background process while the PC is in use, but allows a
    freshly started one (measured 11/27). So the focus step runs in a short-lived helper process."""
    import subprocess

    root = Path(__file__).resolve().parents[2]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run(
            [_helper_python(), "-m", "alnoe.bridge.agy", "--focus", str(int(hwnd))],
            capture_output=True, text=True, timeout=15, cwd=str(root), creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, {"ok": False, "reason": f"helper did not run: {type(exc).__name__}"}
    try:
        info = json.loads((r.stdout or "").strip().splitlines()[-1])
    except (IndexError, ValueError):
        info = {"ok": False, "reason": f"helper gave no report (exit {r.returncode})"}
    return r.returncode == 0, info


def _force_foreground_diag(hwnd: int, *, allow_helper: bool = True) -> tuple[bool, Dict[str, Any]]:
    """Bring agy to the front: in this process first, then via a fresh helper process if Windows refused.
    Success is only ever what GetForegroundWindow says afterwards, never a claim."""
    if os.name != "nt" or not hwnd:
        return False, {"ok": False, "reason": "not Windows" if os.name != "nt" else "no window handle"}
    ok, info = _focus_in_process(hwnd)
    info["via"] = "in_process"
    if ok or not allow_helper:
        return bool(ok), info
    helper_ok, helper_info = _run_focus_helper(hwnd)
    time.sleep(0.1)
    info["helper"] = {"ok": bool(helper_ok), "setfg": helper_info.get("setfg"), "reason": helper_info.get("reason")}
    info["via"] = "helper"
    info["ok"] = bool(_foreground_is(hwnd))
    if not info["ok"]:
        info["reason"] = "window did not come to the front (helper tried too)"
    return bool(info["ok"]), info


def _force_foreground(hwnd: int) -> bool:
    return _force_foreground_diag(hwnd)[0]


def _foreground_failure_text(info: Dict[str, Any]) -> str:
    attach = ", ".join(f"{tid}={ok}" for tid, ok in (info.get("attach") or {}).items()) or "none"
    return (
        "Could not bring agy window to foreground "
        f"(front: {info.get('fg_process') or 'unknown'}; idle {info.get('idle_ms')} ms since last input; "
        f"AttachThreadInput {attach}; SetForegroundWindow={info.get('setfg')} err {info.get('setfg_err')}; "
        f"lock timeout {info.get('lock_timeout_ms')} ms"
        + (f"; helper ok={info['helper'].get('ok')} SetForegroundWindow={info['helper'].get('setfg')}"
           if isinstance(info.get("helper"), dict) else "")
        + ")"
    )


def _send_vk(user32: Any, vk: int, *, up: bool = False) -> None:
    inp = _INPUT()
    inp.type = _INPUT_KEYBOARD
    inp.union.ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=_KEYEVENTF_KEYUP if up else 0, time=0, dwExtraInfo=0)
    sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
    if sent != 1:
        raise OSError("SendInput failed for virtual key event.")


def _send_unicode_text(user32: Any, text: str) -> None:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for part_idx, line in enumerate(normalized.split("\n")):
        if part_idx > 0:
            _send_vk(user32, _VK_SHIFT, up=False)
            _send_vk(user32, _VK_RETURN, up=False)
            _send_vk(user32, _VK_RETURN, up=True)
            _send_vk(user32, _VK_SHIFT, up=True)
        if not line:
            continue
        encoded = line.encode("utf-16-le")
        code_units = [int.from_bytes(encoded[i : i + 2], "little") for i in range(0, len(encoded), 2)]
        batch = (_INPUT * (2 * len(code_units)))()
        for idx, unit in enumerate(code_units):
            batch[2 * idx].type = _INPUT_KEYBOARD
            batch[2 * idx].union.ki = _KEYBDINPUT(
                wVk=0, wScan=unit, dwFlags=_KEYEVENTF_UNICODE, time=0, dwExtraInfo=0
            )
            batch[2 * idx + 1].type = _INPUT_KEYBOARD
            batch[2 * idx + 1].union.ki = _KEYBDINPUT(
                wVk=0, wScan=unit, dwFlags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
            )
        for start in range(0, len(batch), 200):
            chunk_len = min(200, len(batch) - start)
            chunk = (_INPUT * chunk_len)(*batch[start : start + chunk_len])
            sent = user32.SendInput(chunk_len, chunk, ctypes.sizeof(_INPUT))
            if sent != chunk_len:
                raise OSError(f"SendInput delivered {sent}/{chunk_len} keyboard events.")


def _inject_text(text: str, *, brain_dir: Path = DEFAULT_BRAIN_DIR, submit: bool = True) -> str:
    if os.name != "nt":
        raise RuntimeError("agy keyboard injection is only supported on Windows.")
    clean = (text or "").strip()
    if not clean:
        raise ValueError("Refusing to inject empty text into agy.")
    user32, _ = _win32_apis()

    hwnd = _find_antigravity_window()
    if not hwnd:
        raise RuntimeError("agy window not found")
    if user32.IsIconic(wintypes.HWND(hwnd)):
        user32.ShowWindow(wintypes.HWND(hwnd), _SW_RESTORE)
        time.sleep(0.2)

    rect = wintypes.RECT()
    if user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        area = max(0, int(rect.right - rect.left)) * max(0, int(rect.bottom - rect.top))
        if area < _MIN_APP_AREA:
            raise RuntimeError("agy window is too small to accept input")
    style = int(user32.GetWindowLongW(wintypes.HWND(hwnd), _GWL_STYLE))
    if not (style & _WS_THICKFRAME) and not (style & _WS_MAXIMIZEBOX):
        raise RuntimeError("agy foreground target is a fixed dialog, not the main window")

    ok, focus_info = _force_foreground_diag(hwnd)
    print(f"[ohm1-agy] focus via={focus_info.get('via')} ok={ok}", flush=True)
    if not ok:
        raise RuntimeError(_foreground_failure_text(focus_info))

    tag, tagged_text = _extract_or_add_delivery_tag(clean)
    send_t0 = time.time()
    _send_unicode_text(user32, tagged_text)
    if submit:
        time.sleep(0.08)
        fg_now = int(user32.GetForegroundWindow() or 0)
        if fg_now != int(hwnd):
            raise RuntimeError("Focus left agy window before submit")
        _send_vk(user32, _VK_RETURN, up=False)
        _send_vk(user32, _VK_RETURN, up=True)
        if not _confirm_delivery_in_transcript(brain_dir, tag, send_t0=send_t0, timeout=8.0):
            raise RuntimeError("agy delivery was not confirmed in transcript")
    return tag


class AgyBridge:
    """Watches the newest Antigravity conversation transcript and injects phone replies into agy."""

    def __init__(
        self,
        server: Any,
        brain_dir: Optional[Path] = None,
        *,
        injector: Optional[Callable[[str], Any]] = None,
        poll_s: float = 1.0,
        allow_typing: bool = True,
    ) -> None:
        self.server = server
        self.brain_dir = Path(brain_dir) if brain_dir is not None else DEFAULT_BRAIN_DIR
        self._injector = injector
        self._allow_typing = bool(allow_typing)
        self.poll_s = max(0.05, float(poll_s))
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._active_path: Optional[Path] = None
        self._offset = 0
        self._partial = ""
        self._pending_commands: Deque[str] = deque()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            existing = self.server.stream.list_messages()
            if not any(
                m.get("agent") == "agy" and m.get("kind") == "status" and HONESTY_STATUS in str(m.get("text") or "")
                for m in existing
            ):
                self.server.post_agent("agy", kind="status", text=HONESTY_STATUS, sender="agy")

            newest = _find_newest_transcript(self.brain_dir)
            self._active_path = newest
            self._partial = ""
            self._pending_commands.clear()
            if newest is not None and newest.exists():
                try:
                    self._offset = newest.stat().st_size
                except OSError:
                    self._offset = 0
            else:
                self._offset = 0

            thread = threading.Thread(target=self._watch_loop, name="ohm1-agy-watch", daemon=True)
            self._thread = thread
            thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=5)

    def send(self, text: str) -> None:
        if not self._allow_typing:
            raise PermissionError("Typing into agy is off in Ohm1 Settings.")
        if self._injector is not None:
            self._injector(text)
            return
        _inject_text(text, brain_dir=self.brain_dir, submit=True)

    def _watch_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._poll_once()
            except Exception:
                pass
            self._stop_event.wait(self.poll_s)

    def _poll_once(self) -> None:
        newest = _find_newest_transcript(self.brain_dir)
        if newest is not None and newest != self._active_path:
            # Drain any trailing complete lines from the prior file before switching.
            self._read_active_lines()
            self._active_path = newest
            self._offset = 0
            self._partial = ""
            self._pending_commands.clear()
        self._read_active_lines()

    def _read_active_lines(self) -> None:
        path = self._active_path
        if path is None or not path.exists():
            return
        try:
            size = path.stat().st_size
            if size < self._offset:
                self._offset = 0
                self._partial = ""
            if size == self._offset:
                return
            with open(path, "rb") as handle:
                handle.seek(self._offset)
                chunk = handle.read()
                self._offset = handle.tell()
        except OSError:
            return
        if not chunk:
            return
        combined = self._partial + chunk.decode("utf-8", errors="replace")
        lines = combined.splitlines(keepends=True)
        complete: List[str] = []
        remainder = ""
        for item in lines:
            if item.endswith("\n") or item.endswith("\r"):
                stripped = item.strip()
                if stripped:
                    complete.append(stripped)
            else:
                remainder = item
        self._partial = remainder
        for raw_line in complete:
            self._handle_line(raw_line)

    def _handle_line(self, raw_line: str) -> None:
        try:
            step = json.loads(raw_line)
        except ValueError:
            return
        if not isinstance(step, dict):
            return
        step_type = step.get("type")
        if step_type in _IGNORED_STEP_TYPES:
            return
        status = step.get("status")

        if step_type == "PLANNER_RESPONSE":
            content = step.get("content")
            if isinstance(content, str):
                clean = scrub_secrets(content).strip()
                if clean:
                    self.server.post_agent("agy", kind="say", text=clean, sender="agy")
            tool_calls = step.get("tool_calls")
            if isinstance(tool_calls, list):
                for call in tool_calls:
                    self._handle_tool_call(call)
            return

        if step_type == "GENERIC" and status in ("DONE", "ERROR") and self._pending_commands:
            command = self._pending_commands.popleft()
            raw_content = scrub_secrets(str(step.get("content") or ""))
            non_empty = [line for line in raw_content.splitlines() if line.strip()]
            tail = non_empty[-3:]
            full = non_empty[-40:]
            prefix = "Ran" if status == "DONE" else "Failed"
            headline = scrub_secrets(f"{prefix}: {command}").strip()
            self.server.post_agent(
                "agy",
                kind="result",
                text=headline,
                sender="agy",
                result={
                    "type": "command",
                    "command": scrub_secrets(command),
                    "exit_code": None,
                    "duration_ms": None,
                    "tail": tail,
                    "full": full,
                },
            )

    def _handle_tool_call(self, call: Any) -> None:
        if not isinstance(call, dict):
            return
        name = str(call.get("name") or "").strip()
        if not name or name in _QUIET_TOOLS:
            return
        args = call.get("args") if isinstance(call.get("args"), dict) else {}

        if name == "run_command":
            cmd = str(args.get("CommandLine") or "").strip()
            if cmd:
                self._pending_commands.append(cmd)
            return

        if name == "edit_file":
            path = scrub_secrets(str(args.get("Path") or "")).strip()
            if not path:
                return
            self.server.post_agent(
                "agy",
                kind="result",
                text=f"Changed: {path}",
                sender="agy",
                result={
                    "type": "files",
                    "files": [{"path": path, "kind": "changed", "added": None, "removed": None}],
                },
            )
            return

        if name == "write_file":
            path = scrub_secrets(str(args.get("Path") or "")).strip()
            if not path:
                return
            is_append = bool(args.get("Append"))
            verb = "Changed" if is_append else "Added"
            kind = "changed" if is_append else "added"
            self.server.post_agent(
                "agy",
                kind="result",
                text=f"{verb}: {path}",
                sender="agy",
                result={
                    "type": "files",
                    "files": [{"path": path, "kind": kind, "added": None, "removed": None}],
                },
            )


if __name__ == "__main__":  # helper: python -m alnoe.bridge.agy --focus <hwnd>
    if len(sys.argv) == 3 and sys.argv[1] == "--focus":
        try:
            _ok, _info = (_focus_in_process(int(sys.argv[2])) if int(sys.argv[2]) and os.name == "nt"
                          else (False, {"ok": False, "reason": "no window handle"}))
        except Exception as _exc:  # report, never crash silently
            _ok, _info = False, {"ok": False, "reason": f"{type(_exc).__name__}: {_exc}"}
        print(json.dumps(_info))
        sys.exit(0 if _ok else 1)
