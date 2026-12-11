"""Tests for CPU/battery energy optimizations.

Verifies that:
- UI timers stop when playback stops/idles
- Audio sink closes after idle timeout
- Global hotkey tap is not created when no bindings configured
- Visual updates pause when window is minimized/hidden
"""

import time
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtCore import QEvent, Qt, QRect
from PySide6.QtGui import QHideEvent, QShowEvent
from PySide6.QtWidgets import QApplication, QMainWindow

from pianoforge.app.keyboard_widget import KeyboardWidget
from pianoforge.app.main_window import MainWindow
from pianoforge.app.piano_roll import PianoRoll
from pianoforge.app.transport import Transport
from pianoforge.platform.hotkeys import GlobalHotkeys, binding_from_sequence
from pianoforge.app.state import AppState
from pianoforge.app.settings import AppSettings
from pianoforge.core.models import Score, Note
from pianoforge.core.choreography import KeyEvent


def _make_test_score():
    """Create a simple test score with one note."""
    return Score(
        title="Test",
        composer="",
        notes=[Note(pitch=60, start=0.0, duration=1.0, velocity=100)],
        tempo_map=[(0.0, 120.0)],
        time_signature=(4, 4),
    )


def _make_test_events():
    """Create a simple test event list."""
    return [
        KeyEvent(time=0.0, pitch=60, physical_key="s", shift=False, action="down", display_char="s"),
        KeyEvent(time=1.0, pitch=60, physical_key="s", shift=False, action="up", display_char="s"),
    ]


class TestTransportTimerStops:
    """Verify the position timer stops cleanly when playback stops."""

    def test_pos_timer_starts_on_play_and_stops_on_stop(self, qapp):
        state = AppState(AppSettings())
        state.score = _make_test_score()
        state.events = _make_test_events()
        transport = Transport(state, target=None)
        transport.set_start_provider(lambda: 0.0)

        # Timer should not be running initially
        assert not transport._pos_timer.isActive()

        # Mock engine to avoid actual thread
        transport._engine.play = MagicMock()
        transport._engine.stop = MagicMock()

        transport.play()
        assert transport._pos_timer.isActive()

        transport.stop()
        assert not transport._pos_timer.isActive()

    def test_pos_timer_stops_on_engine_finish(self, qapp):
        state = AppState(AppSettings())
        state.score = _make_test_score()
        state.events = _make_test_events()
        transport = Transport(state, target=None)
        transport.set_start_provider(lambda: 0.0)

        transport._engine.play = MagicMock()
        transport._engine.stop = MagicMock()

        transport.play()
        assert transport._pos_timer.isActive()

        # Simulate the engine thread reporting a natural finish: it must hop
        # to the GUI thread (a direct QTimer.stop() from the engine thread is
        # the QObject::killTimer assertion), so pump the queued slot through.
        transport._on_engine_thread_finished()
        qapp.processEvents()
        assert not transport._pos_timer.isActive()

    def test_pos_timer_not_running_when_idle(self, qapp):
        """After stop(), timer must be completely stopped (not just paused)."""
        state = AppState(AppSettings())
        state.score = _make_test_score()
        state.events = _make_test_events()
        transport = Transport(state, target=None)
        transport.set_start_provider(lambda: 0.0)

        transport._engine.play = MagicMock()
        transport._engine.stop = MagicMock()

        transport.play()
        transport.stop()

        # Give event loop a moment
        qapp.processEvents()

        assert not transport._pos_timer.isActive()


