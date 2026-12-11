"""Trim / crop: the core helpers and the library-backed state flow."""

import pytest

from pianoforge.app.state import AppState
from pianoforge.core import library, trim
from pianoforge.core.models import Note, Score


def _note(pitch=60, start=0.0, duration=1.0, **kwargs):
    return Note(pitch=pitch, start=start, duration=duration, **kwargs)


# --------------------------------------------------------------------------
# Core helpers
# --------------------------------------------------------------------------
def test_trim_notes_removes_outside_notes_and_shifts_the_head_to_zero():
    notes = [_note(60, 0.5, 0.5), _note(62, 2.0, 1.0), _note(64, 4.0, 0.5)]

    out = trim.trim_notes(notes, 1.0, 3.0)

    assert [n.pitch for n in out] == [62]
    assert out[0].start == pytest.approx(1.0)  # 2.0 - 1.0
    assert out[0].duration == pytest.approx(1.0)


def test_trim_notes_clips_notes_that_straddle_each_boundary():
    notes = [_note(60, 0.0, 2.0), _note(64, 2.5, 2.0)]

    out = trim.trim_notes(notes, 1.0, 3.5)

    by_pitch = {n.pitch: n for n in out}
    assert by_pitch[60].start == pytest.approx(0.0)
    assert by_pitch[60].duration == pytest.approx(1.0)
    assert by_pitch[64].start == pytest.approx(1.5)
    assert by_pitch[64].duration == pytest.approx(1.0)


def test_trim_notes_preserves_the_performance():
    note = Note(pitch=61, start=0.5, duration=1.0, velocity=77,
                confidence=0.4, hand=1, source="audio")

    out = trim.trim_notes([note], 0.0, 2.0)[0]

    assert (out.velocity, out.confidence, out.hand, out.source) == (
        77, 0.4, 1, "audio")


def test_trim_notes_drops_inaudible_slivers():
    notes = [_note(60, 0.0, 1.0)]
    assert trim.trim_notes(notes, 1.0 - 1e-9, 2.0) == []


def test_normalise_bounds_clamps_and_treats_zero_end_as_song_end():
    assert trim.normalise_bounds(1.0, 0.0, 5.0) == (1.0, 5.0)
    assert trim.normalise_bounds(-1.0, 9.0, 5.0) == (0.0, 5.0)
    assert trim.normalise_bounds(4.0, 2.0, 5.0) == (4.0, 5.0)


def test_trim_score_keeps_metadata_and_derives_the_new_duration():
    score = Score(title="Tune", composer="A", notes=[_note(60, 1.0, 1.0)])

    out = trim.trim_score(score, 0.5, 3.0)

    assert out.title == "Tune" and out.composer == "A"
    assert out.duration == pytest.approx(1.5)


def test_auto_trim_bounds_uses_the_first_onset_and_last_release():
    notes = [_note(60, 1.25, 0.5), _note(62, 3.0, 0.75)]

    assert trim.auto_trim_bounds(notes) == (1.25, 3.75)
    assert trim.auto_trim_bounds(
        notes, leading_padding=0.25, trailing_padding=0.25
    ) == (1.0, 4.0)
    assert trim.auto_trim_bounds([]) == (0.0, 0.0)


# --------------------------------------------------------------------------
# App state flow
# --------------------------------------------------------------------------
def test_state_trims_both_ends_and_can_undo(qapp):
    state = AppState()
    state.load_score(
        Score(notes=[_note(60, 1.0, 1.0), _note(62, 4.0, 1.0)]), persist=False
    )

    assert state.trim_song(0.5, 4.5, persist=False) is True

    assert state.score.duration == pytest.approx(4.0)
    assert [(n.pitch, round(n.start, 3)) for n in state.score.notes] == [
        (60, 0.5), (62, 3.5)
    ]
    assert state.can_undo_trim

    assert state.undo_trim(persist=False) is True
    assert state.score.duration == pytest.approx(5.0)
    assert state.score.notes[0].start == pytest.approx(1.0)
    assert not state.can_undo_trim


def test_state_trim_is_a_noop_for_the_whole_song(qapp):
    state = AppState()
    state.load_score(Score(notes=[_note(60, 1.0, 1.0)]), persist=False)

    assert state.trim_song(0.0, 0.0, persist=False) is False
    assert not state.can_undo_trim


def test_trim_is_persisted_to_the_library_and_undoed(qapp, tmp_path):
    state = AppState()
    state.library_root = tmp_path
    state.load_score(
        Score(title="Trimmed", notes=[_note(60, 1.0, 1.0), _note(62, 4.0, 1.0)])
    )
    folder = state.source_folder
    assert folder is not None

    assert state.trim_song(0.5, 4.5) is True

    saved = library.load_score(folder)
    assert saved.duration == pytest.approx(4.0)
    assert saved.notes[0].start == pytest.approx(0.5)

    assert state.undo_trim() is True
    restored = library.load_score(folder)
    assert restored.duration == pytest.approx(5.0)
    assert restored.notes[0].start == pytest.approx(1.0)


def test_trimming_the_original_survives_a_refit(qapp):
    state = AppState()
    state.load_score(
        Score(notes=[_note(60, 1.0, 1.0), _note(62, 4.0, 1.0)]), persist=False
    )

    state.trim_song(1.0, 4.5, persist=False)
    state.refit()

    # Re-fitting works from the trimmed original, so the removed lead-in never
    # comes back.
    assert state.score.notes[0].start == pytest.approx(0.0)
    assert state.score.duration == pytest.approx(3.5)
