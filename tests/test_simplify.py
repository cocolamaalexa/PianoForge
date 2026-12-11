import pytest

from pianoforge.core import simplify
from pianoforge.core.models import Note


def test_dedupe_collapses_near_simultaneous_same_pitch():
    notes = [
        Note(pitch=60, start=0.0, duration=0.5, velocity=80),
        Note(pitch=60, start=0.001, duration=0.5, velocity=110),
    ]
    out = simplify.simplify_notes(notes)
    assert len(out) == 1
    assert out[0].velocity == 110  # the more prominent attack survives


def test_restrike_is_kept():
    # A real repeat starts later than the dedupe window and must never merge.
    notes = [
        Note(pitch=60, start=0.0, duration=0.5),
        Note(pitch=60, start=0.25, duration=0.5),
    ]
    assert len(simplify.simplify_notes(notes)) == 2


def test_polyphony_cap_keeps_melody_bass_and_prominent():
    notes = [Note(pitch=60 + i, start=0.0, duration=0.5, velocity=60 + i)
             for i in range(10)]
    out = simplify.simplify_notes(notes, max_polyphony=3)
    assert len(out) == 3
    # The highest (melody) and lowest (bass) notes always survive, plus the most
    # prominent of the rest.
    assert {n.pitch for n in out} == {60, 68, 69}


def test_polyphony_cap_never_drops_the_melody_note():
    notes = [
        Note(pitch=72, start=0.0, duration=0.5, velocity=20),  # quiet melody
        Note(pitch=55, start=0.0, duration=0.5, velocity=127),
        Note(pitch=58, start=0.0, duration=0.5, velocity=127),
        Note(pitch=61, start=0.0, duration=0.5, velocity=127),
    ]
    out = simplify.simplify_notes(notes, max_polyphony=2)
    pitches = {n.pitch for n in out}
    assert 72 in pitches  # melody kept even though it is the quietest
    assert 55 in pitches  # bass kept


def test_polyphony_cap_ignores_separated_onsets():
    notes = [
        Note(pitch=60, start=0.0, duration=0.1),
        Note(pitch=64, start=0.5, duration=0.1),
        Note(pitch=67, start=1.0, duration=0.1),
    ]
    # Each onset is its own cluster, so nothing is dropped.
    assert len(simplify.simplify_notes(notes, max_polyphony=2)) == 3


def test_min_duration_drops_fragments():
    notes = [
        Note(pitch=60, start=0.0, duration=0.01),
        Note(pitch=62, start=0.0, duration=0.5),
    ]
    out = simplify.simplify_notes(notes, min_duration=0.05)
    assert [n.pitch for n in out] == [62]


def test_output_is_sorted_by_start():
    notes = [
        Note(pitch=67, start=0.5, duration=0.2),
        Note(pitch=60, start=0.0, duration=0.2),
    ]
    out = simplify.simplify_notes(notes)
    assert [n.start for n in out] == [0.0, 0.5]


def test_empty_input():
    assert simplify.simplify_notes([]) == []


def test_trim_sustains_keeps_notes_of_other_pitches():
    # A different key starting 500 ms later must not shorten a held note - the
    # old rule capped it at 90 % of the gap, which made every note a ~50 ms
    # staccato blip.
    notes = [
        Note(pitch=60, start=0.0, duration=1.0),
        Note(pitch=62, start=0.5, duration=1.0),
        Note(pitch=64, start=1.0, duration=1.0),
    ]
    out = simplify.trim_sustains(notes)
    assert [round(n.duration, 3) for n in out] == [1.0, 1.0, 1.0]


def test_trim_sustains_keeps_a_held_note_over_a_busy_left_hand():
    notes = [Note(pitch=63, start=0.0, duration=1.2)]
    notes += [Note(pitch=48 + i % 3, start=i * 0.1, duration=0.08) for i in range(12)]
    out = simplify.trim_sustains(notes)
    held = [n for n in out if n.pitch == 63]
    assert [n.duration for n in held] == [1.2]


def test_trim_sustains_cuts_an_overextended_note_before_its_own_restrike():
    notes = [
        Note(pitch=60, start=0.0, duration=0.80),  # runs past the repeat
        Note(pitch=60, start=0.30, duration=0.20),
    ]
    out = simplify.trim_sustains(notes)
    first, second = out
    assert first.end == pytest.approx(0.30 - simplify.REPITCH_GAP)
    assert second.duration == 0.20


def test_trim_sustains_leaves_a_note_that_already_ends_in_time():
    notes = [
        Note(pitch=60, start=0.0, duration=0.10),
        Note(pitch=60, start=0.30, duration=0.10),
    ]
    out = simplify.trim_sustains(notes)
    assert [n.duration for n in out] == [0.10, 0.10]


def test_trim_sustains_empty():
    assert simplify.trim_sustains([]) == []


def test_simplify_notes_trim_to_onset_flag():
    notes = [
        Note(pitch=60, start=0.0, duration=0.90),  # over-extended detector note
        Note(pitch=60, start=0.50, duration=0.20),
    ]
    out = simplify.simplify_notes(notes, trim_to_onset=True)
    assert out[0].end == pytest.approx(0.50 - simplify.REPITCH_GAP)
    # Left untouched when the flag is off.
    assert simplify.simplify_notes(notes)[0].duration == 0.90
