"""fl-studio-mcp — FastMCP server bridging Claude to FL Studio.

Run with:  python -m server.main   (or the `fl-studio-mcp` script entry point)
Transport: stdio. See PLAN.md for the architecture and README.md for setup.
"""
from __future__ import annotations

import threading
import time
from typing import Literal, Optional, Union

from fastmcp import FastMCP

from .bridge import trigger
from .bridge.file_link import FileLink, default_controller_dir, unwrap
from .bridge.midi_link import MidiLink, ports_available
from .bridge.protocol import (
    BridgeError,
    ErrorCode,
    LiveEvent,
    NoteInput,
    NoteRecord,
    notes_from_response,
    verify_written,
)
from .snapshots import SnapshotStore

CONTROLLER_TIMEOUT = 2.0
PIANO_ROLL_TIMEOUT = 10.0

mcp = FastMCP(
    "fl-studio-mcp",
    instructions=(
        "Bridge to a running FL Studio instance. Call ping first to check the "
        "connection. Note times are in beats (floats, 0 = pattern start); "
        "pattern indices are 1-based, channel indices 0-based, both also "
        "addressable by name. read/write tools switch FL's visible "
        "pattern/channel selection as a side effect."
    ),
)


class Bridge:
    """Owns the MIDI link, file link, and snapshot store; serializes all FL ops."""

    def __init__(self) -> None:
        # Two dirs because the FL-side sandboxes are disjoint (see file_link).
        self.files = FileLink()  # piano roll script's dir
        self.ctrl_files = FileLink(default_controller_dir())  # controller script's dir
        self.files.cleanup_stale()
        self.ctrl_files.cleanup_stale()
        self.snapshots = SnapshotStore()
        self.lock = threading.Lock()
        self._midi: Optional[MidiLink] = None
        self.pr_script_armed: Union[bool, str] = "unknown"

    @property
    def midi(self) -> MidiLink:
        if self._midi is None:
            self._midi = MidiLink()
        return self._midi

    # -- controller commands -------------------------------------------------

    def controller(self, op: str, args: Optional[dict] = None, timeout: float = CONTROLLER_TIMEOUT) -> dict:
        cmd_id = self.ctrl_files.send("controller", op, args)
        self.midi.doorbell(cmd_id)
        try:
            response = self.ctrl_files.wait_response(cmd_id, timeout)
        except TimeoutError:
            self.ctrl_files.cancel(cmd_id)
            raise BridgeError(
                ErrorCode.FL_NOT_RESPONDING,
                "FL Studio didn't answer. Check that FL is running and 'FLMCP' is "
                "enabled under Options > MIDI settings (input 'FLMCP Cmd', output "
                "'FLMCP Ack', matching port numbers).",
            )
        return unwrap(response)

    # -- piano roll commands ---------------------------------------------------

    def piano_roll(self, pattern: int, channel: int, op: str, args: Optional[dict] = None) -> dict:
        """Full trigger sequence from PLAN.md section 2.4."""
        # Captured before select_target: its ui.showWindow un-minimizes FL, and
        # the trigger steals focus — put both back the way the user had them.
        window_state = trigger.capture_fl_state()
        trigger.restore_fl_window(window_state)  # no-op unless FL is minimized
        try:
            self.controller("select_target", {"pattern": pattern, "channel": channel})
            cmd_id = self.files.send("pianoroll", op, args)

            for attempt in (1, 2):
                triggered = trigger.trigger_piano_roll_script()
                if not triggered and attempt == 1:
                    continue  # window focus failed; one more try before giving up
                try:
                    response = self.files.wait_response(cmd_id, PIANO_ROLL_TIMEOUT)
                    self.pr_script_armed = True
                    return unwrap(response)
                except TimeoutError:
                    if attempt == 2:
                        break
        finally:
            trigger.restore_fl_state(window_state)
        # Leave the command file queued: a manual Ctrl+Alt+Y still completes it.
        code = ErrorCode.PR_TRIGGER_TIMEOUT if self.pr_script_armed is True else ErrorCode.PR_SCRIPT_NOT_ARMED
        raise BridgeError(code, "Piano roll script didn't respond. " + trigger.MANUAL_FALLBACK_HINT)

    # -- name resolution -----------------------------------------------------

    def resolve_pattern(self, pattern: Union[int, str]) -> int:
        if isinstance(pattern, int):
            return pattern
        listing = self.controller("list_patterns")["patterns"]
        matches = [p["index"] for p in listing if p["name"].lower() == pattern.lower()]
        if len(matches) != 1:
            names = ", ".join(f"{p['index']}:'{p['name']}'" for p in listing)
            raise BridgeError(
                ErrorCode.PATTERN_NOT_FOUND,
                f"pattern '{pattern}' matched {len(matches)} of: {names}",
            )
        return matches[0]

    def resolve_channel(self, channel: Union[int, str]) -> int:
        if isinstance(channel, int):
            return channel
        listing = self.controller("list_channels")["channels"]
        matches = [c["index"] for c in listing if c["name"].lower() == channel.lower()]
        if len(matches) != 1:
            names = ", ".join(f"{c['index']}:'{c['name']}'" for c in listing)
            raise BridgeError(
                ErrorCode.CHANNEL_NOT_FOUND,
                f"channel '{channel}' matched {len(matches)} of: {names}",
            )
        return matches[0]

    def read_notes(self, pattern: int, channel: int) -> tuple[int, list[NoteRecord]]:
        data = self.piano_roll(pattern, channel, "read_notes")
        return data["ppq"], notes_from_response(data["notes"])


