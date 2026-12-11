import mido
import pytest

from pianoforge.core import midi_io


def _make_midi(path) -> None:
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))  # 120 bpm
    track.append(mido.MetaMessage("time_signature", numerator=4, denominator=4, time=0))
    track.append(mido.MetaMessage("key_signature", key="G", time=0))
    track.append(mido.Message("note_on", note=60, velocity=100, time=0))
    track.append(mido.Message("note_off", note=60, velocity=0, time=480))  # 1 beat
    track.append(mido.Message("note_on", note=64, velocity=80, time=0))
    track.append(mido.Message("note_on", note=67, velocity=80, time=0))
    track.append(mido.Message("note_off", note=64, velocity=0, time=480))
    track.append(mido.Message("note_off", note=67, velocity=0, time=0))
    mid.save(str(path))


def test_parse_midi_notes_and_timing(tmp_path):
    path = tmp_path / "song.mid"
    _make_midi(path)
    score = midi_io.load_midi(str(path))

    assert score.title == "song"
    assert score.source_kind == "midi"
    assert score.time_signature == (4, 4)
    assert score.key_signature == (1, 0)  # G major -> 1 sharp
    assert score.bpm == pytest.approx(120.0)
    assert len(score.notes) == 3

    by_pitch = {n.pitch: n for n in score.notes}
    assert set(by_pitch) == {60, 64, 67}
    assert by_pitch[60].start == pytest.approx(0.0, abs=1e-6)
    assert by_pitch[60].duration == pytest.approx(0.5, abs=1e-6)  # 1 beat @ 120bpm
    assert by_pitch[60].confidence == 1.0
    assert by_pitch[60].source == "midi"


def test_note_on_velocity_zero_is_note_off(tmp_path):
    path = tmp_path / "v0.mid"
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.Message("note_on", note=72, velocity=90, time=0))
    track.append(mido.Message("note_on", note=72, velocity=0, time=960))
    mid.save(str(path))

    score = midi_io.load_midi(str(path))
    assert len(score.notes) == 1
    assert score.notes[0].duration == pytest.approx(1.0, abs=1e-6)  # 2 beats @ 120bpm
