import pytest

from pianoforge.core import schedule
from pianoforge.core.models import Note, Score


def test_tempo_map_constant():
    tm = schedule.TempoMap([(0.0, 120.0)])
    assert tm.bpm_at(0.0) == 120.0
    assert tm.bpm_at(100.0) == 120.0
    assert tm.seconds_to_beats(1.0) == pytest.approx(2.0)   # 120 bpm = 2 beats/s
    assert tm.beats_to_seconds(2.0) == pytest.approx(1.0)


def test_tempo_map_change():
    tm = schedule.TempoMap([(0.0, 120.0), (2.0, 60.0)])
    assert tm.seconds_to_beats(2.0) == pytest.approx(4.0)
    assert tm.seconds_to_beats(4.0) == pytest.approx(6.0)  # +2s @ 60bpm = +2 beats
    assert tm.beats_to_seconds(6.0) == pytest.approx(4.0)
    assert tm.beats_to_seconds(4.0) == pytest.approx(2.0)


def test_tempo_map_handles_unsorted_and_missing_zero():
    tm = schedule.TempoMap([(2.0, 90.0)])
    assert tm.entries[0][0] == 0.0  # a segment is prepended at t=0


def test_ticks_and_seconds():
    assert schedule.ticks_to_seconds(480, 120.0, 480) == pytest.approx(0.5)
    assert schedule.seconds_to_ticks(0.5, 120.0, 480) == 480


def test_quantize_snaps_to_grid():
    notes = [Note(pitch=60, start=0.24, duration=0.30)]
    snapped = schedule.quantize_notes(notes, grid=0.25)
    assert snapped[0].start == pytest.approx(0.25)


def test_quantize_strength_partial():
    notes = [Note(pitch=60, start=0.10, duration=0.1)]
    half = schedule.quantize_notes(notes, grid=0.25, strength=0.5)
    assert half[0].start == pytest.approx(0.10 + (0.0 - 0.10) * 0.5)


def test_humanize_is_deterministic_with_seed():
    notes = [Note(pitch=60, start=1.0, duration=0.5, velocity=100)]
    a = schedule.humanize_notes(notes, seed=7)
    b = schedule.humanize_notes(notes, seed=7)
    assert a[0].start == b[0].start
    assert abs(a[0].start - 1.0) <= 0.012


def test_bar_beat():
    score = Score(tempo_map=[(0.0, 120.0)], time_signature=(4, 4))
    assert schedule.bar_beat(score, 0.0) == (1, 1.0)
    assert schedule.bar_beat(score, 2.0) == (2, 1.0)  # 4 beats = end of bar 1
