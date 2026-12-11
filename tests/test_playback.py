"""Playback start-position modes and the one-key play/stop toggle."""

import threading
import time
from types import SimpleNamespace

import pytest

from PySide6.QtCore import QThread, qInstallMessageHandler

from pianoforge.app.main_window import MainWindow
from pianoforge.app.piano_roll import PianoRoll
from pianoforge.app.settings import AppSettings, load_settings, save_settings
from pianoforge.app.state import AppState
from pianoforge.app.transport import Transport, resolve_start_position
from pianoforge.core.choreography import KeyEvent
from pianoforge.core.models import Note, Score


def test_start_position_beginning():
    assert resolve_start_position("beginning", playhead=30.0, trim_start=9.0) == 0.0


def test_start_position_playhead():
    assert resolve_start_position(
        "playhead", playhead=12.5, trim_start=9.0
    ) == pytest.approx(12.5)


def test_start_position_trim_start():
    assert resolve_start_position(
        "trim_start", playhead=12.5, trim_start=9.0
    ) == pytest.approx(9.0)


def test_start_position_is_clamped_to_the_song():
    assert resolve_start_position("playhead", playhead=99.0, duration=10.0) == pytest.approx(9.99)
    assert resolve_start_position("trim_start", trim_start=-4.0) == 0.0


def test_unknown_start_mode_falls_back_to_the_beginning():
    assert resolve_start_position("nonsense", playhead=5.0) == 0.0


def _stub_window(mode: str, playhead: float, trim_start: float, duration: float):
    win = MainWindow.__new__(MainWindow)
    win.state = SimpleNamespace(
        score=SimpleNamespace(duration=duration),
        settings=SimpleNamespace(playback_start=mode),
    )
    win.piano_roll = SimpleNamespace(
        canvas=SimpleNamespace(position=lambda: playhead)
    )
    win.inspector = SimpleNamespace(
        trim_start=SimpleNamespace(value=lambda: trim_start)
    )
    return win


@pytest.mark.parametrize(
    "mode,expected",
    [("beginning", 0.0), ("playhead", 4.0), ("trim_start", 2.0)],
)
def test_main_window_resolves_each_playback_start_mode(mode, expected):
    win = _stub_window(mode, playhead=4.0, trim_start=2.0, duration=10.0)
    assert MainWindow._playback_start(win) == pytest.approx(expected)


class _FakeTransport:
    def __init__(self, playing: bool) -> None:
        self.is_playing = playing


def _toggle_stub(playing: bool, events: bool = True):
    win = MainWindow.__new__(MainWindow)
    win.transport = _FakeTransport(playing)
    win.state = SimpleNamespace(events=[object()] if events else [])
    win.log = SimpleNamespace(appendPlainText=lambda message: None)
    calls: list[str] = []
    win._stop_all_playback = lambda **kw: calls.append(
        "pause" if not kw.get("rewind", True) else "stop"
    )
    win.transport.resume = lambda *, origin="hotkey": calls.append("resume")
    win._play_selected_library = lambda: calls.append("play")
    MainWindow._toggle_playback(win)
    return calls


def test_play_stop_toggle_pauses_when_playing():
    """F18 while playing is a pause, not a rewind."""
    assert _toggle_stub(playing=True) == ["pause"]


def test_play_stop_toggle_resumes_when_paused():
    """F18 while paused resumes through the transport, not a fresh play."""
    assert _toggle_stub(playing=False) == ["resume"]


def test_play_stop_toggle_plays_the_selection_when_nothing_is_loaded():
    assert _toggle_stub(playing=False, events=False) == ["play"]


def test_transport_uses_the_start_provider(qapp):
    transport = Transport(AppState(), target=None)
    transport.set_start_provider(lambda: 7.25)

    assert transport.is_playing is False
    assert transport._start_seconds() == pytest.approx(7.25)


