"""Re-trigger the armed FL piano roll script: focus FL, send Ctrl+Alt+Y.

Uses ctypes/user32 directly (no pywin32 needed). Windows-only by design (v1).
All functions fail soft — callers fall back to asking the user to press the
hotkey themselves.
"""
from __future__ import annotations

import ctypes
import sys
import time
from typing import Optional

VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_Y = 0x59
KEYEVENTF_KEYUP = 0x0002
SW_RESTORE = 9

MANUAL_FALLBACK_HINT = (
    "Click into FL Studio and press Ctrl+Alt+Y now — the command is still queued, "
    "then retry this tool. If that does nothing, the script isn't armed yet: open a "
    "piano roll and run Tools > Scripting > FLMCP Bridge once."
)


def _user32():
    if sys.platform != "win32":
        return None
    return ctypes.windll.user32


def find_fl_window() -> Optional[int]:
    """Top-level visible window whose title contains 'FL Studio'."""
    user32 = _user32()
    if user32 is None:
        return None

    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def enum_proc(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if "fl studio" in buf.value.lower():
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(enum_proc, 0)
    return found[0] if found else None


def focus_window(hwnd: int) -> bool:
    user32 = _user32()
    if user32 is None:
        return False
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)  # let focus settle before injecting keys
    return user32.GetForegroundWindow() == hwnd


def send_ctrl_alt_y() -> None:
    user32 = _user32()
    if user32 is None:
        return
    for vk in (VK_CONTROL, VK_MENU, VK_Y):
        user32.keybd_event(vk, 0, 0, 0)
        time.sleep(0.02)
    for vk in (VK_Y, VK_MENU, VK_CONTROL):
        user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.02)


def trigger_piano_roll_script() -> bool:
    """Focus FL and press Ctrl+Alt+Y. False = caller should use manual fallback."""
    hwnd = find_fl_window()
    if hwnd is None:
        return False
    if not focus_window(hwnd):
        return False
    send_ctrl_alt_y()
    return True