_bridge: Optional[Bridge] = None
_bridge_init_lock = threading.Lock()


def get_bridge() -> Bridge:
    global _bridge
    with _bridge_init_lock:
        if _bridge is None:
            _bridge = Bridge()
        return _bridge


def _notes_payload(ppq: int, notes: list[NoteRecord]) -> dict:
    return {"ppq": ppq, "count": len(notes), "notes": [n.to_api(ppq) for n in notes]}


# ------------------------------------------------------------------- tools --

@mcp.tool
def ping() -> dict:
    """Health check: virtual MIDI ports, FL controller script, piano roll script.

    Run this first when anything misbehaves — its fields say exactly which hop
    of the bridge is broken.
    """
    ports = ports_available()
    result = {
        "server_ok": True,
        "midi_ports_found": ports,
        "controller_alive": False,
        "pr_script_armed": "unknown",
        "fl_version": None,
    }
    if not all(ports.values()):
        result["hint"] = (
            "Create the missing port(s) in loopMIDI with these exact names, "
            "then restart the MCP server."
        )
        return result
    bridge = get_bridge()
    with bridge.lock:
        result["controller_alive"] = bridge.midi.ping()
        if result["controller_alive"]:
            try:
                data = bridge.controller("ping")
            except BridgeError as exc:
                result["file_channel_ok"] = False
                result["hint"] = (
                    "MIDI echo works but the file command channel timed out: "
                    f"{exc}. The controller script may be outdated or its "
                    "bridge dir unreadable — rerun install/install.ps1 and "
                    "reload the FLMCP script in FL's Script output window."
                )
            else:
                result["file_channel_ok"] = True
                result["fl_version"] = data.get("fl_version")
                result["ppq"] = data.get("ppq")
        else:
            result["hint"] = (
                "Ports exist but FL didn't echo. Start FL Studio and enable "
                "'FLMCP' under Options > MIDI settings (input 'FLMCP Cmd', "
                "output 'FLMCP Ack', matching port numbers)."
            )
        result["pr_script_armed"] = bridge.pr_script_armed
    return result


@mcp.tool
def get_project_state() -> dict:
    """Current BPM, transport state, selected pattern/channel, PPQ, and counts."""
    bridge = get_bridge()
    with bridge.lock:
        return bridge.controller("get_project_state")


@mcp.tool
def list_patterns() -> dict:
    """All patterns with 1-based indices, names, and which one is selected."""
    bridge = get_bridge()
    with bridge.lock:
        data = bridge.controller("list_patterns")
    for p in data["patterns"]:
        p["is_selected"] = p["index"] == data["selected"]
    return data


@mcp.tool
def list_channels() -> dict:
    """All channel rack channels with 0-based indices, names, types, selection."""
    bridge = get_bridge()
    with bridge.lock:
        data = bridge.controller("list_channels")
    for c in data["channels"]:
        c["is_selected"] = c["index"] == data["selected"]
    return data


@mcp.tool
def select_pattern(pattern: Union[int, str]) -> dict:
    """Select a pattern by 1-based index or exact name (case-insensitive)."""
    bridge = get_bridge()
    with bridge.lock:
        index = bridge.resolve_pattern(pattern)
        return bridge.controller("select_pattern", {"pattern": index})


@mcp.tool
def transport_control(action: Literal["play", "stop", "toggle"]) -> dict:
    """Start, stop, or toggle playback. Returns the resulting playing state."""
    bridge = get_bridge()
    with bridge.lock:
        return bridge.controller("transport", {"action": action})


@mcp.tool
def set_bpm(bpm: float) -> dict:
    """Set the project tempo (20-522 BPM); the returned bpm is read back from FL."""
    if not 20 <= bpm <= 522:
        raise BridgeError(ErrorCode.FL_ERROR, f"bpm {bpm} outside FL's range 20-522")
    bridge = get_bridge()
    with bridge.lock:
        data = bridge.controller("set_bpm", {"bpm": bpm})
    if abs(data.get("bpm", 0) - bpm) > 0.01:
        raise BridgeError(
            ErrorCode.WRITE_VERIFY_FAILED,
            f"asked for {bpm} BPM but FL reads back {data.get('bpm')}",
        )
    return data