def test_playhead_can_jump_back_when_playback_starts_earlier(qapp):
    roll = PianoRoll(AppState())

    roll.set_position(10.0)
    roll.set_position(5.0)
    assert roll.position() == pytest.approx(10.0)  # stays monotonic while playing

    roll.set_position(5.0, force=True)
    assert roll.position() == pytest.approx(5.0)


def test_toggle_hotkey_and_start_mode_persist_in_settings_json(tmp_path):
    path = tmp_path / "settings.json"
    save_settings(
        AppSettings(play_toggle_hotkey="F19", playback_start="trim_start"),
        path,
    )

    loaded = load_settings(path)
    assert loaded.play_toggle_hotkey == "F19"
    assert loaded.playback_start == "trim_start"


def test_an_unknown_saved_start_mode_falls_back_to_beginning(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"playback_start": "sideways"}', encoding="utf-8")

    assert load_settings(path).playback_start == "beginning"


# ------------------------------------------------------------------------
# Resume from where playback stopped
# ------------------------------------------------------------------------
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

    def note_on(self, event):
        pass

    def note_off(self, event):
        pass

    def shift_up(self):
        pass

    def shift_down(self):
        pass

    def beat(self):
        pass


def _song_state(seconds: float = 6.0) -> AppState:
    """A song long enough that a half-second of play is well before its end."""
    state = AppState(AppSettings())
    notes = [
        Note(pitch=60 + (i % 12), start=i * 0.5, duration=0.45, velocity=100)
        for i in range(int(seconds / 0.5))
    ]
    state.score = Score(title="Resume", notes=notes)
    state.events = []
    for n in notes:
        state.events.append(KeyEvent(n.start, "down", "s", "s", n.pitch, False))
        state.events.append(
            KeyEvent(n.start + n.duration, "up", "s", "s", n.pitch, False)
        )
    return state


def test_stop_mid_song_rewinds_the_playhead_to_the_start(qapp):
    """Stop is a full stop: the playhead goes back to the beginning."""
    transport = Transport(_song_state(), target=_FakeSynth())
    ticks: list[float] = []
    transport.positionTick.connect(ticks.append)

    transport.play(origin="toolbar")
    assert _wait_until(lambda: transport._engine.position() > 0.6, qapp)

    transport.stop()

    assert transport.is_playing is False
    assert transport._cursor == pytest.approx(0.0, abs=0.01)
    assert ticks[-1] == pytest.approx(0.0, abs=0.01), (
        "Stop must rewind the playhead to the beginning"
    )
    assert transport.resume_position is None, (
        "a full stop forgets the paused position"
    )


def test_pause_mid_song_freezes_and_resume_continues(qapp):
    """F18 semantics at the transport level: pause in place, resume there.

    The resume deliberately ignores the configured Play-from setting - even
    "beginning" - because pause/resume must continue the same performance.
    """
    transport = Transport(_song_state(), target=_FakeSynth())
    ticks: list[float] = []
    transport.positionTick.connect(ticks.append)

    transport.play(origin="toolbar")
    assert _wait_until(lambda: transport._engine.position() > 0.6, qapp)

    transport.pause()
    paused_at = transport.resume_position
    assert paused_at > 0.4, "pause did not capture a mid-song position"
    assert transport._cursor == pytest.approx(paused_at, abs=0.01)
    assert ticks[-1] == pytest.approx(paused_at, abs=0.01)
    assert transport.is_playing is False

    # The event loop keeps running: nothing may yank the frozen playhead.
    _pump(qapp, 0.3)
    assert transport._cursor == pytest.approx(paused_at, abs=0.01)
    assert ticks[-1] == pytest.approx(paused_at, abs=0.01)

    transport.resume(origin="hotkey")  # playback_start is "beginning" below
    assert transport.is_playing
    assert _wait_until(
        lambda: transport._engine.position() >= paused_at + 0.3, qapp
    ), "resume did not continue past the paused position"


