"""Tests for re-analyzing a saved library song without re-downloading it."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from pianoforge.app.analysis_panel import AnalysisPanel
from pianoforge.app.main_window import MainWindow
from pianoforge.app.settings import AppSettings
from pianoforge.app.state import AppState
from pianoforge.core import library
from pianoforge.core.models import Note, Score


def _score(title="Song", pitch=60):
    return Score(
        title=title,
        notes=[Note(pitch=pitch, start=0.0, duration=0.5, source="audio")],
        source_kind="audio",
        source_ref="https://youtu.be/example",
    )


def test_new_import_keeps_the_source_audio(tmp_path):
    folder = library.create_import(
        tmp_path, _score(), raw_bytes=b"RIFF-wave", raw_name="song.wav"
    )

    audio = library.source_audio_path(folder)

    assert audio is not None
    assert audio.name == "song.wav"
    assert audio.read_bytes() == b"RIFF-wave"


def test_source_audio_path_returns_none_for_an_old_entry(tmp_path):
    folder = tmp_path / "old-entry"
    library.save_score(folder, _score())

    assert library.source_audio_path(folder) is None


def test_state_exposes_the_saved_audio_path(tmp_path):
    state = AppState(AppSettings())
    folder = library.create_import(
        tmp_path, _score(), raw_bytes=b"audio", raw_name="song.mp3"
    )
    state.source_folder = folder

    assert state.saved_audio_path() == library.source_audio_path(folder)
    assert state.saved_audio_path().name == "song.mp3"


def test_apply_reanalysis_updates_memory_and_both_json_files(tmp_path):
    state = AppState(AppSettings())
    state.library_root = tmp_path
    original = _score("Original", pitch=60)
    folder = library.create_import(
        tmp_path, original, raw_bytes=b"audio", raw_name="song.wav"
    )
    state.source_folder = folder
    state.original = original
    state.score = original.copy()

    fresh = _score("Ignored title", pitch=64)
    state.apply_reanalysis(fresh)

    # The library identity (title/source_ref) survives; the notes are new.
    assert state.original.title == "Original"
    assert state.original.source_ref == "https://youtu.be/example"
    assert [n.pitch for n in state.original.notes] == [64]
    assert [n.pitch for n in state.score.notes] == [64]

    for name in ("score.json", "original.json"):
        data = json.loads((folder / name).read_text(encoding="utf-8"))
        assert data["title"] == "Original"
        assert data["notes"][0]["pitch"] == 64


def test_reanalyze_without_saved_audio_reports_clearly(qapp):
    win = MainWindow.__new__(MainWindow)
    win.state = SimpleNamespace(
        original=SimpleNamespace(title="Old", source_ref=""),
        saved_audio_path=lambda: None,
    )
    logs: list[str] = []
    win._append_log = logs.append

    with patch("pianoforge.app.main_window.QMessageBox.information") as info:
        MainWindow._reanalyze_current(win)

    info.assert_called_once()
    assert "no saved audio" in logs[-1].lower()


def test_on_reanalyzed_applies_the_score_and_reenables_the_button(qapp):
    win = MainWindow.__new__(MainWindow)
    win.state = SimpleNamespace(apply_reanalysis=MagicMock())
    win.analysis_panel = SimpleNamespace(
        reanalyze_btn=SimpleNamespace(setEnabled=MagicMock())
    )
    win._append_log = lambda _message: None
    win._reanalyze_worker = object()

    MainWindow._on_reanalyzed(win, _score(pitch=72), b"", "song.wav")

    win.state.apply_reanalysis.assert_called_once()
    win.analysis_panel.reanalyze_btn.setEnabled.assert_called_once_with(True)
    assert win._reanalyze_worker is None


def test_on_reanalyze_failed_reenables_and_warns(qapp):
    win = MainWindow.__new__(MainWindow)
    win.analysis_panel = SimpleNamespace(
        reanalyze_btn=SimpleNamespace(setEnabled=MagicMock())
    )
    win._append_log = lambda _message: None
    win._reanalyze_worker = object()

    with patch("pianoforge.app.main_window.QMessageBox.warning") as warning:
        MainWindow._on_reanalyze_failed(win, "basic-pitch exploded")

    warning.assert_called_once()
    win.analysis_panel.reanalyze_btn.setEnabled.assert_called_once_with(True)
    assert win._reanalyze_worker is None


def test_analysis_panel_reanalyze_button_emits(qapp):
    panel = AnalysisPanel(AppState(AppSettings()))
    seen: list[bool] = []
    panel.reanalyzeRequested.connect(lambda: seen.append(True))

    panel.reanalyze_btn.click()

    assert seen == [True]
