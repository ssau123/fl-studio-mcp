"""Bridge protocol: command envelopes, note records, beat/tick conversion.

Pure data logic — no MIDI, no file I/O — so everything here is unit-testable
without FL Studio. The FL-side scripts read/write the same JSON shapes with
plain dicts (they can't use pydantic).
"""
from __future__ import annotations

from collections import Counter
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator


class ErrorCode(str, Enum):
    PORTS_MISSING = "PORTS_MISSING"
    FL_NOT_RESPONDING = "FL_NOT_RESPONDING"
    PR_SCRIPT_NOT_ARMED = "PR_SCRIPT_NOT_ARMED"
    PR_TRIGGER_TIMEOUT = "PR_TRIGGER_TIMEOUT"
    PATTERN_NOT_FOUND = "PATTERN_NOT_FOUND"
    CHANNEL_NOT_FOUND = "CHANNEL_NOT_FOUND"
    WRITE_VERIFY_FAILED = "WRITE_VERIFY_FAILED"
    NO_SNAPSHOT = "NO_SNAPSHOT"
    BUSY = "BUSY"
    FL_ERROR = "FL_ERROR"


class BridgeError(Exception):
    """Raised by bridge layers; FastMCP surfaces str(exc) as the tool error."""

    def __init__(self, code: ErrorCode, message: str):
        self.code = code
        self.message = message
        super().__init__(f"{code.value}: {message}")


def beats_to_ticks(beats: float, ppq: int) -> int:
    return round(beats * ppq)


def ticks_to_beats(ticks: int, ppq: int) -> float:
    return ticks / ppq


class NoteRecord(BaseModel):
    """One piano roll note as exchanged with FL (times always in ticks)."""

    pitch: int = Field(ge=0, le=127, description="MIDI note number, 60 = C5 in FL")
    start_ticks: int = Field(ge=0)
    length_ticks: int = Field(gt=0)
    velocity: int = Field(default=100, ge=0, le=127)
    pan: float = Field(default=0.5, ge=0.0, le=1.0)
    midi_channel: int = Field(default=0, ge=0, le=15, description="FL note color group")
    slide: bool = False
    muted: bool = False

    def identity(self) -> tuple:
        """Fields compared during write verification (tick-exact)."""
        return (self.pitch, self.start_ticks, self.length_ticks, self.velocity)

    def to_api(self, ppq: int) -> dict:
        d = self.model_dump()
        d["start_beats"] = ticks_to_beats(self.start_ticks, ppq)
        d["length_beats"] = ticks_to_beats(self.length_ticks, ppq)
        return d


class NoteInput(BaseModel):
    """Note as accepted by the write_notes tool: beats (floats) or raw ticks."""

    pitch: int = Field(ge=0, le=127)
    start: Optional[float] = Field(default=None, ge=0, description="Start in beats (0 = pattern start)")
    length: Optional[float] = Field(default=None, gt=0, description="Length in beats (0.25 = 16th note)")
    start_ticks: Optional[int] = Field(default=None, ge=0)
    length_ticks: Optional[int] = Field(default=None, gt=0)
    velocity: int = Field(default=100, ge=0, le=127)
    pan: float = Field(default=0.5, ge=0.0, le=1.0)
    midi_channel: int = Field(default=0, ge=0, le=15)
    slide: bool = False
    muted: bool = False

    @model_validator(mode="after")
    def _require_timing(self) -> "NoteInput":
        if self.start is None and self.start_ticks is None:
            raise ValueError("note needs 'start' (beats) or 'start_ticks'")
        if self.length is None and self.length_ticks is None:
            raise ValueError("note needs 'length' (beats) or 'length_ticks'")
        return self

    def to_record(self, ppq: int) -> NoteRecord:
        start = self.start_ticks if self.start_ticks is not None else beats_to_ticks(self.start, ppq)
        length = self.length_ticks if self.length_ticks is not None else beats_to_ticks(self.length, ppq)
        return NoteRecord(
            pitch=self.pitch,
            start_ticks=start,
            length_ticks=length,
            velocity=self.velocity,
            pan=self.pan,
            midi_channel=self.midi_channel,
            slide=self.slide,
            muted=self.muted,
        )


class LiveEvent(BaseModel):
    """One scheduled note for send_live_midi."""

    pitch: int = Field(ge=0, le=127)
    velocity: int = Field(default=100, ge=1, le=127)
    at_ms: int = Field(default=0, ge=0, description="Onset relative to call time")
    duration_ms: int = Field(default=250, gt=0)


class Command(BaseModel):
    id: int
    target: Literal["controller", "pianoroll"]
    op: str
    args: dict[str, Any] = Field(default_factory=dict)


def notes_from_response(raw_notes: list[dict]) -> list[NoteRecord]:
    return [NoteRecord(**n) for n in raw_notes]


def verify_written(written: list[NoteRecord], after: list[NoteRecord]) -> list[NoteRecord]:
    """Return written notes NOT found in the post-write readback (empty = verified).

    Duplicate-aware: writing the same note twice requires it to appear twice.
    """
    available = Counter(n.identity() for n in after)
    missing = []
    for note in written:
        if available[note.identity()] > 0:
            available[note.identity()] -= 1
        else:
            missing.append(note)
    return missing
