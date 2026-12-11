"""Tests for the upgraded audio-to-piano arrangement algorithm.

Covers the properties that make a transcription play cleanly in Roblox:

* same-pitch re-strikes get a real release gap,
* the polyphony cap always protects the melody and bass voices,
* harmonic partials of a loud (ringing) fundamental are suppressed,
* key transposition is scored on range/voices, not just white-key ratio.
"""

import pytest

from pianoforge.core import analysis, audio_io, piano_map, simplify
from pianoforge.core.models import Note


def _n(pitch, start, duration=0.4, velocity=90, confidence=0.9):
    return Note(
        pitch=pitch, start=start, duration=duration,
        velocity=velocity, confidence=confidence, source="audio",
    )


# --------------------------------------------------------------------------
# Same-pitch re-strike gate (Roblox samples the keyboard per frame)
# --------------------------------------------------------------------------
def test_restrike_gap_shortens_the_earlier_note():
    notes = [_n(60, 0.0, 0.50), _n(60, 0.30, 0.20)]

    out = simplify.enforce_restrike_gap(notes, gap=0.03)

    first, second = out
    assert first.end == pytest.approx(0.27)   # ends 30 ms before the re-strike
    assert second.start == pytest.approx(0.30)  # the attack itself is untouched


def test_restrike_gap_is_already_satisfied():
    notes = [_n(60, 0.0, 0.10), _n(60, 0.30, 0.10)]

    out = simplify.enforce_restrike_gap(notes, gap=0.03)

    assert [n.duration for n in out] == [0.10, 0.10]  # nothing lengthened


def test_restrike_gap_leaves_different_pitches_alone():
    notes = [_n(60, 0.0, 0.50), _n(62, 0.10, 0.20)]

    out = simplify.enforce_restrike_gap(notes, gap=0.03)

    assert out[0].duration == pytest.approx(0.50)


def test_restrike_gap_never_shortens_below_min_hold():
    # 40 ms apart: making a 30 ms gap would leave a 10 ms note, below min_hold.
    notes = [_n(60, 0.0, 0.10), _n(60, 0.04, 0.10)]

    out = simplify.enforce_restrike_gap(notes, gap=0.03, min_hold=0.02)

    assert out[0].duration == pytest.approx(0.10)


def test_simplify_notes_applies_the_restrike_gap():
    notes = [_n(60, 0.0, 0.50), _n(60, 0.25, 0.20)]

    out = simplify.simplify_notes(notes, restrike_gap=0.03)

    assert out[1].start - out[0].end >= 0.03 - 1e-9


# --------------------------------------------------------------------------
# Voice-aware polyphony
# --------------------------------------------------------------------------
def test_voice_cap_always_keeps_the_melody_and_bass():
    notes = [
        _n(48, 0.0, 0.5, velocity=127),  # bass
        _n(55, 0.0, 0.5, velocity=120),
        _n(60, 0.0, 0.5, velocity=110),
        _n(64, 0.0, 0.5, velocity=100),
        _n(67, 0.0, 0.5, velocity=90),
        _n(72, 0.0, 0.5, velocity=20),   # very quiet melody
    ]

    out = simplify.simplify_notes(notes, max_polyphony=2)

    assert {n.pitch for n in out} == {48, 72}


def test_voice_cap_fills_extra_slots_with_prominence():
    notes = [
        _n(48, 0.0, 0.5, velocity=120),  # bass
        _n(55, 0.0, 0.5, velocity=40),
        _n(60, 0.0, 0.5, velocity=110),  # strongest inner voice
        _n(64, 0.0, 0.5, velocity=30),
        _n(72, 0.0, 0.5, velocity=100),  # melody
    ]

    out = simplify.simplify_notes(notes, max_polyphony=3)

    assert {n.pitch for n in out} == {48, 60, 72}


def test_voice_cap_with_limit_one_falls_back_to_prominence():
    notes = [_n(72, 0.0, 0.5, velocity=10), _n(48, 0.0, 0.5, velocity=127)]

    out = simplify.simplify_notes(notes, max_polyphony=1)

    assert [n.pitch for n in out] == [48]


# --------------------------------------------------------------------------
# Harmonic / overtone suppression
# --------------------------------------------------------------------------
def test_overlapping_octave_harmonic_of_a_ringing_bass_is_removed():
    # The octave partial starts 100 ms after the bass fundamental, so it is a
    # separate onset cluster - the old chord-attack pass would miss it.
    notes = [
        _n(36, 0.0, 1.0, velocity=110),   # sustained low C
        _n(48, 0.10, 0.05, velocity=30),  # very quiet/ultra-short octave partial
    ]

    out = simplify.remove_ghosts(notes)

    assert [n.pitch for n in out] == [36]


