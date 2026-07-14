"""Minimal MIDI I/O over winmm.dll via ctypes.

Replaces python-rtmidi, whose 1.5.8 wheel hard-crashes (heap corruption) on
import under Python 3.13 on Windows. v1 is Windows-only anyway, so talking to
WinMM directly costs nothing and removes the only native dependency.

Short messages only (3 bytes) — the bridge protocol never uses sysex.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Callable, Optional

winmm = ctypes.windll.winmm

MAXPNAMELEN = 32
MMSYSERR_NOERROR = 0
CALLBACK_FUNCTION = 0x00030000
MIM_DATA = 0x3C3


class MIDIOUTCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("vDriverVersion", wintypes.UINT),
        ("szPname", wintypes.WCHAR * MAXPNAMELEN),
        ("wTechnology", wintypes.WORD),
        ("wVoices", wintypes.WORD),
        ("wNotes", wintypes.WORD),
        ("wChannelMask", wintypes.WORD),
        ("dwSupport", wintypes.DWORD),
    ]


class MIDIINCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("vDriverVersion", wintypes.UINT),
        ("szPname", wintypes.WCHAR * MAXPNAMELEN),
        ("dwSupport", wintypes.DWORD),
    ]


# void CALLBACK MidiInProc(HMIDIIN, UINT, DWORD_PTR, DWORD_PTR, DWORD_PTR)
_MidiInProc = ctypes.WINFUNCTYPE(
    None, ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t
)


def _check(result: int, what: str) -> None:
    if result != MMSYSERR_NOERROR:
        raise OSError(f"{what} failed with MMRESULT {result}")


def output_port_names() -> list[str]:
    names = []
    caps = MIDIOUTCAPSW()
    for i in range(winmm.midiOutGetNumDevs()):
        if winmm.midiOutGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == MMSYSERR_NOERROR:
            names.append(caps.szPname)
    return names


def input_port_names() -> list[str]:
    names = []
    caps = MIDIINCAPSW()
    for i in range(winmm.midiInGetNumDevs()):
        if winmm.midiInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == MMSYSERR_NOERROR:
            names.append(caps.szPname)
    return names


class MidiOut:
    def __init__(self, device_id: int):
        self._handle = ctypes.c_void_p()
        _check(
            winmm.midiOutOpen(ctypes.byref(self._handle), device_id, 0, 0, 0),
            f"midiOutOpen({device_id})",
        )

    def send_message(self, data: list[int]) -> None:
        packed = 0
        for i, byte in enumerate(data[:3]):
            packed |= (byte & 0xFF) << (8 * i)
        _check(winmm.midiOutShortMsg(self._handle, packed), "midiOutShortMsg")

    def close(self) -> None:
        if self._handle:
            winmm.midiOutClose(self._handle)
            self._handle = ctypes.c_void_p()


class MidiIn:
    def __init__(self, device_id: int, on_message: Callable[[list[int]], None]):
        self._on_message = on_message
        self._proc = _MidiInProc(self._callback)  # must outlive the port
        self._handle = ctypes.c_void_p()
        _check(
            winmm.midiInOpen(
                ctypes.byref(self._handle), device_id, self._proc, 0, CALLBACK_FUNCTION
            ),
            f"midiInOpen({device_id})",
        )
        _check(winmm.midiInStart(self._handle), "midiInStart")

    def _callback(self, _handle, msg_type, _instance, param1, _param2) -> None:
        if msg_type != MIM_DATA:
            return
        message = [param1 & 0xFF, (param1 >> 8) & 0x7F, (param1 >> 16) & 0x7F]
        try:
            self._on_message(message)
        except Exception:
            pass  # never propagate into the WinMM callback thread

    def close(self) -> None:
        if self._handle:
            winmm.midiInStop(self._handle)
            winmm.midiInClose(self._handle)
            self._handle = ctypes.c_void_p()
