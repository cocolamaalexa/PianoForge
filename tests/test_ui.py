"""UI behaviour: the settings dialog scrolls and fullscreen fills the screen."""

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QGroupBox, QMainWindow

from pianoforge.app.main_window import MainWindow, _MAX_WINDOW_SIZE
from pianoforge.app.settings import AppSettings, SettingsDialog


def test_settings_dialog_only_holds_playback_and_hotkeys(qapp):
    dialog = SettingsDialog(AppSettings())
    dialog.show()
    qapp.processEvents()

    assert dialog.scroll.widgetResizable()
    content = dialog.scroll.widget()
    assert content is not None

    groups = content.findChildren(QGroupBox)
    assert [group.title() for group in groups] == ["Playback", "Keybinds / Hotkeys"]
    assert all(content.isAncestorOf(group) for group in groups)

    # The old audio/transcription forms must be gone for good.
    for removed in (
        "arrangement_density", "max_polyphony", "remove_ghosts",
        "suppress_harmonics", "harmonic_ratio", "restrike_gap",
        "suppress_percussion", "chord_snap", "merge_gap", "onset_threshold",
        "export_json", "export_events",
    ):
        assert not hasattr(dialog, removed)

    dialog.close()


def test_settings_dialog_is_compact_and_keeps_buttons_pinned(qapp):
    dialog = SettingsDialog(AppSettings())

    # The button row must sit outside the scrolling widget so it stays
    # reachable at any scroll position.
    assert not dialog.scroll.widget().isAncestorOf(dialog.buttons)
    assert dialog.buttons.parent() is dialog
    assert 400 <= dialog.height() <= 520  # compact, not a wall of controls

    # Two short groups fit without scrolling at the default size.
    dialog.show()
    qapp.processEvents()
    assert (dialog.scroll.widget().sizeHint().height()
            <= dialog.scroll.viewport().height())
    dialog.close()


def test_settings_dialog_accepts_single_key_toggle_and_blank_hotkeys(qapp):
    settings = AppSettings(
        play_selected_hotkey="",
        stop_all_hotkey="",
        play_toggle_hotkey="",
    )
    dialog = SettingsDialog(settings)

    dialog.play_selected.clear()
    dialog.stop_all.clear()
    dialog.play_toggle.setKeySequence(QKeySequence("F19"))
    dialog.playback_start.setCurrentIndex(
        dialog.playback_start.findData("trim_start")
    )
    dialog._commit()

    assert settings.play_selected_hotkey == ""
    assert settings.stop_all_hotkey == ""
    assert settings.play_toggle_hotkey == "F19"
    assert settings.playback_start == "trim_start"
    assert not dialog.isVisible()  # accepted/closed cleanly


def test_fullscreen_lifts_the_size_cap_and_exit_restores_it(qapp):
    # Build a real MainWindow without its heavy __init__ (synth, hotkeys and
    # native glass are irrelevant to the sizing maths).
    win = MainWindow.__new__(MainWindow)
    QMainWindow.__init__(win)
    win._windowed_geometry = None
    win._was_fullscreen = False
    win.resize(800, 600)

    win._fit_to_screen()
    assert win.maximumWidth() < _MAX_WINDOW_SIZE
    assert win.maximumHeight() < _MAX_WINDOW_SIZE

    win.setWindowState(win.windowState() | Qt.WindowFullScreen)
    win.changeEvent(QEvent(QEvent.WindowStateChange))
    assert win._was_fullscreen
    assert win.maximumWidth() == _MAX_WINDOW_SIZE
    assert win.maximumHeight() == _MAX_WINDOW_SIZE

    # Re-fitting while fullscreen must not re-apply the windowed cap (that is
    # what produced the black letterbox bars).
    win._fit_to_screen()
    assert win.maximumWidth() == _MAX_WINDOW_SIZE
    assert win.maximumHeight() == _MAX_WINDOW_SIZE

    win.setWindowState(win.windowState() & ~Qt.WindowFullScreen)
    win.changeEvent(QEvent(QEvent.WindowStateChange))
    assert not win._was_fullscreen
    assert win.maximumWidth() < _MAX_WINDOW_SIZE
    assert win.maximumHeight() < _MAX_WINDOW_SIZE

    win.deleteLater()