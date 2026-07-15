# fl-studio-mcp

MCP server that lets Claude work with FL Studio: read and write piano roll
notes, control the transport, and play MIDI into the channel rack live.

FL Studio's Python API has no network access, so the bridge is:
**loopMIDI virtual ports** for signaling + live notes, **JSON files** for
structured data, and two FL-side scripts —
a MIDI controller script (transport/state/selection) and a piano roll script
(note read/write, re-triggered via Ctrl+Alt+Y). The two scripts' file
sandboxes are disjoint, so each has its own command directory:
`Settings\Hardware\FLMCP` for the controller script and
`Settings\Piano roll scripts\flmcp-bridge` for the piano roll script (each is
the only location that script can touch). Full design: [PLAN.md](PLAN.md).

## Requirements

- Windows 10/11, FL Studio 2025 (21.2+)
- Python 3.10+
- [loopMIDI](https://www.tobias-erichsen.de/software/loopmidi.html)

## Install

```powershell
git clone <this repo>; cd fl-studio-mcp
pip install -e .            # or: uv sync
powershell -File install\install.ps1
```

`install.ps1` copies the two FL scripts into FL's Settings folders and prints
the remaining manual steps:

1. **loopMIDI:** create ports named exactly `FLMCP Cmd` and `FLMCP Ack`.
2. **FL Studio** — Options > MIDI settings:
   - Input `FLMCP Cmd`: enable, controller type **FLMCP**, assign a port number.
   - Output `FLMCP Ack`: enable, same port number.
3. **MCP client:**
   `claude mcp add fl-studio -- python -m server.main` (run from this repo), or
   the equivalent `claude_desktop_config.json` entry with `cwd` set to this repo.
4. **Once per FL session:** open any piano roll and run
   *Tools > Scripting > FLMCP Bridge* once — this "arms" the script so the
   server can re-run it automatically.

Then ask Claude to call `ping` — every field should be green, and it tells you
which hop is broken if not.

## Tools (v1)

| Tool | What it does |
|---|---|
| `ping` | Diagnose the whole bridge hop by hop |
| `get_project_state` | BPM, playing, selection, PPQ, counts |
| `list_patterns` / `list_channels` | Names + indices (patterns 1-based, channels 0-based) |
| `select_pattern` | By index or name |
| `transport_control` | play / stop / toggle |
| `set_bpm` | 20–522, verified by readback |
| `read_piano_roll_notes` | All notes of (pattern, channel), beats + ticks |
| `write_notes` | replace/append, snapshot first, verified by readback |
| `send_live_midi` | Real-time notes into the channel rack (≤ 30 s) |
| `undo_last_write` | Restore the pre-write snapshot |

Notes: `write_notes` takes note times in beats (`start`, `length` floats;
`0.25` = 16th note) or exact ticks. Piano roll tools switch FL's visible
pattern/channel selection — that's how the FL-side script targets them.

## Known limitations

- Note read/write needs FL's window to accept a Ctrl+Alt+Y keystroke; if the
  server can't focus FL, the error tells you to press it yourself (the command
  stays queued).
- The FL API cannot load plugins, load audio, or render audio — no tools try.
- `send_live_midi` is for auditioning; timing is not recording-tight.
- Windows only for now (macOS/IAC is on the Later list in PLAN.md).

## Development

```powershell
pip install -e . --group dev
pytest                     # unit tests: protocol/conversion, no FL needed
```

Manual end-to-end testing: [install/manual_test_checklist.md](install/manual_test_checklist.md).
