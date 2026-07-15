# name=FLMCP
# url=https://github.com/scottcsau/fl-studio-mcp
"""FLMCP controller script — FL Studio side of the MCP bridge.

Runs inside FL Studio's MIDI Controller Scripting sandbox (stdlib only).
Enable under Options > MIDI settings with input 'FLMCP Cmd' and output
'FLMCP Ack' (assign both the same port number).

Responsibilities:
  * answer CC 127 ping echoes
  * on CC 110 doorbell (or OnIdle polling) execute cmd_<id>.json files whose
    target is "controller" and write rsp_<id>.json
  * forward live note on/off from the Cmd port into the channel rack
Piano-roll-targeted commands are ignored here; "FLMCP Bridge.pyscript" owns those.
"""

import json
import os
import time

import channels
import device
import general
import midi
import mixer
import patterns
import transport
import ui

# Installer may replace this with an absolute path; the fallback matches the
# server's default. Controller scripts are sandboxed to their own folder under
# Settings\Hardware (open() elsewhere raises SystemError — even in the piano
# roll scripts folder), so the controller bridge dir is this script's own
# Hardware\FLMCP folder. The piano roll script has the opposite whitelist and
# keeps its own bridge dir under "Piano roll scripts".
BRIDGE_DIR = r"__FLMCP_CONTROLLER_DIR__"
if "__FLMCP" in BRIDGE_DIR:
    BRIDGE_DIR = os.path.join(
        os.environ.get("USERPROFILE", ""),
        "Documents", "Image-Line", "FL Studio", "Settings",
        "Hardware", "FLMCP",
    )

CC_DOORBELL = 110
CC_ACK_ACCEPT = 111
CC_ACK_DONE = 112
CC_ACK_ERROR = 113
CC_PING = 127

IDLE_POLL_SECONDS = 0.1

_processed_ids = set()
_live_channel = None  # None = follow FL's selected channel
_last_poll = 0.0


def OnInit():
    print("FLMCP controller script ready; bridge dir: " + BRIDGE_DIR)


def OnDeInit():
    pass


def OnIdle():
    # Belt-and-suspenders poll in case a doorbell CC is dropped.
    global _last_poll
    now = time.monotonic()
    if now - _last_poll >= IDLE_POLL_SECONDS:
        _last_poll = now
        _process_pending_commands()


def OnMidiMsg(event):
    status = event.midiId
    if status == midi.MIDI_CONTROLCHANGE:
        _handle_cc(event.data1, event.data2)
        event.handled = True
    elif status == midi.MIDI_NOTEON:
        _forward_note(event.data1, event.data2)
        event.handled = True
    elif status == midi.MIDI_NOTEOFF:
        _forward_note(event.data1, 0)
        event.handled = True


def _handle_cc(cc, value):
    if cc == CC_PING:
        _send_cc(CC_PING, value)
    elif cc == CC_DOORBELL:
        _process_pending_commands()


def _forward_note(pitch, velocity):
    target = _live_channel
    if target is None:
        target = channels.selectedChannel()
    if target < 0 or target >= channels.channelCount():
        return
    channels.midiNoteOn(target, pitch, velocity)


def _send_cc(cc, value):
    if device.isAssigned():
        device.midiOutMsg(midi.MIDI_CONTROLCHANGE + (cc << 8) + ((value & 0x7F) << 16))


# ---------------------------------------------------------------- commands --

def _process_pending_commands():
    # Sandbox violations raise SystemError, not OSError, so every except here
    # must be broad: an uncaught exception in OnIdle logs a traceback every
    # poll (10x/second) and the offending file is never consumed.
    try:
        names = os.listdir(BRIDGE_DIR)
    except Exception:
        return
    for name in sorted(names):
        if not (name.startswith("cmd_") and name.endswith(".json")):
            continue
        path = os.path.join(BRIDGE_DIR, name)
        try:
            with open(path, "r") as fh:
                cmd = json.load(fh)
        except Exception:
            continue  # mid-rename, corrupt, or sandbox-blocked; next pass gets it
        if cmd.get("target") != "controller":
            continue
        cmd_id = cmd.get("id")
        if cmd_id in _processed_ids:
            continue
        _processed_ids.add(cmd_id)
        _send_cc(CC_ACK_ACCEPT, cmd_id % 128)
        try:
            data = _execute(cmd.get("op", ""), cmd.get("args") or {})
            _write_response(cmd_id, {"id": cmd_id, "ok": True, "data": data})
            _send_cc(CC_ACK_DONE, cmd_id % 128)
        except CommandError as exc:
            _write_response(
                cmd_id, {"id": cmd_id, "ok": False, "error": exc.code, "detail": exc.detail}
            )
            _send_cc(CC_ACK_ERROR, 2)
        except Exception as exc:  # never let a command kill the script
            _write_response(
                cmd_id, {"id": cmd_id, "ok": False, "error": "FL_ERROR", "detail": str(exc)}
            )
            _send_cc(CC_ACK_ERROR, 1)
        try:
            os.remove(path)
        except Exception:
            pass  # best effort; the server deletes cmd files it gets answers to


