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
KEYEVENTF_SCANCODE = 0x0008
INPUT_KEYBOARD = 1
SW_RESTORE = 9


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_ulong),
        ("ki", _KEYBDINPUT),
        ("padding", ctypes.c_ubyte * 8),  # cover the larger MOUSEINPUT arm
    ]


def _send_key(user32, vk: int, up: bool) -> None:
    # SendInput with both the virtual key and its scan code: FL reads scan
    # codes, so bare keybd_event(vk, 0, ...) presses are invisible to it.
    scan = user32.MapVirtualKeyW(vk, 0)
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_KEYUP if up else 0)
    inp = _INPUT(type=INPUT_KEYBOARD, ki=_KEYBDINPUT(vk, scan, flags, 0, None))
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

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
    if user32.IsIconic(hwnd):  # SW_RESTORE on a maximized window un-maximizes it
        user32.ShowWindow(hwnd, SW_RESTORE)
    # Windows blocks SetForegroundWindow from a background process (foreground
    # lock), so a bare call fails whenever the user is in another app. Use the
    # two sanctioned escape hatches: attach our input queue to the current
    # foreground thread, and tap a modifier so we count as "recent input".
    # The modifier must be Ctrl, NOT Alt: an Alt tap puts the target app in
    # menu-activation mode, which then swallows the Ctrl+Alt+Y we inject next.
    kernel32 = ctypes.windll.kernel32
    this_thread = kernel32.GetCurrentThreadId()
    fg = user32.GetForegroundWindow()
    fg_thread = user32.GetWindowThreadProcessId(fg, None) if fg and fg != hwnd else 0
    attached = bool(
        fg_thread
        and fg_thread != this_thread
        and user32.AttachThreadInput(this_thread, fg_thread, True)
    )
    _send_key(user32, VK_CONTROL, up=False)
    user32.SetForegroundWindow(hwnd)
    _send_key(user32, VK_CONTROL, up=True)
    if attached:
        user32.AttachThreadInput(this_thread, fg_thread, False)
    time.sleep(0.15)  # let focus settle before injecting keys
    return user32.GetForegroundWindow() == hwnd


def send_ctrl_alt_y() -> None:
    user32 = _user32()
    if user32 is None:
        return
    for vk in (VK_CONTROL, VK_MENU, VK_Y):
        _send_key(user32, vk, up=False)
        time.sleep(0.03)
    for vk in (VK_Y, VK_MENU, VK_CONTROL):
        _send_key(user32, vk, up=True)
        time.sleep(0.03)


SW_MINIMIZE = 6
KEYSTROKE_SETTLE_SECONDS = 0.25  # let FL process the accelerator before we
                                 # take the window away again


def capture_fl_state() -> Optional[dict]:
    """Snapshot FL's minimized state + the user's foreground window.

    Call BEFORE any FL-side op: select_target's ui.showWindow un-minimizes FL,
    so capturing later always sees 'not minimized'.
    """
    user32 = _user32()
    if user32 is None:
        return None
    hwnd = find_fl_window()
    if hwnd is None:
        return None
    return {
        "fl_hwnd": hwnd,
        "fl_minimized": bool(user32.IsIconic(hwnd)),
        "foreground": user32.GetForegroundWindow(),
    }


def restore_fl_window(state: Optional[dict]) -> None:
    """Un-minimize FL before select_target runs.

    When FL is left to un-minimize itself (ui.showWindow from the controller
    script), the piano roll comes back without keyboard focus — e.g. a plugin
    editor lands on top — and the injected hotkey gets swallowed. Restoring
    the window first, then letting select_target raise the piano roll, gives
    it focus reliably.
    """
    if not state or not state["fl_minimized"]:
        return
    user32 = _user32()
    if user32 is None:
        return
    user32.ShowWindow(state["fl_hwnd"], SW_RESTORE)
    time.sleep(0.3)  # let FL finish repainting before FL-side ops


def restore_fl_state(state: Optional[dict]) -> None:
    """Re-minimize FL if it started minimized; give focus back to the user."""
    if not state:
        return
    user32 = _user32()
    if user32 is None:
        return
    if state["fl_minimized"] and user32.IsWindow(state["fl_hwnd"]):
        user32.ShowWindow(state["fl_hwnd"], SW_MINIMIZE)
    prev = state["foreground"]
    if prev and prev != state["fl_hwnd"] and user32.IsWindow(prev):
        focus_window(prev)


def trigger_piano_roll_script() -> bool:
    """Focus FL and press Ctrl+Alt+Y. False = caller should use manual fallback.

    Window state is deliberately NOT restored here — the caller wraps the whole
    command sequence with capture_fl_state()/restore_fl_state() so FL goes back
    to exactly where the user left it once the response is in.
    """
    hwnd = find_fl_window()
    if hwnd is None:
        return False
    if not focus_window(hwnd):
        return False
    send_ctrl_alt_y()
    time.sleep(KEYSTROKE_SETTLE_SECONDS)
    return True