class TestInternalSynthIdleClose:
    """Verify the audio sink closes after an idle timeout."""

    @patch("pianoforge.platform.capture._HAVE_AUDIO", True)
    @patch("pianoforge.platform.capture.QAudioSink")
    @patch("pianoforge.platform.capture.QAudioFormat")
    def test_sink_creates_on_start_and_closes_after_idle_timeout(self, mock_fmt, mock_sink_class, qapp):
        """Sink should be created on start and closed after idle timeout."""
        from pianoforge.platform.capture import InternalSynth
        
        mock_sink = MagicMock()
        mock_sink_class.return_value = mock_sink

        synth = InternalSynth()
        synth.start()

        # Sink should be created
        mock_sink_class.assert_called_once()
        mock_sink.start.assert_called_once()
        assert synth._sink is not None

        # Stop should schedule idle close
        synth.stop()
        assert synth._idle_timer is not None

        # Fast-forward time past the idle timeout
        with patch("time.monotonic", return_value=time.monotonic() + 1.0):
            synth._close_sink_if_idle()

        # Sink should be closed
        mock_sink.stop.assert_called()
        assert synth._sink is None

    @patch("pianoforge.platform.capture._HAVE_AUDIO", True)
    @patch("pianoforge.platform.capture.QAudioSink")
    @patch("pianoforge.platform.capture.QAudioFormat")
    def test_sink_closes_after_release_tails_finish(self, mock_fmt, mock_sink_class, qapp):
        """Sink should close after release tails finish (no active voices)."""
        from pianoforge.platform.capture import InternalSynth
        
        mock_sink = MagicMock()
        mock_sink_class.return_value = mock_sink

        synth = InternalSynth()
        synth.start()
        synth.note_on(MagicMock(pitch=60, velocity=100))

        # Stop - voices enter release phase
        synth.stop()

        # At this point all voices have release_at set, so idle close is scheduled
        assert synth._idle_timer is not None

        # Fast-forward past idle timeout
        with patch("time.monotonic", return_value=time.monotonic() + 1.0):
            synth._close_sink_if_idle()

        # Sink should be closed (no voices with release_at=None)
        mock_sink.stop.assert_called()
        assert synth._sink is None

    @patch("pianoforge.platform.capture._HAVE_AUDIO", True)
    @patch("pianoforge.platform.capture.QAudioSink")
    @patch("pianoforge.platform.capture.QAudioFormat")
    def test_preview_resets_idle_timer(self, mock_fmt, mock_sink_class, qapp):
        """Preview should reset the idle timer."""
        from pianoforge.platform.capture import InternalSynth
        
        mock_sink = MagicMock()
        mock_sink_class.return_value = mock_sink

        synth = InternalSynth()
        synth.start()
        synth.stop()  # Schedules idle close

        # Preview should cancel the idle timer
        synth.preview(60, ms=100)
        # The preview starts a timer thread for note_off, but _note_activity
        # cancels the idle timer immediately
        assert synth._idle_timer is None  # Cancelled by _note_activity


class TestGlobalHotkeysTap:
    """Verify the Quartz event tap only runs when needed."""

    def test_no_bindings_means_no_tap(self):
        """GlobalHotkeys with empty bindings should not create a tap."""
        hotkeys = GlobalHotkeys()
        hotkeys.set_bindings([])

        # Should not have started a thread
        assert hotkeys._thread is None
        assert hotkeys._tap is None

    def test_bindings_can_be_cleared_to_stop_tap(self):
        """Setting empty bindings stops an existing tap."""
        hotkeys = GlobalHotkeys()

        # First with bindings
        binding = binding_from_sequence("test", "F19")
        hotkeys.set_bindings([binding])
        # (In test env without Quartz, thread won't start, but we can check state)
        assert hotkeys._bindings == [binding]

        # Now clear
        hotkeys.set_bindings([])
        assert hotkeys._bindings == []
        # stop() should have been called internally
        assert hotkeys._thread is None

    @staticmethod
    def _fake_quartz(*, autorepeat: int, keycode: int = 80):
        """A stand-in Quartz module returning one synthetic key event."""
        ids = {
            "keycode": 1,
            "autorepeat": 2,
            "marker": 3,
            "source_pid": 4,
        }
        q = MagicMock()
        q.kCGEventKeyDown = 10
        q.kCGEventKeyUp = 11
        q.kCGEventTapDisabledByTimeout = 99
        q.kCGEventTapDisabledByUserInput = 98
        q.kCGKeyboardEventKeycode = ids["keycode"]
        q.kCGKeyboardEventAutorepeat = ids["autorepeat"]
        q.kCGEventSourceUserData = ids["marker"]
        q.kCGEventSourceUnixProcessID = ids["source_pid"]

        def _field(event, field):
            return {
                ids["keycode"]: keycode,
                ids["autorepeat"]: autorepeat,
                ids["marker"]: 0,          # a real (non-synthetic) event
                ids["source_pid"]: 0,      # from another process
            }[field]

        q.CGEventGetIntegerValueField.side_effect = _field
        q.CGEventGetFlags.return_value = 0
        q.CGEventTapEnable = MagicMock()
        return q

    def test_keydown_fires_once_but_autorepeat_is_ignored(self):
        """A fresh KeyDown triggers; a held-key auto-repeat does not."""
        hotkeys = GlobalHotkeys()
        binding = binding_from_sequence("toggle", "F19")
        hotkeys._bindings = [binding]
        seen: list[str] = []
        hotkeys.triggered.connect(seen.append)

        # A genuine press (autorepeat == 0) fires the shortcut.
        hotkeys._quartz = self._fake_quartz(autorepeat=0)
        hotkeys._tap_callback(None, 10, "event", None)
        assert seen == ["toggle"]

        # macOS repeats the KeyDown while held; those must be ignored so the
        # shortcut does not keep re-firing.
        hotkeys._quartz = self._fake_quartz(autorepeat=1)
        hotkeys._tap_callback(None, 10, "event", None)
        assert seen == ["toggle"]  # unchanged

        # KeyUp (if the tap ever sees one) is a no-op.
        hotkeys._tap_callback(None, 11, "event", None)
        assert seen == ["toggle"]


