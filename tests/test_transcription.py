"""Tests for the improved note-making algorithm.

The transcription pipeline is judged here by the properties that matter on
screen: real notes must survive, junk must not, and a transcribed piece must
not play flat.
"""

import pytest

from pianoforge.core import audio_io, simplify
from pianoforge.core.models import Note


def _note(pitch, start, duration=0.4, velocity=90, confidence=1.0):
    return Note(pitch=pitch, start=start, duration=duration,
                velocity=velocity, confidence=confidence, source="audio")


# --------------------------------------------------------------------------
# Adaptive confidence cut
# --------------------------------------------------------------------------
def test_confidence_cut_keeps_real_notes_on_a_clean_transcription():
    """A clean transcription must not lose its quiet-but-real notes.

    The old behaviour dropped a fixed 10% of the lowest confidences, which
    on a clean transcription removes real notes - the quietest real note is
    not the noisiest note.
    """
    # 20 real notes with a spread of confidences, and 2 junk notes.
    notes = [_note(60 + i % 12, i * 0.5, confidence=0.55 + (i % 7) * 0.05)
             for i in range(20)]
    notes += [_note(72, 20.0, confidence=0.02),
              _note(74, 20.5, confidence=0.03)]

    kept = audio_io._apply_confidence_floor(notes, 0.5)

    assert len(kept) == 20
    assert {n.confidence for n in kept} >= {0.55}


def test_confidence_cut_removes_the_junk_tail():
    """On a noisy transcription the junk must still go."""
    notes = [_note(60 + i % 12, i * 0.5, confidence=0.80 + (i % 5) * 0.03)
             for i in range(12)]
    notes += [_note(70 + i, 20.0 + i, confidence=0.05 + i * 0.01) for i in range(6)]

    kept = audio_io._apply_confidence_floor(notes, 0.5)

    assert len(kept) == 12
    assert all(n.confidence > 0.5 for n in kept)


def test_confidence_cut_respects_the_budget():
    """The cut may never remove more than the budget allows."""
    notes = [_note(60 + i % 12, i * 0.5, confidence=0.5 + (i % 4) * 0.01)
             for i in range(40)]
    notes += [_note(70 + i, 30.0 + i, confidence=0.01 + i * 0.001)
             for i in range(30)]

    kept = audio_io._apply_confidence_floor(notes, 0.2)

    assert len(kept) >= 40  # at most 20% of 70 removed


def test_confidence_cut_falls_back_to_the_percentile_without_a_knee():
    """A smooth distribution has no knee, so the old behaviour is used."""
    notes = [_note(60 + i % 12, i * 0.5, confidence=i / 40.0) for i in range(40)]

    kept = audio_io._apply_confidence_floor(notes, 0.25)

    # A linear ramp has no gap, so the percentile cut applies.
    assert len(kept) == 30


def test_confidence_cut_can_be_switched_off():
    notes = [_note(60, 0.0, confidence=0.9), _note(62, 0.5, confidence=0.1)]
    kept = audio_io._apply_confidence_floor(notes, 0.5, adaptive=False)
    assert len(kept) == 1  # the plain percentile cut


def test_confidence_cut_keeps_everything_when_disabled():
    notes = [_note(60, 0.0, confidence=0.9), _note(62, 0.5, confidence=0.1)]
    assert audio_io._apply_confidence_floor(notes, 0.0) == notes


# --------------------------------------------------------------------------
# Velocity normalisation
# --------------------------------------------------------------------------
def test_velocity_is_stretched_onto_a_musical_range():
    """A transcription's raw amplitudes cluster; the piece must not play flat."""
    notes = [_note(60 + i, i * 0.5, velocity=40 + (i % 5)) for i in range(20)]

    out = audio_io._normalise_velocities(notes)

    velocities = [n.velocity for n in out]
    assert max(velocities) == 127
    assert min(velocities) >= 45
    # The mapping is monotonic: a louder note never comes out quieter.
    pairs = sorted(zip((n.velocity for n in notes), velocities))
    assert [v for _, v in pairs] == sorted(v for _, v in pairs)


def test_velocity_normalisation_preserves_ordering():
    notes = [
        _note(60, 0.0, velocity=10),
        _note(62, 0.5, velocity=50),
        _note(64, 1.0, velocity=100),
    ]
    out = audio_io._normalise_velocities(notes)
    assert out[0].velocity < out[1].velocity < out[2].velocity


