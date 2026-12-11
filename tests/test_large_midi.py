"""Large MIDI arrangements must stay interactive: refit and repaint are fast."""

import time

import pytest

from pianoforge.core import conflicts, midi_io, range_fit
from pianoforge.core.models import Note, Score


def _black_midi_notes(count: int = 30_000, *, stacks: int = 1) -> list[Note]:
    """A dense piano arrangement: almost every 16th-note slot filled."""
    notes: list[Note] = []
    pitches = (36, 43, 48, 55, 60, 64, 67, 72, 76, 79, 84)  # 11 per slot
    for i in range(count // (len(pitches) * stacks)):
        start = i * 0.02
        for pitch in pitches:
            for copy in range(stacks):
                notes.append(Note(pitch=pitch, start=start + copy * 0.0001,
                                  duration=0.15, velocity=90))
    return notes


@pytest.fixture(scope="module")
def heavy_score():
    return Score(notes=_black_midi_notes())


@pytest.mark.parametrize("count,budget", [(10_000, 2.0), (30_000, 4.0)])
def test_fit_to_profile_is_fast(count, budget):
    notes = _black_midi_notes(count)
    assert len(notes) >= count * 0.9
    started = time.perf_counter()
    result = range_fit.fit_to_profile(Score(notes=notes))
    elapsed = time.perf_counter() - started
    assert len(result.score.notes) == len(notes)
    assert elapsed < budget, f"fit_to_profile took {elapsed * 1000:.0f} ms"


@pytest.mark.parametrize("count,budget", [(10_000, 1.0), (30_000, 2.5)])
def test_conflict_detection_is_fast(count, budget):
    notes = _black_midi_notes(count)
    started = time.perf_counter()
    found = conflicts.detect_conflicts(Score(notes=notes))
    elapsed = time.perf_counter() - started
    assert isinstance(found, list)
    assert elapsed < budget, f"detect_conflicts took {elapsed * 1000:.0f} ms"


def test_heavy_score_refit_finishes_quickly(heavy_score):
    started = time.perf_counter()
    result = range_fit.fit_to_profile(heavy_score)
    elapsed = time.perf_counter() - started
    assert len(result.score.notes) == len(heavy_score.notes)
    assert elapsed < 4.0, f"30k-note refit took {elapsed:.1f} s"


def test_stacked_onsets_do_not_explode():
    """Ten identical attacks per instant must not multiply the work."""
    stacked = Score(notes=_black_midi_notes(30_000, stacks=10))
    # The per-instant stacks collapse first (that is the MIDI import fix).
    collapsed = Score(notes=midi_io._collapse_stacks(list(stacked.notes)))
    assert len(collapsed.notes) == len(stacked.notes) / 10
    started = time.perf_counter()
    result = range_fit.fit_to_profile(collapsed)
    elapsed = time.perf_counter() - started
    assert elapsed < 4.0, f"stacked refit took {elapsed:.1f} s"
    assert len(result.score.notes) == len(collapsed.notes)
    # A stack that reaches the fitter uncollapsed is still handled in one
    # pass: the fit itself keeps every note, it only re-voices around the
    # scores own spectrum.
    started = time.perf_counter()
    noisy = range_fit.fit_to_profile(stacked, dedupe=False)
    elapsed = time.perf_counter() - started
    assert elapsed < 4.0, f"uncollapsed 30k refit took {elapsed:.1f} s"
    assert len(noisy.score.notes) == len(stacked.notes)