def test_a_natural_finish_resets_the_next_play_to_the_beginning(qapp):
    """The song ran to its end: the next Play starts over, it did not stop."""
    transport = Transport(_song_state(seconds=1.2), target=_FakeSynth())
    ticks: list[float] = []
    transport.positionTick.connect(ticks.append)

    transport.play(origin="toolbar")
    deadline = 8.0
    while transport.is_playing and deadline > 0:
        qapp.processEvents()
        time.sleep(0.05)
        deadline -= 0.05
    assert transport.is_playing is False
    # The finish callback fires on the engine thread and its reset is
    # delivered through a queued signal - pump the loop until it lands.
    for _ in range(20):
        qapp.processEvents()
        if ticks and ticks[-1] == pytest.approx(0.0, abs=0.05):
            break
        time.sleep(0.02)
    assert ticks[-1] == pytest.approx(0.0, abs=0.05), (
        "a natural finish must reset the playhead to the beginning"
    )


def test_a_countdown_cancel_keeps_the_previous_position(qapp):
    """Pausing during a pending start delay must not lose the resume point."""
    transport = Transport(_song_state(), target=_FakeSynth())
    transport._cursor = 12.5  # the playhead as the last tick left it
    # The engine is idle (nothing played yet), so pause() falls back to it.

    transport._countdown_active = True
    transport._countdown_timer.start(60_000)  # cancelled by pause()
    transport.pause()

    assert transport._countdown_active is False
    assert not transport._countdown_timer.isActive()
    assert transport._cursor == pytest.approx(12.5)
    assert transport.resume_position == pytest.approx(12.5)


def test_switching_songs_resets_the_playhead_to_the_beginning(qapp, tmp_path):
    """The stopped position belonged to the old song, not the new one."""
    from pianoforge.core import library

    window = MainWindow()
    try:
        window.state.library_root = tmp_path
        window.piano_roll.canvas.set_position(33.0, force=True)

        folder = library.create_import(
            tmp_path, _song_state().score, raw_name=None
        )
        window.state.load_from_library(folder)

        assert window.piano_roll.canvas.position() == pytest.approx(0.0)
    finally:
        window.close()


def test_window_title_is_piano_forge(qapp):
    window = MainWindow()
    try:
        assert window.windowTitle() == "Piano Forge"
    finally:
        window.close()


# ------------------------------------------------------------------------
# The F18 "Play / Stop toggle" hotkey, end to end
#
# The global Quartz tap and the in-window QShortcut both funnel into
# ``MainWindow._on_hotkey("play_toggle")`` → ``_toggle_playback`` - so
# calling that method is exactly what an F18 press does.
# ------------------------------------------------------------------------
def _press_play_toggle(window: MainWindow) -> None:
    window._on_hotkey("play_toggle")


def _wait_until(predicate, qapp, seconds: float = 5.0) -> bool:
    while seconds > 0:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
        seconds -= 0.02
    return False