def test_velocity_normalisation_leaves_a_flat_score_alone():
    notes = [_note(60 + i, i * 0.5, velocity=90) for i in range(10)]
    out = audio_io._normalise_velocities(notes)
    assert [n.velocity for n in out] == [90] * 10


def test_velocity_normalisation_needs_enough_notes():
    notes = [_note(60, 0.0, velocity=10), _note(62, 0.5, velocity=90)]
    out = audio_io._normalise_velocities(notes)
    assert [n.velocity for n in out] == [10, 90]


# --------------------------------------------------------------------------
# Ghost notes
# --------------------------------------------------------------------------
def test_ghost_notes_are_removed():
    """A quiet, short blip next to loud notes is detector noise."""
    notes = [
        _note(60, 0.0, duration=0.4, velocity=100),
        _note(64, 0.0, duration=0.4, velocity=95),
        _note(67, 0.0, duration=0.04, velocity=12),   # the ghost
    ]
    out = simplify.remove_ghosts(notes)
    assert len(out) == 2
    assert all(n.pitch != 67 for n in out)


def test_a_soft_but_sustained_note_survives():
    """Quiet is not enough - a note that rings on is real music."""
    notes = [
        _note(60, 0.0, duration=0.4, velocity=100),
        _note(64, 0.0, duration=0.9, velocity=12),
    ]
    out = simplify.remove_ghosts(notes)
    assert len(out) == 2


def test_a_loud_short_note_survives():
    """Short is not enough - a loud staccato note is real music."""
    notes = [
        _note(60, 0.0, duration=0.4, velocity=100),
        _note(64, 0.0, duration=0.04, velocity=90),
    ]
    out = simplify.remove_ghosts(notes)
    assert len(out) == 2


def test_a_lone_note_is_never_removed():
    notes = [_note(60, 0.0, duration=0.01, velocity=5)]
    assert len(simplify.remove_ghosts(notes)) == 1


def test_ghost_removal_never_empties_a_cluster():
    """If every note in a cluster looks like a ghost, one must survive."""
    notes = [
        _note(60, 0.0, duration=0.02, velocity=100),
        _note(62, 0.01, duration=0.02, velocity=10),
    ]
    out = simplify.remove_ghosts(notes)
    # The ghost goes, the loud one stays.
    assert len(out) == 1
    assert out[0].velocity == 100


def test_ghost_removal_leaves_separated_onsets_alone():
    """Two quiet notes far apart are not a cluster."""
    notes = [
        _note(60, 0.0, duration=0.02, velocity=10),
        _note(64, 3.0, duration=0.02, velocity=10),
    ]
    assert len(simplify.remove_ghosts(notes)) == 2


def test_ghost_removal_preserves_order():
    notes = [
        _note(60, 0.0, duration=0.4, velocity=100),
        _note(62, 0.0, duration=0.03, velocity=10),
        _note(64, 1.0, duration=0.4, velocity=100),
    ]
    out = simplify.remove_ghosts(notes)
    assert [n.start for n in out] == sorted(n.start for n in out)


def test_ghost_removal_handles_an_empty_list():
    assert simplify.remove_ghosts([]) == []


def test_quiet_octave_harmonic_is_removed_from_a_chord_attack():
    """A very quiet, ultra-short octave partial is still a detector harmonic.

    Basic Pitch reports the octave above a strong note as its own quiet, short
    event. In Balanced mode the harmonic pass only removes a partial below 0.35x
    the fundamental's velocity and shorter than 90 ms, so this 0.3x / 50 ms blip
    is still removed.
    """
    notes = [
        _note(48, 0.0, duration=0.5, velocity=100),
        _note(60, 0.0, duration=0.05, velocity=30),
    ]

    out = simplify.remove_ghosts(notes)

    assert [n.pitch for n in out] == [48]


def test_a_comparably_loud_octave_partial_is_kept():
    """The relaxed default must not strip an audible octave doubling.

    0.4x the fundamental is above the 0.35x harmonic cut, so it survives even
    though it is short. This is what stops fuller arrangements sounding thin.
    """
    notes = [
        _note(48, 0.0, duration=0.5, velocity=100),
        _note(60, 0.0, duration=0.05, velocity=40),
    ]

    out = simplify.remove_ghosts(notes)

    assert {n.pitch for n in out} == {48, 60}


