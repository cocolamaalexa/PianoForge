"""Per-song "Song Style" presets: the recipe, its persistence and its panel."""

import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGroupBox, QListWidgetItem

from pianoforge.app.analysis_panel import AnalysisPanel
from pianoforge.app.main_window import MainWindow
from pianoforge.app.settings import (
    DEFAULT_SONG_STYLE,
    SONG_STYLES,
    AppSettings,
    apply_song_style,
    load_settings,
    save_settings,
    song_style,
)
from pianoforge.app.state import AppState
from pianoforge.core import library
from pianoforge.core.models import Note, Score


def _note(pitch, start=0.0, duration=0.4, velocity=100, confidence=0.9):
    return Note(
        pitch=pitch, start=start, duration=duration,
        velocity=velocity, confidence=confidence, source="audio",
    )


def _score(title="Song"):
    return Score(
        title=title,
        notes=[_note(48), _note(55), _note(60), _note(67), _note(72)],
        source_kind="audio",
    )


# --------------------------------------------------------------------------
# The presets themselves
# --------------------------------------------------------------------------
def test_four_song_styles_are_exposed_in_order():
    ids = [style.id for style in SONG_STYLES]

    assert ids == ["piano_cover", "fast", "full_song", "rich"]
    assert DEFAULT_SONG_STYLE == "piano_cover"
    # The selector is only useful if every entry explains itself.
    assert all(style.label and style.description for style in SONG_STYLES)


def test_piano_cover_is_the_current_balanced_default():
    settings = AppSettings()
    canonical, needs_retranscribe = apply_song_style(settings, "piano_cover")

    assert canonical == "piano_cover"
    assert needs_retranscribe is False  # the defaults already are Piano Cover
    assert settings.transcription.merge_gap == pytest.approx(0.04)
    assert settings.transcription.suppress_percussion is False
    assert settings.max_polyphony == 10
    assert settings.transcription.suppress_harmonics is True


def test_fast_style_separates_repeats_and_protects_the_voices():
    settings = AppSettings()
    apply_song_style(settings, "fast")

    assert settings.transcription.merge_gap == pytest.approx(0.02)
    assert settings.transcription.min_duration == pytest.approx(0.03)
    assert settings.restrike_gap_ms == pytest.approx(22.0)
    assert settings.transcription.suppress_percussion is False
    # A small cap is what keeps melody + bass instead of a wall of notes.
    assert settings.max_polyphony == 6


def test_full_song_style_removes_drums_and_narrows_the_register():
    settings = AppSettings()
    apply_song_style(settings, "full_song")

    assert settings.transcription.suppress_percussion is True
    assert settings.transcription.min_frequency == pytest.approx(65.0)
    assert settings.transcription.max_frequency == pytest.approx(2200.0)
    assert settings.max_polyphony == 6
    # Stronger ghost / harmonic cleanup for vocals and cymbals.
    assert settings.transcription.ghost_velocity_ratio == pytest.approx(0.45)
    assert settings.transcription.ghost_max_duration == pytest.approx(0.10)
    assert settings.transcription.harmonic_ratio == pytest.approx(0.45)
    assert settings.transcription.harmonic_max_duration == pytest.approx(0.10)


def test_rich_style_keeps_almost_everything():
    settings = AppSettings()
    apply_song_style(settings, "rich")

    assert settings.max_polyphony == 20
    assert settings.remove_ghosts is False
    assert settings.transcription.suppress_harmonics is False
    assert settings.transcription.merge_gap == pytest.approx(0.035)


def test_apply_song_style_reports_when_the_audio_must_be_read_again():
    settings = AppSettings()

    assert apply_song_style(settings, "piano_cover")[1] is False
    assert apply_song_style(settings, "fast")[1] is True
    # Applying the same preset twice is a no-op, so no pointless re-analysis.
    assert apply_song_style(settings, "fast")[1] is False


def test_unknown_style_falls_back_to_piano_cover():
    assert song_style("nope").id == DEFAULT_SONG_STYLE


# --------------------------------------------------------------------------
# Per-song persistence
# --------------------------------------------------------------------------
def test_song_style_is_saved_with_the_song(tmp_path):
    state = AppState(AppSettings())
    state.library_root = tmp_path
    state.load_score(_score(), persist=True)
    folder = state.source_folder

    state.set_song_style("fast")

    assert library.load_song_style(folder) == "fast"
    meta = json.loads((folder / library.META_FILE).read_text(encoding="utf-8"))
    assert meta["song_style"] == "fast"
    assert state.song_style == "fast"


def test_reopening_a_song_restores_its_own_style(tmp_path):
    rich_folder = library.create_import(tmp_path, _score("Rich"))
    fast_folder = library.create_import(tmp_path, _score("Fast"))
    library.save_song_style(rich_folder, "rich")
    library.save_song_style(fast_folder, "fast")

    state = AppState(AppSettings())
    state.library_root = tmp_path
    state.load_from_library(rich_folder)
    assert state.song_style == "rich"
    assert state.settings.max_polyphony == 20

    state.load_from_library(fast_folder)
    assert state.song_style == "fast"
    assert state.settings.max_polyphony == 6
    assert state.settings.transcription.merge_gap == pytest.approx(0.02)