def _pump(qapp, seconds: float) -> None:
    """Keep the event loop running so queued cross-thread signals land."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)


def test_f18_play_stop_toggle_resumes_from_the_stopped_playhead(qapp):
    """F18 plays, F18 pauses mid-song, F18 resumes from the pause point.

    Regression guard for the disconnect where the engine thread reported a
    *cancelled* run as a natural finish: the queued ``positionTick(0.0)``
    landed after ``Transport.pause()`` had preserved the position and yanked
    the playhead (and the next resume) back to the beginning.

    Uses ``playback_start="beginning"`` on purpose: F18's resume must ignore
    the configured Play-from setting entirely.
    """
    window = MainWindow()
    try:
        state = _song_state()
        window.state.score = state.score
        window.state.events = state.events
        window.state.settings.playback_start = "beginning"
        window.transport.set_target(_FakeSynth())
        # The score was injected directly, so re-enable Play/Stop (the
        # buttons are wired to follow state.scoreChanged).
        window.transport._sync_enabled()

        # F18 #1: start playing.
        _press_play_toggle(window)
        assert window.transport.is_playing
        assert _wait_until(
            lambda: window.transport._engine.position() > 0.8, qapp
        ), "engine did not advance"

        # F18 #2: pause. Read the playhead BEFORE the press: the yank (if it
        # happens) lands after the stop settles, so this is the timestamp
        # that must survive.
        stopped_at = window.piano_roll.canvas.position()
        _press_play_toggle(window)
        assert _wait_until(lambda: not window.transport.is_playing, qapp)
        # Pump the loop for longer than the queued finish signal needs: the
        # playhead must NOT be yanked back to 0 after the stop settles.
        _pump(qapp, 0.3)
        assert window.piano_roll.canvas.position() == pytest.approx(
            stopped_at, abs=0.1
        ), "the visible playhead jumped back after the stop"
        assert window.transport._cursor == pytest.approx(stopped_at, abs=0.1)

        # F18 #3: resume from the stopped playhead, not the beginning.
        _press_play_toggle(window)
        assert window.transport.is_playing
        resumed = _wait_until(
            lambda: window.transport._engine.position()
            >= stopped_at + 0.3,
            qapp,
        )
        assert resumed, "playback did not continue past the paused position"
        # If it had restarted from 0 it would now sit far below stopped_at.
        assert window.transport._engine.position() >= stopped_at - 0.05
    finally:
        window.close()


def test_toolbar_stop_button_rewinds_the_playhead_to_the_start(qapp):
    """The toolbar Stop button stops AND rewinds the playhead to 0.0s."""
    window = MainWindow()
    try:
        state = _song_state()
        window.state.score = state.score
        window.state.events = state.events
        window.state.settings.playback_start = "beginning"
        window.transport.set_target(_FakeSynth())
        window.transport._sync_enabled()

        window.transport.play(origin="toolbar")
        assert _wait_until(
            lambda: window.transport._engine.position() > 0.6, qapp
        )
        window.transport.stop_btn.click()
        assert _wait_until(lambda: not window.transport.is_playing, qapp)
        _pump(qapp, 0.3)
        assert window.piano_roll.canvas.position() == pytest.approx(
            0.0, abs=0.01
        ), "the toolbar Stop must rewind the visible playhead to 0.0s"
        assert window.transport._cursor == pytest.approx(0.0, abs=0.01)
    finally:
        window.close()


def test_esc_stop_all_rewinds_the_playhead_to_the_start(qapp):
    """The Esc "stop all" hotkey stops and rewinds, like the Stop button."""
    window = MainWindow()
    try:
        state = _song_state()
        window.state.score = state.score
        window.state.events = state.events
        window.state.settings.playback_start = "beginning"
        window.transport.set_target(_FakeSynth())

        window.transport.play(origin="toolbar")
        assert _wait_until(
            lambda: window.transport._engine.position() > 0.6, qapp
        )
        # What a real Esc press does: the global tap and the QShortcut both
        # funnel into _on_hotkey("stop_all").
        window._on_hotkey("stop_all")
        assert _wait_until(lambda: not window.transport.is_playing, qapp)
        _pump(qapp, 0.3)
        assert window.piano_roll.canvas.position() == pytest.approx(
            0.0, abs=0.01
        )
        assert window.transport._cursor == pytest.approx(0.0, abs=0.01)
        assert window.transport.resume_position is None
    finally:
        window.close()


def test_stop_rewinds_to_the_trim_start_when_configured(qapp):
    """With Play-from trim_start, Stop/Esc rewind to the Trim Start, not 0."""
    window = MainWindow()
    try:
        state = _song_state()
        window.state.score = state.score
        window.state.events = state.events
        window.state.settings.playback_start = "trim_start"
        window.inspector.trim_start.setValue(2.5)
        window.transport.set_target(_FakeSynth())

        assert window._rewind_position() == pytest.approx(2.5)
        window.transport.play(origin="toolbar")
        assert _wait_until(
            lambda: window.transport._engine.position() >= 2.6, qapp
        )
        window._on_hotkey("stop_all")
        assert _wait_until(lambda: not window.transport.is_playing, qapp)
        _pump(qapp, 0.3)
        assert window.piano_roll.canvas.position() == pytest.approx(
            2.5, abs=0.01
        )
        assert window.transport._cursor == pytest.approx(2.5, abs=0.01)
    finally:
        window.close()


def test_f19_play_selected_starts_from_the_beginning_after_a_pause(qapp):
    """F19 means "play the song from its start" - a pause is discarded."""
    window = MainWindow()
    try:
        state = _song_state()
        window.state.score = state.score
        window.state.events = state.events
        window.state.settings.playback_start = "beginning"
        window.transport.set_target(_FakeSynth())

        window.transport.play(origin="toolbar")
        assert _wait_until(
            lambda: window.transport._engine.position() > 0.6, qapp
        )
        window.transport.pause()
        assert window.transport.resume_position is not None

        # What a real F19 press does: _on_hotkey("play_selected").
        window._on_hotkey("play_selected")
        assert window.transport.is_playing
        assert window.transport.resume_position is None, (
            "a fresh Play must forget the paused position"
        )
        # The run began at the beginning (0.0), not at the paused spot.
        assert window.transport._cursor == pytest.approx(0.0, abs=0.01)
        assert _wait_until(
            lambda: 0.2 < window.transport._engine.position() < 2.0, qapp
        )
        assert window.transport._engine.position() < 1.0, (
            "F19 restarted the song instead of playing from the beginning"
        )
    finally:
        window.close()


def test_toolbar_play_button_starts_from_the_beginning_after_a_pause(qapp):
    """Toolbar Play is a fresh start too: a mid-song pause is discarded."""
    window = MainWindow()
    try:
        state = _song_state()
        window.state.score = state.score
        window.state.events = state.events
        window.state.settings.playback_start = "beginning"
        window.transport.set_target(_FakeSynth())
        window.transport._sync_enabled()

        window.transport.play(origin="toolbar")
        assert _wait_until(
            lambda: window.transport._engine.position() > 0.6, qapp
        )
        window.transport.pause()

        window.transport.play_btn.click()
        assert window.transport.is_playing
        assert window.transport.resume_position is None
        assert window.transport._cursor == pytest.approx(0.0, abs=0.01)
        assert _wait_until(
            lambda: 0.2 < window.transport._engine.position() < 2.0, qapp
        )
        assert window.transport._engine.position() < 1.0
    finally:
        window.close()


def test_saved_playhead_start_mode_migrates_to_beginning(tmp_path):
    """Resuming from the playhead is F18's job now: old settings migrate."""
    path = tmp_path / "settings.json"
    path.write_text('{"playback_start": "playhead"}', encoding="utf-8")

    assert load_settings(path).playback_start == "beginning"
    # A deliberate Trim Start choice is kept, and the default is Beginning.
    path.write_text('{"playback_start": "trim_start"}', encoding="utf-8")
    assert load_settings(path).playback_start == "trim_start"
    assert AppSettings().playback_start == "beginning"


