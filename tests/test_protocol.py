import pytest
from pydantic import ValidationError

from server.bridge.protocol import (
    NoteInput,
    NoteRecord,
    beats_to_ticks,
    notes_from_response,
    ticks_to_beats,
    verify_written,
)


def note(pitch=60, start=0, length=96, vel=100):
    return NoteRecord(pitch=pitch, start_ticks=start, length_ticks=length, velocity=vel)


class TestConversion:
    def test_round_trip_at_default_ppq(self):
        for beats in (0.0, 0.25, 1.0, 3.5, 16.0):
            assert ticks_to_beats(beats_to_ticks(beats, 96), 96) == beats

    def test_high_ppq(self):
        assert beats_to_ticks(0.5, 960) == 480

    def test_rounding(self):
        # 1/3 beat at PPQ 96 = 32 ticks exactly; 0.3 beats rounds
        assert beats_to_ticks(1 / 3, 96) == 32
        assert beats_to_ticks(0.3, 96) == 29


class TestNoteInput:
    def test_beats_to_record(self):
        n = NoteInput(pitch=64, start=1.0, length=0.5, velocity=90)
        r = n.to_record(ppq=96)
        assert (r.pitch, r.start_ticks, r.length_ticks, r.velocity) == (64, 96, 48, 90)

    def test_ticks_take_precedence(self):
        n = NoteInput(pitch=60, start=1.0, length=1.0, start_ticks=7, length_ticks=13)
        r = n.to_record(ppq=96)
        assert (r.start_ticks, r.length_ticks) == (7, 13)

    def test_missing_timing_rejected(self):
        with pytest.raises(ValidationError):
            NoteInput(pitch=60, length=1.0)
        with pytest.raises(ValidationError):
            NoteInput(pitch=60, start=0.0)

    def test_out_of_range_rejected(self):
        with pytest.raises(ValidationError):
            NoteInput(pitch=128, start=0.0, length=1.0)
        with pytest.raises(ValidationError):
            NoteInput(pitch=60, start=0.0, length=1.0, velocity=200)
        with pytest.raises(ValidationError):
            NoteInput(pitch=60, start=0.0, length=0)


class TestNoteRecord:
    def test_to_api_includes_beats(self):
        d = note(start=48, length=96).to_api(ppq=96)
        assert d["start_beats"] == 0.5
        assert d["length_beats"] == 1.0

    def test_response_parsing(self):
        raw = [{"pitch": 60, "start_ticks": 0, "length_ticks": 96, "velocity": 100,
                "pan": 0.5, "midi_channel": 0, "slide": False, "muted": False}]
        parsed = notes_from_response(raw)
        assert parsed[0].identity() == (60, 0, 96, 100)


class TestVerifyWritten:
    def test_all_present(self):
        written = [note(60), note(64, start=96)]
        assert verify_written(written, list(written)) == []

    def test_missing_note_detected(self):
        written = [note(60), note(64, start=96)]
        missing = verify_written(written, [note(60)])
        assert [m.pitch for m in missing] == [64]

    def test_duplicates_counted(self):
        written = [note(60), note(60)]
        assert len(verify_written(written, [note(60)])) == 1
        assert verify_written(written, [note(60), note(60)]) == []

    def test_extra_notes_in_after_are_fine(self):
        # append mode: readback contains pre-existing notes too
        assert verify_written([note(60)], [note(60), note(72, start=192)]) == []

    def test_velocity_mismatch_is_a_miss(self):
        assert len(verify_written([note(60, vel=100)], [note(60, vel=99)])) == 1
