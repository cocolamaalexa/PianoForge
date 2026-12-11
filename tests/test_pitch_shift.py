"""Pitch / Octave Shift: refit, per-song persistence and panel sync."""

import json

import pytest
from PySide6.QtTest import QTest

from pianoforge.app.analysis_panel import AnalysisPanel
from pianoforge.app.settings import AppSettings
from pianoforge.app.state import AppState
from pianoforge.core import library, range_fit
from pianoforge.core.models import Note, Score


def _score(pitches=(36, 43, 48), title="Shift"):
    notes = [
        Note(pitch=p, start=i * 0.5, duration=0.4, velocity=100, confidence=1.0,
             source="midi")
        for i, p in enumerate(pitches)
    ]
    return Score(title=title, notes=notes, source_kind="midi")


def _imported(tmp_path, score=None):
    score = score or _score()
    folder = library.create_import(
        tmp_path, score, raw_bytes=b"raw", raw_name="song.mid"
    )
    return folder, score


# ---------------------------------------------------------------- the shift
def test_shift_pitch_is_a_no_op_at_zero():
    score = _score()

    assert range_fit.shift_pitch(score, 0) is score


def test_shift_pitch_moves_every_note():
    shifted = range_fit.shift_pitch(_score(), 12)

    assert [n.pitch for n in shifted.notes] == [48, 55, 60]
    assert shifted is not _score


def test_shift_pitch_clamps_to_the_midi_range():
    shifted = range_fit.shift_pitch(_score(pitches=(120, 127)), 12)

    assert [n.pitch for n in shifted.notes] == [127, 127]


def test_shift_limit_is_one_octave():
    assert range_fit.PITCH_SHIFT_LIMIT == 12


# ------------------------------------------------------------- persistence
def test_pitch_shift_defaults_to_zero(tmp_path):
    folder, _score_ = _imported(tmp_path)

    assert library.load_pitch_shift(folder) == 0


def test_pitch_shift_round_trips(tmp_path):
    folder, _score_ = _imported(tmp_path)

    library.save_pitch_shift(folder, -7)

    assert library.load_pitch_shift(folder) == -7


def test_pitch_shift_is_clamped_and_tolerates_junk(tmp_path):
    folder, _score_ = _imported(tmp_path)
    library.save_pitch_shift(folder, 99)
    assert library.load_pitch_shift(folder) == 12

    meta = json.loads((folder / library.META_FILE).read_text())
    meta["pitch_shift"] = "loud"
    (folder / library.META_FILE).write_text(json.dumps(meta))
    assert library.load_pitch_shift(folder) == 0


def test_pitch_shift_does_not_clobber_the_song_style(tmp_path):
    folder, _score_ = _imported(tmp_path)
    library.save_song_style(folder, "piano_cover")

    library.save_pitch_shift(folder, 5)

    assert library.load_song_style(folder) == "piano_cover"
    assert library.load_pitch_shift(folder) == 5


# ------------------------------------------------------------ state + refit
def test_set_pitch_shift_transposes_the_working_score(tmp_path):
    state = AppState(AppSettings())
    state.source_folder = _imported(tmp_path)[0]
    state.load_score(_score(), persist=False)

    state.set_pitch_shift(12)

    assert state.pitch_shift == 12
    assert [n.pitch for n in state.score.notes] == [48, 55, 60]
    assert library.load_pitch_shift(state.source_folder) == 12


def test_pitch_shift_folds_back_into_the_player_range(tmp_path):
    state = AppState(AppSettings())
    state.source_folder = _imported(tmp_path)[0]
    state.load_score(_score(pitches=(84, 91, 96)), persist=False)

    state.set_pitch_shift(12)

    # Everything lands back inside the C2-C7 window the game can play.
    assert all(24 <= n.pitch <= 96 for n in state.score.notes)


def test_pitch_shift_is_applied_before_the_octave_fold(tmp_path):
    """+12 on a high song is folded back down, not left off the keyboard."""
    state = AppState(AppSettings())
    state.source_folder = _imported(tmp_path)[0]
    state.load_score(_score(pitches=(84, 90)), persist=False)

    state.set_pitch_shift(12)

    pitches = [n.pitch for n in state.score.notes]
    assert all(24 <= p <= 96 for p in pitches), pitches