class TestKeyboardWidgetPartialRepaint:
    """Verify KeyboardWidget only repaints the changed key."""

    def test_set_active_only_updates_changed_key(self, qapp):
        """set_active should only call update on the key's rect, not full widget."""
        kb = KeyboardWidget()
        kb.resize(600, 120)
        kb.show()
        qapp.processEvents()

        # Force layout and cache creation by triggering paintEvent
        # We can't easily trigger paintEvent in offscreen, so test the logic directly
        kb._rects = kb._layout()
        kb._key_rects = {p: r for p, r, _ in kb._rects}

        # Mock update to track calls
        with patch.object(kb, "update") as mock_update:
            kb.set_active(60, True)  # Middle C
            # Should call update with a rect, not full widget
            mock_update.assert_called_once()
            arg = mock_update.call_args[0][0]
            # Should be a QRect covering just this key: a single white key is
            # one column wide (full height, but far narrower than the widget).
            assert isinstance(arg, QRect)
            assert arg.width() < kb.width()

    def test_clear_active_updates_all_active_keys(self, qapp):
        """clear_active should update rects for all active keys."""
        kb = KeyboardWidget()
        kb.resize(600, 120)
        kb.show()
        qapp.processEvents()

        kb._rects = kb._layout()
        kb._key_rects = {p: r for p, r, _ in kb._rects}

        kb.set_active(60, True)
        kb.set_active(62, True)
        qapp.processEvents()

        with patch.object(kb, "update") as mock_update:
            kb.clear_active()
            # Should call update twice (once per active key)
            assert mock_update.call_count == 2

    def test_cache_rebuilt_at_new_size_on_resize(self, qapp):
        """Resize should invalidate and rebuild the static cache at the new size."""
        kb = KeyboardWidget()
        kb.resize(600, 120)
        kb.show()
        qapp.processEvents()

        # Build a cache at the old size.
        old_cache = kb._render_static()
        kb._cache = old_cache
        assert kb._cache.width() == 600

        # Resize invalidates it, and the next paint rebuilds at the new size.
        kb.resize(800, 120)
        qapp.processEvents()

        assert kb._cache is not old_cache
        assert kb._cache.width() == 800
        assert kb._cache.height() == 120


class TestPianoRollPlayheadPartialRepaint:
    """Verify PianoRoll only repaints the playhead strip."""

    def test_set_position_only_repaints_playhead_strip(self, qapp):
        """set_position should only update the strip the playhead crosses."""
        state = AppState()
        roll = PianoRoll(state)
        roll.resize(800, 400)
        roll.show()
        qapp.processEvents()

        # Set initial position to build cache (need a score for content width)
        state.score = _make_test_score()
        roll.set_position(5.0)
        qapp.processEvents()

        with patch.object(roll, "update") as mock_update:
            # A small advance should repaint only a narrow strip, not the
            # whole tens-of-thousands-of-pixels-wide canvas.
            roll.set_position(5.1)
            mock_update.assert_called_once()
            rect = mock_update.call_args[0][0]
            assert isinstance(rect, QRect)
            assert rect.width() < roll.width()  # Narrow strip, not full width
            assert rect.height() == roll.height()  # Full height


