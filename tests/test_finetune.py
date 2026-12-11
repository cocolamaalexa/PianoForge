"""The side-panel Fine-Tune controls: live, debounced, and style-synced."""

import pytest
from PySide6.QtTest import QTest

from pianoforge.app.analysis_panel import AnalysisPanel
from pianoforge.app.settings import AppSettings
from pianoforge.app.state import AppState
from pianoforge.core import library
from pianoforge.core.models import Note, Score


def _note(pitch, start=0.0, duration=0.3, velocity=100, confidence=0.9):
    return Note(
        pitch=pitch, start=start, duration=duration,
        velocity=velocity, confidence=confidence, source="audio",
    )


def _score(notes=None, title="Fine-Tune"):
    return Score(
        title=title,
        notes=notes if notes is not None else [
            _note(48), _note(55), _note(60), _note(67), _note(72),
        ],
        source_kind="audio",
    )


def _panel(score=None, settings=None):
    state = AppState(settings or AppSettings())
    if score is not None:
        state.load_score(score, persist=False)
    return state, AnalysisPanel(state)


# --------------------------------------------------------------------------
# Placement, ranges and defaults
# --------------------------------------------------------------------------
def test_finetune_sits_under_song_style_and_starts_collapsed(qapp):
    _state, panel = _panel()

    assert panel.layout().itemAt(0).widget().title() == "Song Style"
    assert panel.layout().itemAt(1).widget() is panel.finetune_section
    assert panel.finetune_section.is_expanded() is False


def test_sliders_cover_the_plain_english_ranges(qapp):
    _state, panel = _panel()

    assert (panel.density_slider.minimum(), panel.density_slider.maximum()) == (2, 20)
    assert (panel.cleanup_slider.minimum(), panel.cleanup_slider.maximum()) == (0, 80)
    assert (panel.repeat_slider.minimum(), panel.repeat_slider.maximum()) == (10, 60)
    assert panel.drums_check.text() == "Remove Drums (HPSS)"


def test_sliders_start_from_the_saved_settings(qapp):
    settings = AppSettings()
    settings.max_polyphony = 7
    settings.restrike_gap_ms = 26.0
    settings.transcription.ghost_velocity_ratio = 0.55

    _state, panel = _panel(settings=settings)

    assert panel.density_slider.value() == 7
    assert panel.cleanup_slider.value() == 55
    assert panel.repeat_slider.value() == 26
    assert panel.density_value.text() == "7 notes"
    assert panel.cleanup_value.text() == "55%"
    assert panel.repeat_value.text() == "26 ms"


# --------------------------------------------------------------------------
# Live, debounced refits
# --------------------------------------------------------------------------
def test_density_slider_refits_live_after_the_debounce(qapp):
    notes = [_note(p) for p in (48, 52, 55, 59, 62, 65, 69, 72)]
    state, panel = _panel(_score(notes))
    assert len(state.score.notes) == 8

    panel.density_slider.setValue(3)
    # Nothing happens synchronously: the 120 ms debounce batches the drag.
    assert state.settings.max_polyphony != 3

    QTest.qWait(250)

    assert state.settings.max_polyphony == 3
    assert len(state.score.notes) == 3
    pitches = {n.pitch for n in state.score.notes}
    assert 48 in pitches and 72 in pitches  # bass + melody protected


def test_cleanup_slider_removes_and_restores_a_quiet_blip(qapp):
    settings = AppSettings()
    settings.remove_ghosts = False
    settings.transcription.suppress_harmonics = False
    settings.transcription.ghost_velocity_ratio = 0.0
    # A loud chord plus one very quiet, very short blip at the same instant.
    notes = [_note(60, velocity=110, duration=0.4),
             _note(78, velocity=20, duration=0.05)]

    state, panel = _panel(_score(notes), settings)
    assert {n.pitch for n in state.score.notes} == {60, 78}

    panel.cleanup_slider.setValue(60)
    panel._apply_finetune()
    assert state.settings.transcription.ghost_velocity_ratio == pytest.approx(0.6)
    assert state.settings.transcription.harmonic_ratio == pytest.approx(0.6)
    assert 78 not in {n.pitch for n in state.score.notes}

    panel.cleanup_slider.setValue(0)
    panel._apply_finetune()
    assert state.settings.remove_ghosts is False
    assert 78 in {n.pitch for n in state.score.notes}


def test_repeat_slider_shortens_a_repeated_note_live(qapp):
    notes = [_note(60, start=0.0, duration=0.30),
             _note(60, start=0.32, duration=0.20)]
    state, panel = _panel(_score(notes))

    panel.repeat_slider.setValue(50)
    panel._apply_finetune()

    assert state.settings.restrike_gap_ms == pytest.approx(50.0)
    first, second = sorted(state.score.notes, key=lambda n: n.start)
    assert first.end <= second.start - 0.049


def test_finetune_changes_announce_themselves_for_persistence(qapp):
    _state, panel = _panel()
    seen = []
    panel.fineTuneChanged.connect(lambda: seen.append(1))

    panel.density_slider.setValue(4)
    panel._apply_finetune()

    assert seen == [1]


# --------------------------------------------------------------------------
# Song Style sync
# --------------------------------------------------------------------------
def test_presets_update_the_sliders(qapp):
    state, panel = _panel(_score())

    state.set_song_style("fast")
    assert panel.density_slider.value() == 6
    assert panel.cleanup_slider.value() == 35
    assert panel.repeat_slider.value() == 22
    assert panel.drums_check.isChecked() is False

    state.set_song_style("full_song")
    assert panel.density_slider.value() == 6
    assert panel.cleanup_slider.value() == 45
    assert panel.drums_check.isChecked() is True

    state.set_song_style("rich")
    assert panel.density_slider.value() == 20
    assert panel.cleanup_slider.value() == 0  # cleanup fully off
    assert panel.repeat_slider.value() == 30


def test_a_pending_drag_does_not_overwrite_a_style_change(qapp):
    state, panel = _panel(_score())

    panel.density_slider.setValue(3)  # arms the 120 ms debounce
    state.set_song_style("fast")      # clears it and writes 6
    QTest.qWait(250)

    assert state.settings.max_polyphony == 6
    assert panel.density_slider.value() == 6


# --------------------------------------------------------------------------
# Drum removal is the only control that needs new audio
# --------------------------------------------------------------------------
def test_drums_switch_reanalyzes_when_saved_audio_exists(qapp, tmp_path):
    state = AppState(AppSettings())
    state.library_root = tmp_path
    state.load_score(_score(), raw_bytes=b"RIFFfake", raw_name="clip.wav",
                     persist=True)
    panel = AnalysisPanel(state)
    asked = []
    panel.reanalyzeRequested.connect(lambda: asked.append(1))

    panel.drums_check.setChecked(True)

    assert state.settings.transcription.suppress_percussion is True
    assert asked == [1]
    assert library.load_song_style(state.source_folder) == "piano_cover"


def test_drums_switch_without_audio_just_sets_the_preference(qapp):
    state, panel = _panel(_score())
    asked = []
    panel.reanalyzeRequested.connect(lambda: asked.append(1))

    panel.drums_check.setChecked(True)

    assert state.settings.transcription.suppress_percussion is True
    assert asked == []


def test_the_old_density_combo_is_gone(qapp):
    _state, panel = _panel()

    assert not hasattr(panel, "density")
    assert not hasattr(panel, "densityPresetChanged")
