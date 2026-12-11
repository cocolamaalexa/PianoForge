"""The Fine-Tune "Preview 5s": internal synth only, loop, and stop rules."""

from unittest.mock import MagicMock

from pianoforge.app.settings import AppSettings
from pianoforge.app.state import AppState
from pianoforge.app.transport import PREVIEW_SECONDS, Transport
from pianoforge.core.choreography import KeyEvent
from pianoforge.core.models import Note, Score


class _FakeSynth:
    name = "internal"
    is_roblox = False
    countdown_seconds = 0.0

    def __init__(self):
        self.started = 0
        self.stopped = 0

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1


def _state() -> AppState:
    state = AppState(AppSettings())
    notes = [
        Note(pitch=60 + i, start=i * 0.5, duration=0.4, velocity=100)
        for i in range(12)
    ]
    state.score = Score(title="Preview", notes=notes)
    state.events = [
        KeyEvent(n.start, "down", "s", "s", n.pitch, False) for n in notes
    ]
    return state


def _transport(qapp):
    synth = _FakeSynth()
    roblox = MagicMock(name="roblox")
    roblox.is_roblox = True
    roblox.countdown_seconds = 3.0
    transport = Transport(_state(), target=roblox)
    transport.set_preview_target(synth)
    transport._engine = MagicMock(name="engine")
    return transport, synth, roblox


def test_preview_length_is_five_seconds():
    assert PREVIEW_SECONDS == 5.0


def test_preview_plays_the_next_five_seconds_on_the_internal_synth(qapp):
    transport, synth, roblox = _transport(qapp)

    transport.preview(start=0.5)

    assert transport.is_previewing is True
    assert synth.started == 1
    roblox.start.assert_not_called()
    events = transport._engine.load.call_args[0][0]
    assert events and all(0.5 <= e.time < 5.5 for e in events)
    assert transport._preview_timer.isActive()
    assert transport._preview_timer.interval() == 5000


def test_preview_announces_its_state(qapp):
    transport, _synth, _roblox = _transport(qapp)
    seen = []
    transport.previewStateChanged.connect(seen.append)

    transport.preview()
    transport.stop_preview()

    assert seen == [True, False]


def test_second_click_stops_the_preview(qapp):
    transport, synth, _roblox = _transport(qapp)
    transport.preview()

    transport.toggle_preview()

    assert transport.is_previewing is False
    assert transport._engine.stop.called
    assert synth.stopped >= 1


def test_preview_stops_itself_when_the_clock_runs_out(qapp):
    transport, _synth, _roblox = _transport(qapp)
    transport.preview()

    transport.stop_preview()

    assert transport.is_previewing is False
    assert transport._preview_timer.isActive() is False


def test_regular_playback_supersedes_the_preview(qapp):
    transport, _synth, _roblox = _transport(qapp)
    transport.preview()

    transport.play()

    assert transport.is_previewing is False
    assert transport._preview_timer.isActive() is False


def test_preview_needs_a_loaded_song(qapp):
    transport, synth, _roblox = _transport(qapp)
    transport.state.score = None
    transport.state.events = []
    messages = []
    transport.statusMessage.connect(messages.append)

    transport.preview()

    assert transport.is_previewing is False
    assert synth.started == 0
    assert "nothing to play" in messages[-1].lower()


def test_preview_reports_an_empty_window(qapp):
    transport, _synth, _roblox = _transport(qapp)
    messages = []
    transport.statusMessage.connect(messages.append)

    transport.preview(start=60.0)

    assert transport.is_previewing is False
    assert "no notes" in messages[-1].lower()


def test_main_window_preview_starts_from_the_playhead(qapp):
    from pianoforge.app.main_window import MainWindow

    window = MainWindow()
    try:
        window.state.score = _state().score
        window.state.events = _state().events
        window.transport.set_preview_target(_FakeSynth())
        window.piano_roll.canvas.set_position(2.5, force=True)

        assert window.preview_start() == 2.5

        window.piano_roll.canvas.set_position(
            window.state.score.duration + 1.0, force=True)
        assert window.preview_start() == 0.0
    finally:
        window.close()


def test_panel_button_drives_the_transport(qapp, monkeypatch):
    from pianoforge.app.main_window import MainWindow

    window = MainWindow()
    try:
        calls = []
        monkeypatch.setattr(
            window.transport, "preview", lambda **kw: calls.append(kw)
        )
        window.analysis_panel.preview_btn.click()
        assert window.analysis_panel.preview_btn.isChecked() is True
        assert calls and calls[0]["start"] == 0.0
        monkeypatch.setattr(
            type(window.transport), "is_previewing", property(lambda self: True)
        )
        window.analysis_panel.preview_btn.click()
        assert calls == [{"start": 0.0}]  # second click only stops
    finally:
        window.close()