def test_older_songs_without_metadata_default_to_piano_cover(tmp_path):
    folder = library.create_import(tmp_path, _score("Old"))
    assert not (folder / library.META_FILE).exists()

    assert library.load_song_style(folder) == DEFAULT_SONG_STYLE


def test_set_song_style_emits_the_new_style(qapp):
    state = AppState(AppSettings())
    state.load_score(_score(), persist=False)
    seen: list[str] = []
    state.songStyleChanged.connect(seen.append)

    state.set_song_style("full_song")

    assert seen == ["full_song"]


# --------------------------------------------------------------------------
# The side-panel selector
# --------------------------------------------------------------------------
def test_song_style_selector_sits_at_the_top_of_the_panel(qapp):
    state = AppState(AppSettings())
    panel = AnalysisPanel(state)

    first = panel.layout().itemAt(0).widget()
    assert isinstance(first, QGroupBox)
    assert first.title() == "Song Style"
    assert panel.song_style.count() == len(SONG_STYLES)


def test_panel_sync_updates_the_dropdown_without_emitting(qapp):
    state = AppState(AppSettings())
    panel = AnalysisPanel(state)
    seen: list[str] = []
    panel.songStyleChanged.connect(seen.append)

    panel.sync_song_style("rich")

    assert panel.song_style.currentData() == "rich"
    assert song_style("rich").description in panel.style_hint.text()
    assert seen == []  # no re-analysis loop when the library switches song


def test_panel_pick_applies_and_persists_the_style(qapp, tmp_path):
    state = AppState(AppSettings())
    state.library_root = tmp_path
    state.load_score(_score(), persist=True)
    folder = state.source_folder
    panel = AnalysisPanel(state)
    panel.songStyleChanged.connect(state.set_song_style)

    panel.song_style.setCurrentIndex(panel.song_style.findData("fast"))

    assert state.song_style == "fast"
    assert state.settings.transcription.merge_gap == pytest.approx(0.02)
    assert library.load_song_style(folder) == "fast"
    assert song_style("fast").description in panel.style_hint.text()

# --------------------------------------------------------------------------
# Settings migration
# --------------------------------------------------------------------------
def test_old_settings_with_a_wide_merge_gap_are_tightened_once(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "defaults_version": 2,
        "transcription": {"merge_gap": 0.06},
    }), encoding="utf-8")

    loaded = load_settings(path)

    assert loaded.transcription.merge_gap == pytest.approx(0.04)
    assert loaded.defaults_version == 3


def test_a_merge_gap_chosen_after_the_upgrade_is_kept(tmp_path):
    path = tmp_path / "settings.json"
    settings = AppSettings()
    settings.transcription.merge_gap = 0.02
    save_settings(settings, path)

    assert load_settings(path).transcription.merge_gap == pytest.approx(0.02)

# --------------------------------------------------------------------------
# Window glue (the panel signal -> state -> re-analysis decision)
# --------------------------------------------------------------------------
class _FakeWindow:
    """Just enough of MainWindow to exercise its song-style handlers."""

    def __init__(self, state, panel):
        self.state = state
        self.analysis_panel = panel
        self._reanalyze_worker = None
        self.messages = []
        self.reanalyzed = 0

    def _append_log(self, message):
        self.messages.append(message)

    def _reanalyze_current(self):
        self.reanalyzed += 1


def _audio_score_with_saved_source(tmp_path):
    state = AppState(AppSettings())
    state.library_root = tmp_path
    state.load_score(_score(), raw_bytes=b"RIFFfake", raw_name="clip.wav",
                     persist=True)
    return state


def test_a_style_that_changes_transcription_starts_a_reanalysis(qapp, tmp_path):
    state = _audio_score_with_saved_source(tmp_path)
    panel = AnalysisPanel(state)
    window = _FakeWindow(state, panel)

    MainWindow._on_song_style_changed(window, "fast")

    assert window.reanalyzed == 1
    assert state.song_style == "fast"
    assert library.load_song_style(state.source_folder) == "fast"


def test_a_style_that_only_changes_the_arrangement_does_not_reanalyze(
        qapp, tmp_path):
    state = _audio_score_with_saved_source(tmp_path)
    panel = AnalysisPanel(state)
    window = _FakeWindow(state, panel)

    MainWindow._on_song_style_changed(window, "piano_cover")  # already active
    MainWindow._on_song_style_changed(window, "piano_cover")

    assert window.reanalyzed == 0
    assert state.song_style == "piano_cover"


def test_library_selection_only_previews_the_saved_style(qapp, tmp_path):
    folder = library.create_import(tmp_path, _score("Preview"))
    library.save_song_style(folder, "rich")
    state = AppState(AppSettings())
    panel = AnalysisPanel(state)
    window = _FakeWindow(state, panel)
    item = QListWidgetItem("Preview")
    item.setData(Qt.UserRole, str(folder))

    MainWindow._on_library_selection(window, item)

    assert panel.song_style.currentData() == "rich"
    assert window.reanalyzed == 0
    assert state.song_style == DEFAULT_SONG_STYLE  # nothing was loaded