# ------------------------------------------------------------------------
# Global hotkey thread safety (the Quartz tap fires on its own thread)
# ------------------------------------------------------------------------
def test_tap_thread_hotkey_marshals_to_the_gui_thread(qapp):
    """The Quartz tap callback must hop to the GUI thread before emitting.

    A plain Python callable connected to ``triggered`` is delivered DIRECTLY
    on the emitter's thread - so the marshal has to happen inside
    GlobalHotkeys (QMetaObject.invokeMethod onto the main-thread object),
    not just rely on every receiver being a QObject slot.
    """
    from pianoforge.platform.hotkeys import GlobalHotkeys

    hotkeys = GlobalHotkeys()
    app_thread = qapp.thread()
    seen: list[tuple[str, bool, bool]] = []
    hotkeys.triggered.connect(lambda name: seen.append(
        (name, threading.current_thread() is threading.main_thread(),
         QThread.currentThread() is app_thread)))
    hotkeys.status.connect(lambda message: seen.append(
        (message, threading.current_thread() is threading.main_thread(), True)))

    # What the Quartz tap does: emit from the PianoForgeHotkeys thread.
    tap = threading.Thread(target=lambda: (
        hotkeys._emit_hotkey("play_toggle"),
        hotkeys._emit_status("Global hotkeys active."),
    ), name="PianoForgeHotkeys", daemon=True)
    tap.start()
    tap.join()
    assert seen == [], "queued emissions must not deliver before the loop pumps"

    for _ in range(50):
        qapp.processEvents()
        if len(seen) >= 2:
            break
        time.sleep(0.02)

    assert ("play_toggle", True, True) in seen, (
        f"play_toggle ran off the GUI thread: {seen}"
    )
    assert ("Global hotkeys active.", True, True) in seen