class TestMainWindowWindowState:
    """Verify visual updates pause when window is minimized/hidden."""

    def test_pause_visual_updates_stops_timer_and_clears_keyboard(self, qapp):
        """_pause_visual_updates should stop timer and clear keyboard."""
        win = MainWindow.__new__(MainWindow)
        QMainWindow.__init__(win)
        win.transport = MagicMock()
        win.transport._pos_timer = MagicMock()
        win.transport.is_playing = True
        win.keyboard = MagicMock()

        win._pause_visual_updates()

        win.transport._pos_timer.stop.assert_called()
        win.keyboard.clear_active.assert_called()

    def test_resume_visual_updates_restarts_timer_when_playing(self, qapp):
        """_resume_visual_updates should restart timer if playing."""
        win = MainWindow.__new__(MainWindow)
        QMainWindow.__init__(win)
        win.transport = MagicMock()
        win.transport._pos_timer = MagicMock()
        win.transport.is_playing = True

        win._resume_visual_updates()

        win.transport._pos_timer.start.assert_called()

    def test_resume_visual_updates_does_not_restart_when_stopped(self, qapp):
        """_resume_visual_updates should not restart timer if not playing."""
        win = MainWindow.__new__(MainWindow)
        QMainWindow.__init__(win)
        win.transport = MagicMock()
        win.transport._pos_timer = MagicMock()
        win.transport.is_playing = False

        win._resume_visual_updates()

        win.transport._pos_timer.start.assert_not_called()

    def test_hideEvent_calls_pause(self, qapp):
        """hideEvent should call _pause_visual_updates."""
        win = MainWindow.__new__(MainWindow)
        QMainWindow.__init__(win)
        win.transport = MagicMock()
        win.transport._pos_timer = MagicMock()
        win.transport.is_playing = True
        win.keyboard = MagicMock()

        win.hideEvent(QHideEvent())

        win.transport._pos_timer.stop.assert_called()
        win.keyboard.clear_active.assert_called()

    def test_showEvent_calls_resume_when_not_minimized(self, qapp):
        """showEvent should call _resume_visual_updates when not minimized."""
        win = MainWindow.__new__(MainWindow)
        QMainWindow.__init__(win)
        win.transport = MagicMock()
        win.transport._pos_timer = MagicMock()
        win.transport.is_playing = True
        # Skip the one-time window fitting / glass setup in showEvent.
        win.setProperty("pf_fitted", True)
        win.setProperty("pf_screen_hooked", True)
        win._glass = False
        win.windowState = lambda: Qt.WindowNoState

        win.showEvent(QShowEvent())

        win.transport._pos_timer.start.assert_called()


class TestEngineEfficiency:
    """Verify the playback engine sleeps efficiently without busy-waiting."""

    def test_wait_until_sleeps_in_bulk_then_spins_short(self):
        """_wait_until should use time.sleep for bulk, then short sleeps, then spin."""
        from pianoforge.core.engine import PlaybackEngine

        engine = PlaybackEngine()
        engine._stop = MagicMock()
        engine._stop.is_set.return_value = False

        deadline = time.perf_counter() + 0.1  # 100ms in future

        with patch("time.sleep") as mock_sleep, patch("time.perf_counter") as mock_perf:
            mock_perf.side_effect = [
                deadline - 0.1,  # First call: 100ms remaining
                deadline - 0.05,  # After first sleep
                deadline - 0.001,  # After second sleep
                deadline + 0.001,  # Past deadline
            ]
            result = engine._wait_until(deadline)

        assert result is True
        # Should have called sleep at least once for bulk wait
        assert mock_sleep.call_count >= 1
        # First sleep should be ~99ms (bulk - 1ms)
        assert mock_sleep.call_args_list[0][0][0] == pytest.approx(0.099, abs=0.01)

    def test_wait_until_respects_stop_event(self):
        """_wait_until should return False immediately if stop is set."""
        from pianoforge.core.engine import PlaybackEngine

        engine = PlaybackEngine()
        engine._stop = MagicMock()
        engine._stop.is_set.return_value = True

        deadline = time.perf_counter() + 1.0
        result = engine._wait_until(deadline)
        assert result is False


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