@mcp.tool
def read_piano_roll_notes(pattern: Union[int, str], channel: Union[int, str]) -> dict:
    """Read all notes for (pattern, channel). Times returned in both beats and ticks.

    Side effect: switches FL's visible pattern/channel selection and opens the
    piano roll (the FL-side script can only act on the open piano roll).
    """
    bridge = get_bridge()
    with bridge.lock:
        p = bridge.resolve_pattern(pattern)
        c = bridge.resolve_channel(channel)
        ppq, notes = bridge.read_notes(p, c)
    return {"pattern": p, "channel": c, **_notes_payload(ppq, notes)}


@mcp.tool
def write_notes(
    pattern: Union[int, str],
    channel: Union[int, str],
    notes: list[NoteInput],
    mode: Literal["replace", "append"] = "replace",
) -> dict:
    """Write notes into (pattern, channel) with snapshot + readback verification.

    'replace' clears existing notes first; 'append' keeps them. Note times are
    beats by default ('start', 'length') or exact ticks ('start_ticks',
    'length_ticks'). A pre-write snapshot is always taken; undo_last_write
    restores it. Success is only reported after readback confirms every note.
    """
    bridge = get_bridge()
    with bridge.lock:
        p = bridge.resolve_pattern(pattern)
        c = bridge.resolve_channel(channel)

        ppq, before = bridge.read_notes(p, c)  # snapshot via a real read
        snapshot_id = bridge.snapshots.save(p, c, ppq, before)

        records = [n.to_record(ppq) for n in notes]
        data = bridge.piano_roll(
            p, c, "write_notes", {"mode": mode, "notes": [r.model_dump() for r in records]}
        )
        after = notes_from_response(data["notes"])

        missing = verify_written(records, after)
        if mode == "append":
            missing += verify_written(before, after)  # originals must survive too
        if missing:
            rollback = "failed"
            try:
                bridge.piano_roll(
                    p, c, "write_notes",
                    {"mode": "replace", "notes": [n.model_dump() for n in before]},
                )
                rollback = "succeeded"
            except BridgeError:
                pass
            raise BridgeError(
                ErrorCode.WRITE_VERIFY_FAILED,
                f"{len(missing)} note(s) missing from readback (first: "
                f"{missing[0].model_dump()}); rollback to snapshot {snapshot_id} "
                f"{rollback}. FL's own Ctrl+Z also undoes script edits.",
            )
    return {
        "pattern": p,
        "channel": c,
        "written": len(records),
        "total_after": len(after),
        "verified": True,
        "snapshot_id": snapshot_id,
    }


@mcp.tool
def send_live_midi(events: list[LiveEvent], channel: Union[int, str, None] = None) -> dict:
    """Play notes into the channel rack in real time (audition, not recording-tight).

    Each event: pitch, velocity, at_ms (onset from now), duration_ms. Blocks
    until the last note off; total horizon capped at 30 s. Targets the given
    channel, or FL's currently selected channel if omitted.
    """
    bridge = get_bridge()
    with bridge.lock:
        target = bridge.resolve_channel(channel) if channel is not None else None
        bridge.controller("set_live_channel", {"channel": target})
        if not bridge.midi.ping():
            raise BridgeError(
                ErrorCode.FL_NOT_RESPONDING,
                "FL stopped echoing right before playback — is it still running?",
            )
        started = time.perf_counter()
        sent = bridge.midi.play_events(events)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        bridge.controller("set_live_channel", {"channel": None})
    return {"events_sent": len(events), "midi_messages": sent, "duration_ms": elapsed_ms}


@mcp.tool
def undo_last_write() -> dict:
    """Restore the piano roll state captured just before the most recent write_notes."""
    bridge = get_bridge()
    with bridge.lock:
        snap = bridge.snapshots.load_latest()
        if snap is None:
            raise BridgeError(ErrorCode.NO_SNAPSHOT, "no write_notes snapshot exists yet")
        notes: list[NoteRecord] = snap["notes"]
        data = bridge.piano_roll(
            snap["pattern"], snap["channel"], "write_notes",
            {"mode": "replace", "notes": [n.model_dump() for n in notes]},
        )
        after = notes_from_response(data["notes"])
        missing = verify_written(notes, after)
        if missing:
            raise BridgeError(
                ErrorCode.WRITE_VERIFY_FAILED,
                f"snapshot restore left {len(missing)} note(s) unverified; "
                "use FL's Ctrl+Z as the fallback",
            )
    return {
        "restored_snapshot_id": snap["snapshot_id"],
        "pattern": snap["pattern"],
        "channel": snap["channel"],
        "note_count": len(notes),
    }


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