def _write_response(cmd_id, payload):
    # No tmp+rename: os.rename may be sandbox-blocked. The server's
    # wait_response re-parses on a partial read, so a direct write is safe.
    final = os.path.join(BRIDGE_DIR, "rsp_%d.json" % cmd_id)
    with open(final, "w") as fh:
        json.dump(payload, fh)


class CommandError(Exception):
    def __init__(self, code, detail):
        self.code = code
        self.detail = detail
        Exception.__init__(self, detail)


def _execute(op, args):
    global _live_channel
    if op == "ping":
        return {"fl_version": ui.getVersion(), "ppq": general.getRecPPQ()}
    if op == "get_project_state":
        return _project_state()
    if op == "list_patterns":
        return {"patterns": _list_patterns(), "selected": patterns.patternNumber()}
    if op == "list_channels":
        return {"channels": _list_channels(), "selected": channels.selectedChannel()}
    if op == "select_pattern":
        return _select_pattern(args["pattern"])
    if op == "transport":
        return _transport(args["action"])
    if op == "set_bpm":
        return _set_bpm(args["bpm"])
    if op == "select_target":
        return _select_target(args["pattern"], args["channel"])
    if op == "set_live_channel":
        _live_channel = args.get("channel")  # None resets to selected-channel
        return {"live_channel": _live_channel}
    raise CommandError("FL_ERROR", "unknown controller op: %s" % op)


def _current_bpm():
    bpm = mixer.getCurrentTempo()
    if bpm > 1000:  # some FL builds report tempo * 1000
        bpm = bpm / 1000.0
    return bpm


def _project_state():
    try:
        pos_ticks = transport.getSongPos(midi.SONGLENGTH_ABSTICKS)
    except Exception:
        pos_ticks = None
    return {
        "bpm": _current_bpm(),
        "playing": bool(transport.isPlaying()),
        "song_position_ticks": pos_ticks,
        "selected_pattern": patterns.patternNumber(),
        "selected_channel": channels.selectedChannel(),
        "ppq": general.getRecPPQ(),
        "pattern_count": patterns.patternCount(),
        "channel_count": channels.channelCount(),
    }


def _list_patterns():
    # Patterns are 1-indexed in the FL API.
    return [
        {"index": i, "name": patterns.getPatternName(i)}
        for i in range(1, patterns.patternCount() + 1)
    ]


def _list_channels():
    result = []
    for i in range(channels.channelCount()):
        entry = {"index": i, "name": channels.getChannelName(i)}
        try:
            entry["type"] = channels.getChannelType(i)
        except Exception:
            entry["type"] = None
        result.append(entry)
    return result


def _select_pattern(pattern):
    # patternCount() only counts patterns with content/names, so it reports 0
    # in a fresh project even though pattern 1 exists and is selected. Accept
    # anything up to the count or the current selection, whichever is higher.
    highest = max(patterns.patternCount(), patterns.patternNumber())
    if pattern < 1 or pattern > highest:
        raise CommandError(
            "PATTERN_NOT_FOUND",
            "pattern %s out of range 1..%d" % (pattern, highest),
        )
    patterns.jumpToPattern(pattern)
    return {"selected_pattern": patterns.patternNumber()}


def _transport(action):
    if action == "play":
        if not transport.isPlaying():
            transport.start()
    elif action == "stop":
        transport.stop()
    elif action == "toggle":
        transport.start()
    else:
        raise CommandError("FL_ERROR", "unknown transport action: %s" % action)
    return {"playing": bool(transport.isPlaying())}


def _set_bpm(bpm):
    general.processRECEvent(
        midi.REC_Tempo, int(round(bpm * 1000)), midi.REC_Control | midi.REC_UpdateControl
    )
    return {"bpm": _current_bpm()}


def _select_target(pattern, channel):
    """Point FL's UI at (pattern, channel) and open its piano roll, so the
    piano roll script — which always acts on the open piano roll — hits the
    right notes."""
    _select_pattern(pattern)
    if channel < 0 or channel >= channels.channelCount():
        raise CommandError(
            "CHANNEL_NOT_FOUND",
            "channel %s out of range 0..%d" % (channel, channels.channelCount() - 1),
        )
    channels.selectOneChannel(channel)
    ui.showWindow(midi.widPianoRoll)
    return {
        "selected_pattern": patterns.patternNumber(),
        "selected_channel": channels.selectedChannel(),
    }
