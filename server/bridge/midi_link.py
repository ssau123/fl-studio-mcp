"""Virtual MIDI signaling to/from the FL controller script.

MIDI never carries structured data — only doorbells, acks, ping, and real-time
note events. See PLAN.md section 2.2 for the CC map. Uses the ctypes WinMM
backend in winmidi.py (python-rtmidi crashes on Python 3.13/Windows).
"""
from __future__ import annotations

import threading
import time
from typing import Optional

from . import winmidi
from .protocol import BridgeError, ErrorCode, LiveEvent

CMD_PORT_NAME = "FLMCP Cmd"
ACK_PORT_NAME = "FLMCP Ack"

CC_DOORBELL = 110
CC_ACK_ACCEPT = 111
CC_ACK_DONE = 112
CC_ACK_ERROR = 113
CC_PING = 127

CONTROL_CHANGE = 0xB0
NOTE_ON = 0x90
NOTE_OFF = 0x80

LIVE_HORIZON_MS = 30_000


def _find_port(names: list[str], wanted: str) -> Optional[int]:
    for i, name in enumerate(names):
        if wanted.lower() in name.lower():
            return i
    return None


class MidiLink:
    """Owns the two loopMIDI ports for the lifetime of the server process."""

    def __init__(self, cmd_port: str = CMD_PORT_NAME, ack_port: str = ACK_PORT_NAME):
        out_idx = _find_port(winmidi.output_port_names(), cmd_port)
        in_idx = _find_port(winmidi.input_port_names(), ack_port)
        missing = [name for name, idx in ((cmd_port, out_idx), (ack_port, in_idx)) if idx is None]
        if missing:
            raise BridgeError(
                ErrorCode.PORTS_MISSING,
                f"virtual MIDI port(s) not found: {', '.join(missing)}. "
                f"Create them in loopMIDI (exact names: '{CMD_PORT_NAME}', '{ACK_PORT_NAME}') "
                "and restart the MCP server. See install/README.",
            )
        self._ping_event = threading.Event()
        self._acks: dict[int, list[tuple[int, int]]] = {}  # id%128 -> [(cc, value)]
        self._ack_lock = threading.Lock()
        self._out = winmidi.MidiOut(out_idx)
        self._in = winmidi.MidiIn(in_idx, self._on_midi_in)

    def close(self) -> None:
        self._out.close()
        self._in.close()

    # -- inbound -------------------------------------------------------------

    def _on_midi_in(self, message: list[int]) -> None:
        if len(message) < 3 or (message[0] & 0xF0) != CONTROL_CHANGE:
            return
        cc, value = message[1], message[2]
        if cc == CC_PING:
            self._ping_event.set()
        elif cc in (CC_ACK_ACCEPT, CC_ACK_DONE, CC_ACK_ERROR):
            with self._ack_lock:
                self._acks.setdefault(value, []).append((cc, value))

    # -- outbound ------------------------------------------------------------

    def _send_cc(self, cc: int, value: int) -> None:
        self._out.send_message([CONTROL_CHANGE, cc, value & 0x7F])

    def doorbell(self, cmd_id: int) -> None:
        with self._ack_lock:
            self._acks.pop(cmd_id % 128, None)
        self._send_cc(CC_DOORBELL, cmd_id % 128)

    def ping(self, timeout: float = 1.0) -> bool:
        """CC 127 echo round-trip: proves FL is running with the script enabled."""
        self._ping_event.clear()
        self._send_cc(CC_PING, 127)
        return self._ping_event.wait(timeout)

    def note_on(self, pitch: int, velocity: int, channel: int = 0) -> None:
        self._out.send_message([NOTE_ON | (channel & 0x0F), pitch & 0x7F, velocity & 0x7F])

    def note_off(self, pitch: int, channel: int = 0) -> None:
        self._out.send_message([NOTE_OFF | (channel & 0x0F), pitch & 0x7F, 0])

    # -- live playing ----------------------------------------------------------

    def play_events(self, events: list[LiveEvent]) -> int:
        """Blocking scheduler: sends note on/off pairs paced by perf_counter.

        Returns the number of MIDI messages sent. Total horizon capped at 30 s.
        """
        actions: list[tuple[float, bool, int, int]] = []  # (at_s, is_on, pitch, vel)
        for ev in events:
            end_ms = ev.at_ms + ev.duration_ms
            if end_ms > LIVE_HORIZON_MS:
                raise BridgeError(
                    ErrorCode.FL_ERROR,
                    f"live event ends at {end_ms} ms; v1 caps playback at {LIVE_HORIZON_MS} ms",
                )
            actions.append((ev.at_ms / 1000.0, True, ev.pitch, ev.velocity))
            actions.append((end_ms / 1000.0, False, ev.pitch, 0))
        # Offs before ons at the same instant so retriggers aren't swallowed.
        actions.sort(key=lambda a: (a[0], a[1]))

        start = time.perf_counter()
        sent = 0
        for at_s, is_on, pitch, vel in actions:
            delay = at_s - (time.perf_counter() - start)
            if delay > 0:
                time.sleep(delay)
            if is_on:
                self.note_on(pitch, vel)
            else:
                self.note_off(pitch)
            sent += 1
        return sent


def ports_available() -> dict[str, bool]:
    """Non-owning check used by ping() before the link is opened."""
    return {
        CMD_PORT_NAME: _find_port(winmidi.output_port_names(), CMD_PORT_NAME) is not None,
        ACK_PORT_NAME: _find_port(winmidi.input_port_names(), ACK_PORT_NAME) is not None,
    }
