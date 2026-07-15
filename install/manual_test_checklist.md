# Manual test checklist

Run the relevant section after each milestone, with FL Studio 2025 open on a
throwaway project. All tool calls happen from the MCP client (Claude Code:
`claude` in this repo after `claude mcp add fl-studio -- python -m server.main`).

## M1 — Handshake

- [ ] With loopMIDI ports **deleted**: `ping` → `midi_ports_found` false + hint to create them.
- [ ] Ports created, FL **closed**: `ping` → `controller_alive: false` + hint about FL MIDI settings.
- [ ] FL open, FLMCP enabled in MIDI settings: `ping` → `controller_alive: true`, `fl_version` populated, `ppq` present.

## M2 — Transport & state

- [ ] `get_project_state` shows the BPM visible in FL's toolbar.
- [ ] `transport_control play` starts playback; `stop` stops it; FL's UI reflects both.
- [ ] `set_bpm 97.5` → FL toolbar shows 97.500; tool returns `bpm: 97.5`.
- [ ] `list_patterns` / `list_channels` names match the project exactly.
- [ ] `select_pattern` by name and by index both move FL's pattern selector.

## M3 — Live MIDI

- [ ] `send_live_midi` with a 4-note arpeggio (e.g. C-E-G-C, 200 ms apart) is audible on the selected channel.
- [ ] Passing `channel` by name plays a *different* channel than the selected one.
- [ ] No stuck notes after playback ends (all note-offs delivered).

## M4 — Note read

- [ ] Hand-enter 4 notes in pattern 1, channel 0 (varied pitch/length/velocity). `read_piano_roll_notes(1, 0)` returns exactly those notes — check pitch, start, length, velocity against the piano roll.
- [ ] FL minimized: the read still works (window is restored + focused) OR fails with the manual Ctrl+Alt+Y instruction, and pressing Ctrl+Alt+Y then retrying succeeds.
- [ ] Fresh FL restart, script not yet armed: clear `PR_SCRIPT_NOT_ARMED`-style error telling you to run Tools > Scripting > FLMCP Bridge.

## M5 — Note write + undo

- [ ] `write_notes` (replace) of a C-major scale appears in the piano roll; a follow-up read matches; result says `verified: true`.
- [ ] `write_notes` (append) keeps the existing notes and adds the new ones.
- [ ] `undo_last_write` restores the pre-write state exactly.
- [ ] FL's own Ctrl+Z also undoes a scripted write (native undo integration).

## M6 — Robustness

- [ ] Kill the MCP server mid-write, restart it: next tool call works; no stale-file errors; the bridge dir (`Documents\Image-Line\FL Studio\Settings\Piano roll scripts\flmcp-bridge`) doesn't accumulate junk (>10 min old files get swept at startup; the FL-side scripts can't delete files, so the server owns all cleanup).
- [ ] Fresh clone → `install\install.ps1` → checklist M1 passes end-to-end.

## Acceptance (end of v1)

- [ ] In one conversation: "read what's in pattern 1, transpose it up a fifth, write it back, play it" completes with verified writes and audible playback.