def test_f18_from_the_quartz_thread_pauses_on_the_main_thread(qapp):
    """A real F18 press fires the handler from the tap thread mid-playback.

    Regression guard for the native crash (EXC_BAD_ACCESS /
    QObject::killTimer): the hotkey callback ran on the Quartz thread and
    paused an active engine, stopping QTimers from a foreign thread. The
    marshaled dispatch must land the whole pause on the GUI thread.
    """
    window = MainWindow()
    try:
        state = _song_state()
        window.state.score = state.score
        window.state.events = state.events
        window.state.settings.playback_start = "beginning"
        window.transport.set_target(_FakeSynth())
        window.transport._sync_enabled()

        window.transport.play(origin="toolbar")
        assert _wait_until(
            lambda: window.transport._engine.position() > 0.5, qapp
        )

        kill_timer_warnings: list[str] = []
        previous = qInstallMessageHandler(
            lambda mode, ctx, message: kill_timer_warnings.append(message)
        )
        try:
            # Exactly what the Quartz tap does: run the hotkey emission on
            # the PianoForgeHotkeys thread while the engine is live.
            tap = threading.Thread(
                target=lambda: window._hotkeys._emit_hotkey("play_toggle"),
                name="PianoForgeHotkeys", daemon=True,
            )
            tap.start()
            tap.join()
        finally:
            qInstallMessageHandler(previous)

        assert _wait_until(lambda: not window.transport.is_playing, qapp), (
            "the hotkey from the tap thread did not pause playback"
        )
        paused_at = window.transport.resume_position
        assert paused_at is not None and paused_at > 0.3
        _pump(qapp, 0.3)
        assert window.piano_roll.canvas.position() == pytest.approx(
            paused_at, abs=0.1
        )
        assert window.transport._cursor == pytest.approx(paused_at, abs=0.1)

        cross_thread = [w for w in kill_timer_warnings if "another thread" in w]
        assert not cross_thread, (
            "cross-thread QTimer calls during the pause: " + str(cross_thread)
        )
    finally:
        window.close()


def test_natural_finish_from_the_engine_thread_never_touches_a_timer(qapp):
    """The finish path hops to the GUI thread (no cross-thread QTimer.stop)."""
    transport = Transport(_song_state(seconds=1.2), target=_FakeSynth())
    ticks: list[float] = []
    transport.positionTick.connect(ticks.append)

    warnings: list[str] = []
    previous = qInstallMessageHandler(
        lambda mode, ctx, message: warnings.append(message)
    )
    try:
        transport.play(origin="toolbar")
        assert _wait_until(lambda: not transport.is_playing, qapp, seconds=8.0)
        _pump(qapp, 0.3)
    finally:
        qInstallMessageHandler(previous)

    assert ticks and ticks[-1] == pytest.approx(0.0, abs=0.05)
    cross_thread = [w for w in warnings if "another thread" in w]
    assert not cross_thread, (
        "the finish path called QTimer from the engine thread: "
        + str(cross_thread)
    )
