"""Tests for the separate toolbar / hotkey Roblox start delays."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pianoforge.app.analysis_panel import AnalysisPanel
from pianoforge.app.settings import AppSettings, SettingsDialog, load_settings, save_settings
from pianoforge.app.state import AppState
from pianoforge.app.transport import Transport
from pianoforge.core.choreography import KeyEvent
from pianoforge.core.models import Note, Score


class _FakeRoblox:
    name = "roblox"
    is_roblox = True
    countdown_seconds = 3.0

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None


def _state(toolbar: float = 3.0, hotkey: float = 0.0) -> AppState:
    state = AppState(AppSettings(
        roblox_start_delay_toolbar=toolbar,
        roblox_start_delay_hotkey=hotkey,
    ))
    state.score = Score(notes=[Note(pitch=60, start=0.0, duration=0.2)])
    state.events = [KeyEvent(0.0, "down", "s", "s", 60, False)]
    return state


def _transport(state: AppState, target) -> Transport:
    transport = Transport(state, target=target)
    transport._begin_play = MagicMock()
    return transport


def test_toolbar_play_uses_the_toolbar_delay(qapp):
    transport = _transport(_state(toolbar=3.0, hotkey=0.0), _FakeRoblox())

    transport.play(origin="toolbar")

    assert transport._countdown_active is True
    assert transport._countdown_timer.interval() == 3000
    transport._begin_play.assert_not_called()


def test_hotkey_play_uses_the_hotkey_delay(qapp):
    transport = _transport(_state(toolbar=3.0, hotkey=1.5), _FakeRoblox())

    transport.play(origin="hotkey")

    assert transport._countdown_active is True
    assert transport._countdown_timer.interval() == 1500
    transport._begin_play.assert_not_called()


def test_zero_toolbar_delay_skips_the_countdown(qapp):
    transport = _transport(_state(toolbar=0.0, hotkey=0.0), _FakeRoblox())

    transport.play(origin="toolbar")

    assert transport._countdown_active is False
    transport._begin_play.assert_called_once()


def test_hotkey_starts_immediately_while_toolbar_waits(qapp):
    state = _state(toolbar=3.0, hotkey=0.0)
    transport = _transport(state, _FakeRoblox())

    transport.play(origin="hotkey")

    assert transport._countdown_active is False
    transport._begin_play.assert_called_once()


def test_internal_synth_never_counts_down(qapp):
    transport = _transport(
        _state(toolbar=3.0, hotkey=3.0),
        SimpleNamespace(name="internal synth", is_roblox=False),
    )

    transport.play(origin="toolbar")

    assert transport._countdown_active is False
    transport._begin_play.assert_called_once()


def test_stop_cancels_a_pending_countdown(qapp):
    transport = _transport(_state(toolbar=3.0), _FakeRoblox())

    transport.play(origin="toolbar")
    assert transport._countdown_active is True

    transport.stop()

    assert transport._countdown_active is False
    assert transport._countdown_timer.isActive() is False


def test_delays_persist_and_are_clamped(tmp_path):
    path = tmp_path / "settings.json"
    save_settings(AppSettings(
        roblox_start_delay_toolbar=4.5,
        roblox_start_delay_hotkey=0.7,
    ), path)

    loaded = load_settings(path)
    assert loaded.roblox_start_delay_toolbar == pytest.approx(4.5)
    assert loaded.roblox_start_delay_hotkey == pytest.approx(0.7)

    path.write_text(
        '{"roblox_start_delay_toolbar": 99, '
        '"roblox_start_delay_hotkey": -5, '
        '"restrike_gap_ms": "oops"}',
        encoding="utf-8",
    )
    loaded = load_settings(path)
    assert loaded.roblox_start_delay_toolbar == 10.0
    assert loaded.roblox_start_delay_hotkey == 0.0
    assert loaded.restrike_gap_ms == 30.0  # malformed value falls back


def test_settings_dialog_edits_and_saves_both_delays(qapp):
    settings = AppSettings(
        roblox_start_delay_toolbar=3.0,
        roblox_start_delay_hotkey=0.0,
    )
    dialog = SettingsDialog(settings)

    assert dialog.roblox_toolbar_delay.value() == pytest.approx(3.0)
    assert dialog.roblox_hotkey_delay.value() == pytest.approx(0.0)

    dialog.roblox_toolbar_delay.setValue(2.5)
    dialog.roblox_hotkey_delay.setValue(0.4)
    dialog._commit()

    assert settings.roblox_start_delay_toolbar == pytest.approx(2.5)
    assert settings.roblox_start_delay_hotkey == pytest.approx(0.4)


def test_restrike_gap_defaults_and_finetune_roundtrip(qapp):
    settings = AppSettings()
    assert settings.restrike_gap_ms == pytest.approx(30.0)

    state = AppState(settings)
    panel = AnalysisPanel(state)
    panel.repeat_slider.setValue(35)
    panel._apply_finetune()

    assert settings.restrike_gap_ms == pytest.approx(35.0)
