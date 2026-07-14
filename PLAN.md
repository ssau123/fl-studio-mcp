# FL Studio MCP Server — Plan

## Context

Goal: an MCP server that lets Claude read, create, and modify notes in FL Studio's piano roll and play MIDI into the channel rack live. FL Studio's Python API is split across two sandboxed surfaces that cannot talk to the network, so the server (a normal local Python process using FastMCP) bridges to FL via **virtual MIDI ports (loopMIDI) for signaling/live notes** and **JSON files for structured data**. This is the pattern both prior art projects (rosasynthesiz/flstudio-mcp, karl-andres/fl-studio-mcp) converged on independently.

**Decisions already made with the user:**
- Piano roll ops trigger via **auto-keystroke** (server focuses FL window, sends Ctrl+Alt+Y to re-run the armed script) with a **manual fallback** ("press Ctrl+Alt+Y in FL now") when focus/keystroke fails.
- Project lives at `C:\Users\Scott\Documents\Projects\fl-studio-mcp` (new folder, `git init`, uv/pyproject.toml). This plan becomes `PLAN.md` at its root.
- Windows first (loopMIDI); macOS is a Later item.
- No implementation code until PLAN.md is approved. First execution step is just: create repo + PLAN.md and stop for review. *(Approving this plan = approving PLAN.md's content, so implementation proceeds through the milestones after that.)*

**Borrowed / avoided from prior art:**
- Borrow (rosasynthesiz): snapshot → write → readback → verify → rollback safety layer; server process owns the MIDI ports for its lifetime.
- Borrow (karl-andres): MIDI-as-doorbell + JSON-files-as-payload; Ctrl+Alt+Y re-trigger of the piano roll script.
- Avoid: rosasynthesiz's 67-tool sprawl (v1 is ~10 tools); karl-andres's blind fire-and-forget keystroke (we verify via response file + timeout, and fall back to a manual prompt).
- Reference: IL-Group/FL-Studio-API-Stubs (`pip install fl-studio-api-stubs`) for typed API signatures during development.

---

## 1. Architecture

```
┌──────────────────────────┐
│  Claude Code / Desktop   │  MCP client
└─────────────┬────────────┘
              │  MCP over stdio (JSON-RPC): tool calls / results
┌─────────────▼────────────┐
│   FastMCP server (py)    │  normal local process; owns ports, timeouts,
│   server/main.py         │  beat↔tick conversion, snapshots, verify logic
└───┬───────────┬──────────┘
    │           │
    │           │  JSON command/response files (atomic tmp+rename)
    │           │  %LOCALAPPDATA%\flmcp\bridge\
    │           │        cmd_<id>.json  /  rsp_<id>.json
    │           │
    │  virtual MIDI via python-rtmidi
    │    port "FLMCP Cmd"  → doorbell CCs + live note on/off →
    │    port "FLMCP Ack"  ← acks/heartbeat (device.midiOutMsg) ←
    │           │
┌───▼───────────▼──────────────────────────────────────────────┐
│ FL STUDIO                                                    │
│  ┌─────────────────────────────┐   ┌───────────────────────┐ │
│  │ Controller script            │   │ Piano roll script     │ │
│  │ device_FLMCP.py              │   │ FLMCP Bridge.pyscript │ │
│  │ (MIDI Controller Scripting:  │   │ (flpianoroll module;  │ │
│  │  transport, patterns,        │   │  reads pr_cmd.json,   │ │
│  │  channels, mixer, ui,        │   │  edits score, writes  │ │
│  │  general, device)            │   │  pr_rsp.json)         │ │
│  └─────────────┬───────────────┘   └───────────▲───────────┘ │
│                │ selects pattern/channel,       │ re-run via  │
│                │ opens piano roll (ui)          │ Ctrl+Alt+Y  │
└────────────────┴────────────────────────────────┴─────────────┘
                       ▲ keystroke sent by server (pywin32 focus + SendInput),
                         fallback: user presses it manually
```

**What flows over each link and why:**

| Link | Carries | Why this link |
|---|---|---|
| stdio (MCP) | Tool calls, JSON results, errors | Standard MCP transport |
| MIDI "FLMCP Cmd" → FL | (a) Doorbell CC (announce "cmd_<id>.json is ready"), (b) real-time note on/off for live play | MIDI is the only push channel into FL; low latency (~1 ms), but 7-bit — so it carries *signals*, never structured data |
| MIDI "FLMCP Ack" ← FL | Command acks, error codes, heartbeat | Controller script can push out via `device.midiOutMsg`; lets the server distinguish "FL busy" from "FL absent" without polling files |
| JSON files (both directions) | Note arrays, pattern/channel listings, project state, snapshots | Unlimited size, human-debuggable, atomic via tmp+rename; both FL script surfaces have file I/O (no network) |
| Keystroke (Ctrl+Alt+Y) | Trigger to re-run the armed piano roll script | Only mechanism to run a piano roll script programmatically; FL API cannot launch them |

The **controller script** handles everything the MIDI-scripting API covers (transport, selection, live notes, project metadata). The **piano roll script** handles only what it alone can do: reading/writing `flpianoroll.score`. It always operates on the *currently open* piano roll, so the controller script first selects the target pattern + channel and opens the piano roll window before the keystroke fires.

---

## 2. Bridge protocol

### 2.1 File exchange (structured data)

Bridge dir: `%LOCALAPPDATA%\flmcp\bridge\` (created by installer; path also written into both FL scripts at install time).

- **Command:** server writes `cmd_<id>.json.tmp`, renames to `cmd_<id>.json` (atomic on NTFS), then sends the doorbell. `id` = monotonically increasing integer, persisted per session.
- **Response:** FL-side script writes `rsp_<id>.json.tmp` → rename. Server polls for `rsp_<id>.json` (50 ms interval, per-op timeout: 2 s controller ops, 10 s piano-roll ops to allow for focus + keystroke).
- **Envelope:**
  ```json
  { "id": 42, "op": "read_notes", "args": { ... } }
  { "id": 42, "ok": true, "data": { ... } }        // or
  { "id": 42, "ok": false, "error": "PATTERN_NOT_FOUND", "detail": "..." }
  ```
- **Cleanup:** server deletes both files after reading the response; on startup it purges any `cmd_*/rsp_*` older than 10 minutes (stale from a crash). IDs make stale files harmless — the server only accepts the ID it's waiting for.

### 2.2 MIDI signaling (7-bit-safe by design)

No note *data* ever travels over MIDI as encoded bytes — only signals and real-time notes:

| Message | Meaning |
|---|---|
| CC 110, value = `id % 128` (Cmd port) | Doorbell: "command file `id` is ready" — controller script's `OnControlChange` reads the file immediately instead of waiting for `OnIdle` polling |
| CC 111, value = `id % 128` (Ack port) | "Command `id` accepted, executing" |
| CC 112, value = `id % 128` (Ack port) | "Response file for `id` written" |
| CC 113, value = error code (Ack port) | Fast-path error (e.g. 1 = busy, 2 = unknown op) — details in rsp file if one exists |
| CC 127 value 127 ↔ echo | Ping/heartbeat (server sends on Cmd, script echoes on Ack) |
| Note On/Off, any pitch/velocity (Cmd port) | Live-play events, forwarded verbatim to the target channel |

The controller script also polls the bridge dir in `OnIdle` (~every 100 ms) as a belt-and-suspenders path in case a doorbell CC is dropped.

**Note timing units:** the tool API speaks **beats as floats** (start `1.0` = beat 1, length `0.5` = eighth note). The server converts to ticks using the project PPQ, which the FL side reports in every response (`general.getRecPPQ()` controller-side, `score.PPQ` piano-roll-side). Raw ticks are also accepted/returned for round-trip fidelity.

**Note record schema (both directions):**
```json
{ "pitch": 60, "start_ticks": 0, "length_ticks": 96,
  "velocity": 100, "pan": 0.5, "midi_channel": 0, "slide": false, "muted": false }
```
`velocity` is 0–127 in the tool API; the piano roll script converts to/from `flpianoroll` 0.0–1.0 floats.

### 2.3 Write success = readback, not ack

A write is only reported successful when: (1) ack CC received, (2) `rsp_<id>.json` appears, (3) the response contains the **full post-write note list**, and (4) the server verifies every written note appears in it (tick-exact match on pitch/start/length/velocity). Anything less returns an MCP error naming which step failed.

### 2.4 Piano roll trigger sequence (the fragile part, made explicit)

1. Server → controller script: `select_target {pattern, channel}` → `patterns.jumpToPattern`, `channels.selectOneChannel`, `ui.showWindow(midi.widPianoRoll)`; controller confirms selection in its response.
2. Server writes `cmd_<id>.json` with the piano-roll op.
3. Server focuses the FL Studio window (pywin32 `FindWindow` + `SetForegroundWindow`) and sends **Ctrl+Alt+Y** via `SendInput`.
4. Armed script (`FLMCP Bridge.pyscript`) re-runs: reads the newest `cmd_*.json` addressed to it, applies/reads `flpianoroll.score`, writes `rsp_<id>.json`. It runs headless (no `ScriptDialog`), so re-running never pops UI.
5. If no response within 10 s → server retries the keystroke once → if still nothing, returns:
   `"Piano roll script didn't respond. In FL Studio press Ctrl+Alt+Y now (or run Tools > Scripting > FLMCP Bridge once to arm it), then retry."`
   A follow-up `retry_pending` isn't needed — the command file stays until timeout+grace, so the user's manual keypress completes the *same* command and the next tool call reads the result.

**Arming:** once per FL session the user runs FLMCP Bridge from the piano roll Tools > Scripting menu. `ping` reports armed-state as unknown until the first successful piano-roll op, then caches it.

---

## 3. MCP tools (v1)

Ten tools. Every tool returns structured JSON; every error is one of the typed errors in §5.

| # | Tool | FL mechanism | API modules |
|---|---|---|---|
| 1 | `ping()` | MIDI echo + file round-trip | `device` |
| 2 | `get_project_state()` | Controller cmd | `transport`, `mixer`, `patterns`, `general` |
| 3 | `list_patterns()` | Controller cmd | `patterns` |
| 4 | `list_channels()` | Controller cmd | `channels` |
| 5 | `select_pattern(pattern)` | Controller cmd | `patterns` |
| 6 | `transport_control(action)` | Controller cmd | `transport` |
| 7 | `set_bpm(bpm)` | Controller cmd | `general` (`processRECEvent` + `midi.REC_Tempo`) |
| 8 | `read_piano_roll_notes(pattern, channel)` | Controller select + PR script | `patterns`, `channels`, `ui` + `flpianoroll` |
| 9 | `write_notes(pattern, channel, notes[], mode)` | Controller select + PR script | same as #8 |
| 10 | `send_live_midi(events[], channel?)` | Real-time MIDI forward | `channels` (`midiNoteOn`) |
| 11 | `undo_last_write()` | Re-write from snapshot (uses #9 path) | `flpianoroll` |

Details:

1. **`ping()`** — In: none. Out: `{server_ok, midi_ports_found, controller_alive, pr_script_armed: true|false|"unknown", fl_version}`. Errors: `PORTS_MISSING`, `FL_NOT_RESPONDING`. This is the diagnostic the user runs first, always.
2. **`get_project_state()`** — Out: `{bpm, playing, song_position_beats, selected_pattern, selected_channel, ppq, pattern_count, channel_count}` via `mixer.getCurrentTempo()`, `transport.isPlaying()`, `transport.getSongPos()`, `patterns.patternNumber()`, `channels.selectedChannel()`, `general.getRecPPQ()`.
3. **`list_patterns()`** — Out: `[{index, name, is_selected}]` via `patterns.patternCount()`, `patterns.getPatternName(i)`.
4. **`list_channels()`** — Out: `[{index, name, type, is_selected}]` via `channels.channelCount()`, `channels.getChannelName(i)`, `channels.getChannelType(i)`.
5. **`select_pattern(pattern: int|str)`** — accepts index or exact name; resolves name via list. `patterns.jumpToPattern(n)`. Errors: `PATTERN_NOT_FOUND` (message lists available patterns).
6. **`transport_control(action: "play"|"stop"|"toggle")`** — `transport.start()` / `transport.stop()` / `transport.globalTransport`. Out: resulting `{playing, position_beats}`.
7. **`set_bpm(bpm: float, 20–522)`** — `general.processRECEvent(midi.REC_Tempo, int(bpm*1000), midi.REC_Control | midi.REC_UpdateControl)` (the API has no direct tempo setter). Out: readback `{bpm}` from `mixer.getCurrentTempo()`; mismatch → `WRITE_VERIFY_FAILED`.
8. **`read_piano_roll_notes(pattern, channel)`** — Out: `{ppq, notes: [note records §2.2], count}`. Errors: `PATTERN_NOT_FOUND`, `CHANNEL_NOT_FOUND`, `PR_SCRIPT_NOT_ARMED`, `PR_TRIGGER_TIMEOUT`. Side effect (documented in the tool description): switches FL's visible pattern/channel selection.
9. **`write_notes(pattern, channel, notes[], mode: "replace"|"append")`** — notes accepted in beats (`start`, `length` floats) or ticks; velocity 0–127 default 100. `replace` = `score.clear(False)` then `score.addNote` each; `append` = add only. Snapshot taken first (§4). Out: `{written, total_after, verified: true, snapshot_id}`. Errors: as #8 plus `WRITE_VERIFY_FAILED` (auto-rollback attempted, result reported).
10. **`send_live_midi(events[], channel?)`** — events: `{pitch, velocity, at_ms, duration_ms}`; server schedules real note-on/off on the Cmd port with `time.perf_counter` pacing; controller script forwards each to the target channel via `channels.midiNoteOn(ch, pitch, vel)` (note-off = velocity 0). `channel` defaults to FL's selected channel. Max horizon 30 s in v1. Out: `{events_sent, duration_ms}`. Errors: `FL_NOT_RESPONDING`, `CHANNEL_NOT_FOUND`. Latency note: doorbell-forwarding adds ~ms; acceptable for auditioning, not for recording-tight timing.
11. **`undo_last_write()`** — Out: `{restored_snapshot_id, note_count}`. Errors: `NO_SNAPSHOT`.

---

## 4. Safety / undo

- **Snapshot before every write:** `write_notes` internally performs a read first and saves it to `%LOCALAPPDATA%\flmcp\snapshots\<timestamp>_<pattern>_<channel>.json` (kept: last 20). The snapshot id is returned to the client.
- **Readback verify:** §2.3 — success is only claimed after the post-write note list confirms the intent.
- **Rollback:** `undo_last_write` replays the snapshot via the same write path (`replace` mode) and verifies it too. On `WRITE_VERIFY_FAILED`, the server attempts rollback automatically and reports both outcomes.
- **FL-native undo still works:** piano roll script edits land in FL's own undo history, so Ctrl+Z in FL is an independent escape hatch (mentioned in error messages).
- **Scope guard:** the piano roll script refuses commands whose `id` it has already processed (idempotency against double keystrokes).

## 5. Failure modes → MCP errors

| Failure | Detection | MCP error (typed) + message gist |
|---|---|---|
| loopMIDI ports don't exist | rtmidi port enumeration at server start / per call | `PORTS_MISSING`: "Create ports 'FLMCP Cmd' and 'FLMCP Ack' in loopMIDI (see install/README)" |
| FL not running / controller script not enabled | Ping echo times out (1 s) | `FL_NOT_RESPONDING`: "Start FL Studio and enable 'FLMCP' under Options > MIDI settings (input: FLMCP Cmd, output: FLMCP Ack, port numbers set)" |
| PR script never armed this session | Keystroke sent, no rsp file, retry failed | `PR_SCRIPT_NOT_ARMED`: "Open a piano roll, run Tools > Scripting > FLMCP Bridge once, then retry" |
| FL window can't be focused (elevated/minimized-to-tray) | `SetForegroundWindow` fails | `PR_TRIGGER_TIMEOUT` with manual instruction: "Press Ctrl+Alt+Y in FL now, then retry — the command is still queued" |
| Stale cmd/rsp files after a crash | Startup sweep; ID matching | silent cleanup; never an error |
| Two FL commands overlap | Server serializes all bridge ops behind one asyncio lock | not possible by construction; `BUSY` returned only if a PR op is mid-flight >10 s |
| Note data out of range | Server-side pydantic validation before anything touches FL | standard MCP invalid-params with the offending field |
| Pattern/channel name ambiguity | Name resolution finds 0 or >1 | `PATTERN_NOT_FOUND` / `CHANNEL_NOT_FOUND`, message lists candidates |

## 6. Project structure & install

```
fl-studio-mcp/
├── PLAN.md
├── README.md
├── pyproject.toml            # uv; deps: fastmcp, python-rtmidi, pywin32, pydantic
├── server/
│   ├── main.py               # FastMCP app + tool definitions
│   ├── bridge/
│   │   ├── midi_link.py      # port discovery, doorbell/ack, live-note scheduler
│   │   ├── file_link.py      # atomic cmd/rsp exchange, timeouts, cleanup
│   │   ├── trigger.py        # FL window focus + Ctrl+Alt+Y (pywin32)
│   │   └── protocol.py       # envelope + note models (pydantic), beat↔tick
│   └── snapshots.py
├── fl/
│   ├── hardware/FLMCP/device_FLMCP.py     # controller script (single file, stdlib-only)
│   └── pianoroll/FLMCP Bridge.pyscript    # piano roll script (single file)
├── install/
│   ├── install.ps1
│   └── manual_test_checklist.md
└── tests/                    # unit tests for protocol/conversion (no FL needed)
```

**install.ps1 steps:** (1) copy `fl/hardware/FLMCP/` → `Documents\Image-Line\FL Studio\Settings\Hardware\FLMCP\`; (2) copy the `.pyscript` → `...\Settings\Piano roll scripts\`; (3) write the bridge-dir path into both scripts' config header; (4) check loopMIDI is installed and print exact port names to create (`FLMCP Cmd`, `FLMCP Ack` — loopMIDI has no CLI, so port creation is a guided manual step); (5) print the MCP registration snippet for `claude mcp add` / `claude_desktop_config.json` (stdio, `uv run`); (6) print the one-time FL steps: enable controller script in MIDI settings, arm the piano roll script.

**Manual test checklist (run after each milestone):** ping succeeds with FL closed → correct error; with FL open → all green. Play/stop reflects in FL. BPM set to 97.5 shows 97.5. Live MIDI audibly plays the selected channel. Read of a hand-entered 4-note pattern returns exactly those notes (pitch/start/length/velocity). Write of a C-major scale appears in the piano roll and re-read matches. `undo_last_write` restores the prior notes. Kill the server mid-write → restart → no stale-file errors.

## 7. Milestones (each independently testable)

- **M1 — Skeleton + handshake:** repo scaffold, FastMCP server with `ping`, controller script with echo + file round-trip, installer copies scripts. *Test: ping all-green; each failure mode in §5 rows 1–2 produces its exact error.*
- **M2 — Transport + project state:** tools 2–7 (state, lists, select, play/stop, BPM). *Test: checklist transport/BPM items.*
- **M3 — Live MIDI:** `send_live_midi` scheduler + controller forwarding. *Test: Claude plays an audible arpeggio on a chosen channel.*
- **M4 — Note read:** piano roll script, trigger.py (focus + keystroke + manual fallback), `read_piano_roll_notes`. *Test: hand-entered notes round-trip exactly; unarmed-script error path works.*
- **M5 — Note write + verify + undo:** `write_notes` (both modes), snapshots, readback verify, `undo_last_write`. *Test: write/re-read/undo checklist items; forced verify-failure reports rollback.*
- **M6 — Polish:** installer hardening, README with screenshots of FL settings, error-message copyediting, stale-file sweep, `uv run` end-to-end from a fresh clone.

## Later (explicitly out of v1)

macOS (IAC Driver + AppleScript focus/Cmd+Opt+Y) · mixer tools (volume/pan/mute/routing) · plugin parameter read/write (`plugins` module) · playlist/arrangement placement · pattern create/clone/rename · step-sequencer tools (`channels.get/setGridBit`) · MIDI file export/import · note color/groups/slide-note authoring beyond passthrough · markers, time signatures, scale helpers · streaming/long-horizon live performance · multi-project or multi-FL-instance support.

## Implementation notes (post-approval deviations)

- **python-rtmidi replaced by a ctypes WinMM backend** (`server/bridge/winmidi.py`): the python-rtmidi 1.5.8 wheel hard-crashes (heap corruption, 0xc0000374) on import under Python 3.13 on Windows. v1 is Windows-only, so the server talks to `winmm.dll` directly — no native dependencies at all. Revisit rtmidi (or mido) when macOS support lands.
- **pywin32 not needed**: window focus + Ctrl+Alt+Y injection in `trigger.py` also uses ctypes/user32 directly.
- **Cmd-file cleanup**: the FL-side script that handles a command deletes its `cmd_<id>.json` (the server still deletes `rsp_<id>.json` and sweeps stale files) — slightly cleaner than the server deleting both.

## Verification (overall)

No automated FL integration tests are possible (FL is GUI-only), so: unit tests for `protocol.py` (beat↔tick, envelope, validation) run via `uv run pytest`; everything else via `install/manual_test_checklist.md`, executed with FL Studio 2025 open after each milestone. End-to-end acceptance: from Claude Code, register the server and run the conversation "read what's in pattern 1, transpose it up a fifth, write it back, play it" — must complete with verified writes and audible playback.
