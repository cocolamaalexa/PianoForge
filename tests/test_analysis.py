import pytest

from pianoforge.core import analysis
from pianoforge.core.models import Note, Score


def _scale(tonic, mode="major"):
    major_steps = [0, 2, 4, 5, 7, 9, 11]
    minor_steps = [0, 2, 3, 5, 7, 8, 10]
    steps = major_steps if mode == "major" else minor_steps
    return [Note(pitch=60 + tonic + s, start=i * 0.5, duration=0.5) for i, s in enumerate(steps)]


def test_detect_c_major():
    est = analysis.detect_key(_scale(0, "major"))
    assert est.tonic == 0
    assert est.mode == "major"


def test_detect_a_minor():
    # A harmonic-minor figure (with the leading tone G#) is unambiguous.
    notes = [
        Note(pitch=69, start=0.0, duration=3.0),  # A (tonic)
        Note(pitch=72, start=0.0, duration=1.0),  # C (minor third)
        Note(pitch=76, start=0.0, duration=1.0),  # E (fifth)
        Note(pitch=68, start=1.0, duration=1.0),  # G# (leading tone)
        Note(pitch=69, start=4.0, duration=3.0),  # A (tonic)
    ]
    est = analysis.detect_key(notes)
    assert est.mode == "minor"
    assert est.tonic == 9  # A


def test_range_report():
    score = Score(notes=[
        Note(pitch=30, start=0, duration=1),   # below C2
        Note(pitch=60, start=0, duration=1),   # white
        Note(pitch=61, start=0, duration=1),   # black
        Note(pitch=100, start=0, duration=1),  # above C7
    ])
    report = analysis.range_report(score)
    assert report.low == 30 and report.high == 100
    assert report.below == 1 and report.above == 1
    assert report.out_of_range == 2
    assert report.white == 2 and report.black == 2
    assert report.fits is False


def test_suggest_transposition_pulls_into_range():
    # Everything sits an octave too high (61..95+) -> suggest a shift down.
    notes = [Note(pitch=100 + i, start=i * 0.1, duration=0.1) for i in range(0, 4)]
    score = Score(notes=notes)
    suggestion = analysis.suggest_transposition(score)
    assert suggestion.out_of_range_after < suggestion.out_of_range_before
    shifted = [n.pitch + suggestion.semitones for n in notes]
    assert all(36 <= p <= 96 for p in shifted)


def test_transposition_prefers_a_centred_register_over_the_smallest_shift():
    # Every note is already in range, so fixing out-of-range notes does not
    # decide the shift. A top-of-keyboard melody should come down an octave
    # rather than stay pinned at C7 just because 0 is the smallest move.
    notes = [Note(pitch=84 + i, start=i * 0.1, duration=0.2) for i in range(12)]
    suggestion = analysis.suggest_transposition(Score(notes=notes))
    assert suggestion.semitones == -12
    shifted = [n.pitch + suggestion.semitones for n in notes]
    assert min(shifted) >= 60 and max(shifted) <= 84


def test_register_centre_uses_duration_not_min_and_max():
    # One very long low note defines where the music lives; a brief high note
    # must not drag the centre upward.
    notes = [
        Note(pitch=48, start=0.0, duration=8.0),
        Note(pitch=96, start=9.0, duration=0.1),
    ]
    assert analysis._register_centre(notes) == 48.0


def test_white_key_transposition_lifts_flat_key():
    # An Ab-major scale is mostly black keys; shifting it up a major third lands
    # it on C major (all white) without changing any interval.
    notes = _scale(8, "major")
    shift = analysis.suggest_white_key_transposition(notes)
    assert shift == 4
    pitches = [n.pitch for n in notes]
    assert analysis._black_fraction(pitches, shift) == 0
    assert analysis._black_fraction(pitches, 0) > 0.5


def test_white_key_transposition_noop_on_white_key():
    # C major is already on white keys; nothing worthwhile to do.
    assert analysis.suggest_white_key_transposition(_scale(0, "major")) == 0


def test_white_key_transposition_empty():
    assert analysis.suggest_white_key_transposition([]) == 0