def test_refit_receives_the_pitch_shifted_original(tmp_path, monkeypatch):
    """The shift must be baked in *before* range fitting, not after."""
    state = AppState(AppSettings())
    state.source_folder = _imported(tmp_path)[0]
    state.load_score(_score(pitches=(60, 67)), persist=False)
    seen = []
    real = range_fit.fit_to_profile

    def spy(score, *args, **kwargs):
        seen.append([n.pitch for n in score.notes])
        return real(score, *args, **kwargs)

    monkeypatch.setattr(range_fit, "fit_to_profile", spy)
    state.set_pitch_shift(12)

    assert seen == [[72, 79]]
    assert [n.pitch for n in state.score.notes] == [72, 79]


def test_pitch_shift_is_clamped_to_the_slider_range(tmp_path):
    state = AppState(AppSettings())
    state.source_folder = _imported(tmp_path)[0]
    state.load_score(_score(), persist=False)

    assert state.set_pitch_shift(40) == 12
    assert state.set_pitch_shift(-40) == -12


def test_reset_returns_to_the_original_pitch(tmp_path):
    state = AppState(AppSettings())
    state.source_folder = _imported(tmp_path)[0]
    state.load_score(_score(), persist=False)
    state.set_pitch_shift(7)

    state.set_pitch_shift(0)

    assert [n.pitch for n in state.score.notes] == [36, 43, 48]
    assert library.load_pitch_shift(state.source_folder) == 0


def test_new_import_forgets_the_previous_song_pitch(tmp_path):
    state = AppState(AppSettings())
    state.library_root = tmp_path / "lib"
    state.load_score(_score())
    state.set_pitch_shift(9)
    assert state.pitch_shift == 9

    state.load_score(_score(pitches=(60,)))

    assert state.pitch_shift == 0


def test_reopening_a_song_restores_its_pitch(tmp_path):
    folder, score = _imported(tmp_path)
    library.save_pitch_shift(folder, -5)

    state = AppState(AppSettings())
    state.load_from_library(folder)

    assert state.pitch_shift == -5
    assert state.score is not None


def test_pitch_change_signal_carries_the_new_value(tmp_path):
    state = AppState(AppSettings())
    state.source_folder = _imported(tmp_path)[0]
    state.load_score(_score(), persist=False)
    seen = []
    state.pitchShiftChanged.connect(seen.append)

    state.set_pitch_shift(3)

    assert seen == [3]


# -------------------------------------------------------------------- panel
def _panel(tmp_path, score=None):
    state = AppState(AppSettings())
    state.source_folder = _imported(tmp_path, score)[0]
    state.load_score(score or _score(), persist=False)
    return state, AnalysisPanel(state)


def test_panel_has_a_signed_slider_and_octave_buttons(qapp, tmp_path):
    _state, panel = _panel(tmp_path)

    assert (panel.pitch_slider.minimum(), panel.pitch_slider.maximum()) == (-12, 12)
    assert panel.pitch_slider.value() == 0
    assert panel.pitch_value.text() == "+0 st"


def test_panel_slider_debounces_into_the_state(qapp, tmp_path):
    state, panel = _panel(tmp_path)

    panel.pitch_slider.setValue(12)
    assert state.pitch_shift == 0  # still debouncing
    QTest.qWait(250)

    assert state.pitch_shift == 12
    assert [n.pitch for n in state.score.notes] == [48, 55, 60]
    assert panel.pitch_value.text() == "+12 st"


def test_octave_buttons_jump_a_full_octave_and_reset(qapp, tmp_path):
    state, panel = _panel(tmp_path)

    panel.oct_up_btn.click()
    QTest.qWait(250)
    assert state.pitch_shift == 12

    panel.oct_down_btn.click()
    QTest.qWait(250)
    assert state.pitch_shift == -12

    panel.oct_reset_btn.click()
    QTest.qWait(250)
    assert state.pitch_shift == 0


def test_panel_sync_shows_a_songs_saved_pitch_without_applying_it(qapp, tmp_path):
    state, panel = _panel(tmp_path)

    panel.sync_pitch_shift(-7)

    assert panel.pitch_slider.value() == -7
    assert panel.pitch_value.text() == "-7 st"
    assert state.pitch_shift == 0


def test_panel_sync_clamps_out_of_range_values(qapp, tmp_path):
    _state, panel = _panel(tmp_path)

    panel.sync_pitch_shift(99)

    assert panel.pitch_slider.value() == 12