def test_a_real_octave_doubling_is_kept():
    """A genuine octave voice is loud and/or sustained, not a harmonic blip."""
    notes = [
        _note(48, 0.0, duration=0.5, velocity=100),
        _note(60, 0.0, duration=0.5, velocity=90),
    ]

    out = simplify.remove_ghosts(notes)

    assert {n.pitch for n in out} == {48, 60}


# --------------------------------------------------------------------------
# Frame merging: sustains vs. fast repeats
# --------------------------------------------------------------------------
def test_merge_joins_fragments_of_one_sustained_note():
    notes = [_note(60, 0.0, 0.10), _note(60, 0.13, 0.10)]

    out = audio_io._merge_frames(notes, gap=0.06, min_duration=0.04)

    assert len(out) == 1
    assert out[0].start == pytest.approx(0.0)
    assert out[0].duration == pytest.approx(0.23)


def test_merge_keeps_a_real_restrike():
    notes = [_note(60, 0.0, 0.10), _note(60, 0.20, 0.10)]

    out = audio_io._merge_frames(notes, gap=0.06, min_duration=0.04)

    assert [n.start for n in out] == [0.0, 0.20]


def test_merge_keeps_a_fast_repeat_even_when_the_first_note_overlaps():
    """Basic Pitch over-extends a note; that must not swallow the repeat."""
    notes = [_note(60, 0.0, 0.50), _note(60, 0.20, 0.10)]

    out = audio_io._merge_frames(notes, gap=0.06, min_duration=0.04)

    assert [n.start for n in out] == [0.0, 0.20]


def test_merge_keeps_an_overextended_first_note_and_its_repeat():
    """An over-extended duration overlaps the repeat: both attacks are kept.

    ``_resolve_same_pitch`` then releases the earlier note - it is never
    bridged into one long note nor dropped.
    """
    notes = [_note(60, 0.0, 0.50), _note(60, 0.090, 0.10)]

    merged = audio_io._merge_frames(notes, gap=0.06, min_duration=0.04)
    out = audio_io._resolve_same_pitch(merged)

    assert [n.start for n in out] == [0.0, 0.090]
    assert out[0].end == pytest.approx(0.090 - audio_io.SAME_PITCH_GAP)


def test_merge_does_not_weld_a_restrike_inside_the_onset_smear():
    """A rapid re-strike must stay two events, not one over-extended note.

    Welding them leaves a single note that the arrangement stage then has to
    chop back, which is how a hold used to collapse into a ~50 ms blip.
    """
    notes = [_note(60, 0.0, 0.50), _note(60, 0.015, 0.10)]

    out = audio_io._merge_frames(notes, gap=0.06, min_duration=0.04)

    assert [n.start for n in out] == [0.0, 0.015]


def test_overlapping_same_pitch_events_keep_their_repeats():
    """Overlapping detector events of one pitch are released, not dropped."""
    notes = [
        _note(60, 0.0, 0.80),   # over-extended: runs past the next attack
        _note(60, 0.30, 0.20),
        _note(72, 0.05, 1.00),  # an unrelated long melody note
    ]

    out = audio_io._resolve_same_pitch(notes)

    repeated = sorted((n for n in out if n.pitch == 60), key=lambda n: n.start)
    assert [n.start for n in repeated] == [0.0, pytest.approx(0.30)]
    # The earlier note releases just before the re-strike - never a blip.
    assert repeated[0].end == pytest.approx(0.30 - audio_io.SAME_PITCH_GAP)
    assert repeated[0].duration >= audio_io.MIN_DETECTED_HOLD
    # Nothing else is touched.
    assert [n.duration for n in out if n.pitch == 72] == [pytest.approx(1.00)]


# --------------------------------------------------------------------------
# The settings that drive them
# --------------------------------------------------------------------------
def test_transcribe_settings_defaults_enable_the_new_behaviour():
    settings = audio_io.TranscribeSettings()
    assert settings.adaptive_confidence is True
    assert settings.normalise_velocity is True
    assert settings.confidence_floor == 0.5
    assert settings.merge_gap == pytest.approx(0.04)
    assert settings.min_duration == pytest.approx(0.04)
