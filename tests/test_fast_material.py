"""Fast material: machine-gun repeats, dense chords and the Roblox burst cap."""

import pytest

from pianoforge.app.settings import AppSettings
from pianoforge.app.state import AppState
from pianoforge.core import audio_io, choreography, simplify
from pianoforge.core.models import Note, Score


def _note(pitch, start=0.0, duration=0.2, velocity=100, confidence=0.9):
    return Note(
        pitch=pitch, start=start, duration=duration,
        velocity=velocity, confidence=confidence, source="audio",
    )


# --------------------------------------------------------------------------
# Repeats and merging
# --------------------------------------------------------------------------
def test_default_merge_gap_is_tight_enough_for_fast_repeats():
    settings = audio_io.TranscribeSettings()

    # 60 ms used to weld two deliberate strikes into one long note.
    assert settings.merge_gap == pytest.approx(0.04)


def test_two_strikes_45ms_apart_stay_two_notes():
    notes = [_note(60, start=0.0, duration=0.03),
             _note(60, start=0.045, duration=0.03)]

    out = audio_io._merge_frames(notes, gap=0.04, min_duration=0.03)

    assert len(out) == 2
    assert [n.start for n in out] == pytest.approx([0.0, 0.045])


def test_restrike_gap_keeps_both_attacks_while_releasing_the_key():
    notes = [_note(60, start=0.0, duration=0.03),
             _note(60, start=0.045, duration=0.03)]

    out = simplify.simplify_notes(notes, restrike_gap=0.022)

    assert len(out) == 2
    assert out[0].end <= out[1].start - 0.022 + 1e-6


# --------------------------------------------------------------------------
# Voice priority under a polyphony cap
# --------------------------------------------------------------------------
def test_cluster_cap_keeps_melody_and_bass_and_drops_the_muddy_middle():
    notes = [_note(p) for p in (40, 62, 64, 86, 88)]

    out = simplify.select_cluster(notes, 4)
    pitches = {n.pitch for n in out}

    assert len(out) == 4
    assert 40 in pitches            # bass anchor
    assert 88 in pitches            # melody
    # With equal prominence the note nearest an outer voice wins over the
    # middle-register clutter.
    assert 86 in pitches
    assert 64 not in pitches


def test_fast_style_tames_a_dense_chord_but_keeps_both_hands():
    notes = [_note(p, start=0.0) for p in (36, 40, 45, 50, 55, 60, 65, 70, 75, 80)]
    state = AppState(AppSettings())
    state.load_score(Score(title="Dense", notes=notes, source_kind="audio"),
                     persist=False)

    state.set_song_style("fast")

    pitches = {n.pitch for n in state.score.notes}
    assert len(state.score.notes) <= state.settings.max_polyphony
    assert min(n.pitch for n in notes) in pitches  # bass survives
    assert max(n.pitch for n in notes) in pitches  # melody survives


# --------------------------------------------------------------------------
# The Roblox simultaneous key-burst guard
# --------------------------------------------------------------------------
def test_a_chord_burst_is_capped_to_the_safe_key_count():
    pitches = [40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95]
    score = Score(title="Burst", notes=[_note(p, start=0.0) for p in pitches])

    events = choreography.build_events(score)
    downs = [e for e in events if e.action == "down"]

    assert choreography.MAX_SIMULTANEOUS_KEYS == 8
    assert len(downs) == 8
    played = {e.pitch for e in downs}
    assert 40 in played and 95 in played  # outer voices protected
    assert choreography.validate_macro(events) == []


def test_a_normal_chord_is_not_touched_by_the_burst_cap():
    pitches = [48, 52, 55, 59, 62, 67]
    score = Score(title="Chord", notes=[_note(p, start=0.0) for p in pitches])

    events = choreography.build_events(score)

    assert len([e for e in events if e.action == "down"]) == len(pitches)


def test_burst_cap_can_be_disabled_for_diagnostics():
    pitches = list(range(40, 100, 5))
    score = Score(title="Burst", notes=[_note(p, start=0.0) for p in pitches])

    events = choreography.build_events(score, max_chord=0)

    assert len([e for e in events if e.action == "down"]) == len(pitches)


def test_sequential_attacks_are_measured_separately():
    # Two 6-note chords 50 ms apart are two safe bursts, not one 12-key wall.
    notes = []
    for pitch in (40, 45, 50, 55, 60, 65):
        notes.append(_note(pitch, start=0.0))
    for pitch in (41, 46, 51, 56, 61, 66):
        notes.append(_note(pitch, start=0.05))
    score = Score(title="Two chords", notes=notes)

    events = choreography.build_events(score)

    assert len([e for e in events if e.action == "down"]) == len(notes)
