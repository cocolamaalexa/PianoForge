"""Black-MIDI imports: same-instant note stacks collapse, and stay playable."""

import io

import mido

from pianoforge.core import midi_io
from pianoforge.core.models import Note, Score


def _stacked_midi_bytes(pitch=60, copies=24, spread_ticks=0):
    """One MIDI note attacked ``copies`` times, ``spread_ticks`` apart."""
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    for i in range(copies):
        offset = spread_ticks if i else 0
        track.append(mido.Message("note_on", note=pitch, velocity=90 + i, time=offset))
    # note_off is a delta too: only the first copy waits a quarter note.
    for i in range(copies):
        track.append(mido.Message("note_off", note=pitch, velocity=0, time=480 if i == 0 else 0))
    buffer = io.BytesIO()
    mid.save(file=buffer)
    return buffer.getvalue()


def test_stacked_attacks_collapse_to_one_note():
    score = midi_io.parse_midi(_stacked_midi_bytes(copies=24))
    assert len(score.notes) == 1
    note = score.notes[0]
    assert note.pitch == 60
    assert note.start == 0.0
    assert note.velocity == 113          # the hardest strike of the stack
    assert note.duration == 0.5           # the longest tail survives


def test_distinct_onsets_are_not_merged():
    score = midi_io.parse_midi(_stacked_midi_bytes(copies=4, spread_ticks=480))
    assert len(score.notes) == 4
    assert [round(n.start, 3) for n in score.notes] == [0.0, 0.5, 1.0, 1.5]


def test_collapse_keeps_longest_and_loudest_of_one_stack():
    notes = [
        Note(pitch=60, start=0.0, duration=0.10, velocity=40),
        Note(pitch=60, start=0.001, duration=0.30, velocity=90),
        Note(pitch=60, start=0.002, duration=0.20, velocity=70),
        Note(pitch=60, start=0.500, duration=0.10, velocity=40),
    ]
    collapsed = midi_io._collapse_stacks(notes)
    assert len(collapsed) == 2
    first, second = sorted(collapsed, key=lambda n: n.start)
    assert (first.start, first.duration, first.velocity) == (0.0, 0.30, 90)
    assert (second.start, second.duration, second.velocity) == (0.500, 0.10, 40)


def test_collapse_leaves_clean_scores_untouched():
    notes = [Note(pitch=p, start=p * 0.1, duration=0.2, velocity=100) for p in (60, 62, 64)]
    assert midi_io._collapse_stacks(notes) is notes


def test_stack_collapse_never_loses_a_pitch():
    """A big stacked arrangement keeps every distinct pitch and onset group."""
    notes: list[Note] = []
    for step in range(120):
        for pitch in (48, 55, 60, 64, 67, 72):
            for copy in range(32):
                notes.append(Note(pitch=pitch, start=step * 0.05 + copy * 0.00005,
                                  duration=0.4 + copy * 0.01, velocity=60 + copy))
    collapsed = midi_io._collapse_stacks(notes)
    assert len(collapsed) == 120 * 6
    assert {(round(n.start, 2), n.pitch) for n in collapsed} == \
           {(round(step * 0.05, 2), pitch) for step in range(120)
            for pitch in (48, 55, 60, 64, 67, 72)}
    # every kept note is the loudest copy of its stack
    velocity = {(round(n.start, 2), n.pitch): n.velocity for n in collapsed}
    assert set(velocity.values()) == {60 + 31}