def test_overlapping_octave_partial_at_reasonable_volume_is_kept():
    # Relaxed Balanced defaults: 0.4x a 110-velocity fundamental (44) is above
    # the 0.35x harmonic cut, so it is treated as a real second voice.
    notes = [
        _n(36, 0.0, 1.0, velocity=110),
        _n(48, 0.10, 0.05, velocity=44),
    ]

    out = simplify.remove_ghosts(notes)

    assert {n.pitch for n in out} == {36, 48}


def test_a_short_partial_that_rings_past_the_harmonic_window_is_kept():
    # Duration is above the 90 ms harmonic window, so it is not a blip even if
    # it is very quiet.
    notes = [
        _n(36, 0.0, 1.0, velocity=110),
        _n(48, 0.10, 0.15, velocity=30),
    ]

    out = simplify.remove_ghosts(notes)

    assert {n.pitch for n in out} == {36, 48}


def test_overlapping_twelfth_and_fifteenth_harmonics_are_removed():
    notes = [
        _n(36, 0.0, 1.0, velocity=110),    # fundamental
        _n(55, 0.08, 0.04, velocity=35),   # 12th (19 semitones)
        _n(60, 0.12, 0.04, velocity=30),   # 15th (two octaves)
    ]

    out = simplify.remove_ghosts(notes)

    assert [n.pitch for n in out] == [36]


def test_a_real_sustained_octave_melody_is_kept():
    notes = [
        _n(36, 0.0, 1.0, velocity=110),
        _n(48, 0.10, 0.50, velocity=95),  # long and loud: a real second voice
    ]

    out = simplify.remove_ghosts(notes)

    assert {n.pitch for n in out} == {36, 48}


def test_harmonic_suppression_can_be_switched_off():
    notes = [
        _n(36, 0.0, 1.0, velocity=110),
        _n(48, 0.10, 0.05, velocity=40),
    ]

    out = simplify.remove_ghosts(notes, suppress_harmonics=False)

    assert {n.pitch for n in out} == {36, 48}


# --------------------------------------------------------------------------
# Smarter transposition scoring (-6..+6)
# --------------------------------------------------------------------------
def test_white_key_transposition_avoids_octave_folds():
    # G#1 and G#6 are both black. +4 semitones lands them on C2/C7 (white and in
    # range); -3 would also be white but pushes G#1 below C2 and forces a fold.
    notes = [_n(32, 0.0, 1.0), _n(92, 0.5, 0.5)]

    shift = analysis.suggest_white_key_transposition(notes)

    assert shift == 4
    assert all(36 <= n.pitch + shift <= 96 for n in notes)


def test_white_key_transposition_is_limited_to_a_tritone():
    notes = [_n(61 + 12 * i, i * 0.1, 0.1) for i in range(3)]

    assert analysis.suggest_white_key_transposition(notes, max_shift=0) == 0


def test_octave_split_metric_detects_broken_intervals():
    # C7 -> C#7: folding C#7 down an octave turns +1 into -11.
    out, splits = analysis._line_fold_metrics([96, 97], 0, piano_map.ADVANCED)
    assert out == 1 and splits == 1

    # An ordinary in-range phrase has no out-of-range notes and no splits.
    out, splits = analysis._line_fold_metrics([60, 62, 64], 0, piano_map.ADVANCED)
    assert out == 0 and splits == 0


def test_voice_lines_extract_top_and_bottom_of_each_onset():
    notes = [
        _n(48, 0.0, 0.5),
        _n(60, 0.0, 0.5),
        _n(72, 0.0, 0.5),
        _n(64, 0.5, 0.5),
        _n(55, 0.5, 0.5),
    ]

    melody, bass = analysis._onset_voice_lines(notes)

    assert melody == [72, 64]
    assert bass == [48, 55]


# --------------------------------------------------------------------------
# Configurable defaults
# --------------------------------------------------------------------------
def test_transcribe_settings_expose_harmonic_controls():
    settings = audio_io.TranscribeSettings()

    assert settings.suppress_harmonics is True
    # Relaxed Balanced defaults: only < 0.35x and < 90 ms partials are removed.
    assert settings.harmonic_ratio == pytest.approx(0.35)
    assert settings.harmonic_max_duration == pytest.approx(0.09)
    assert settings.ghost_velocity_ratio == pytest.approx(0.35)
    assert settings.ghost_max_duration > 0


def test_default_detector_thresholds_are_slightly_permissive():
    settings = audio_io.TranscribeSettings()

    # Basic-pitch ships 0.5 / 0.3; lowering them a little keeps softer
    # expressive notes without opening the door to a lot of noise.
    assert settings.onset_threshold < 0.5
    assert settings.frame_threshold < 0.3
    assert settings.onset_threshold >= 0.4
    assert settings.frame_threshold >= 0.2
