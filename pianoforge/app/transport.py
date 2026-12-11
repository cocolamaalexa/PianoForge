"""Transport bar: Import, Play, Stop, Loop, Speed, Metronome and the
playback target selector (internal synth vs. Roblox keystroke injection).
"""

from __future__ import annotations

from PySide6.QtCore import QMetaObject, QTimer, Signal, Slot, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from ..core import choreography
from ..core.engine import PlaybackEngine
from .state import AppState

#: How long the Fine-Tune "Preview 5s" button plays before it stops itself.
PREVIEW_SECONDS = 5.0


def resolve_start_position(
    mode: str,
    *,
    playhead: float = 0.0,
    trim_start: float = 0.0,
    duration: float | None = None,
) -> float:
    """Return the second at which playback should begin for ``mode``.

    ``mode`` comes from :attr:`AppSettings.playback_start`. Unknown values
    fall back to the beginning so an older/newer settings file can never break
    playback. The result is clamped to the song so Play cannot start past the
    end (where it would appear to do nothing).
    """
    if mode == "playhead":
        start = playhead
    elif mode == "trim_start":
        start = trim_start
    else:
        start = 0.0
    start = max(0.0, float(start))
    if duration is not None:
        limit = max(0.0, float(duration) - 0.01)
        start = min(start, limit)
    return start


class Transport(QWidget):
    """Owns the :class:`PlaybackEngine` and routes events to a target."""

    eventFired = Signal(int, bool)   # (pitch, is_down) for key highlights
    positionTick = Signal(float)
    playingChanged = Signal(bool)
    #: Stop rewound the playhead to the start - the window forces the
    #: monotonic piano-roll cursor back (a plain tick would be refused).
    rewound = Signal(float)
    requestImport = Signal()
    requestSettings = Signal()
    statusMessage = Signal(str)
    #: The 5 s preview started (True) or stopped (False) - the panel mirrors
    #: this on its toggle button.
    previewStateChanged = Signal(bool)

    def __init__(self, state: AppState, target, parent=None) -> None:
        super().__init__(parent)
        self.state = state
        self._target = target
        self._countdown_active = False
        # Supplied by the main window so playback can respect the configured
        # start position (beginning / playhead / trim start).
        self._start_provider = None
        self._engine = PlaybackEngine(
            on_event=self._on_engine_event,
            on_beat=self._on_engine_beat,
            # The finish callback fires on the ENGINE thread; the slot it
            # marshals to runs on the GUI thread (see _engine_finished).
            on_finish=self._on_engine_thread_finished,
        )
        # The cursor is polled from the engine's live clock on the GUI thread
        # at 20 ms (50 fps): smooth enough to glide instead of stepping
        # event-to-event, but well within an energy-friendly 30-60 fps budget.
        # The timer only runs while playing (started in _begin_play, stopped in
        # stop()/_engine_finished and while minimised), so an idle window does
        # no UI work at all.
        self._pos_timer = QTimer(self)
        self._pos_timer.setInterval(20)
        self._pos_timer.timeout.connect(self._tick_position)
        # A single-shot countdown timer (not QTimer.singleShot) so Stop can
        # cancel a pending Roblox countdown instead of letting it fire later.
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setSingleShot(True)
        self._countdown_timer.timeout.connect(self._begin_play)
        # The preview's own clock: stops it after PREVIEW_SECONDS even when the
        # requested span runs past the end of the song.
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.timeout.connect(self.stop_preview)
        self._preview_active = False
        # The synth used by "Preview 5s"; the window supplies it explicitly so
        # a preview always sounds even when the transport target is Roblox.
        self._preview_target = None
        # The playhead position as far as the transport knows it - the last
        # tick while playing, the resolved start when a run begins. Stop uses
        # it as a fallback when the engine has already torn down its clock
        # (e.g. Stop pressed while a Roblox countdown was still pending).
        self._cursor = 0.0
        # Where a pause froze playback (None = nothing to resume). Set by
        # pause(), consumed by resume(), cleared by play()/stop()/a song
        # change/natural finish - those all mean "start over next time".
        self._resume_position: float | None = None
        # A resume that is waiting out a Roblox countdown passes its start
        # through here; _begin_play consumes it.
        self._pending_start: float | None = None
        # Supplied by the main window: the position Stop rewinds the playhead
        # to (0.0, or the Trim Start when playback_start == "trim_start").
        self._rewind_provider = None
        self._build_ui()
        state.scoreChanged.connect(self._sync_enabled)
        # A new song starts at its beginning: the stopped position belonged
        # to the previous song and must not become the next one's resume
        # point (see _on_song_loaded).
        state.songLoaded.connect(self._on_song_loaded)

    # ---------------------------------------------------------------- layout
    def _build_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)

        self.import_btn = QPushButton("Import")
        self.import_btn.setToolTip("Import a score, MIDI, audio file or YouTube link")
        self.import_btn.clicked.connect(self.requestImport.emit)
        layout.addWidget(self.import_btn)

        layout.addSpacing(6)
        self.play_btn = QPushButton("Play")
        self.play_btn.setObjectName("AccentButton")
        self.play_btn.setToolTip("Play the current score")
        # The toolbar waits out the configured Roblox start delay; the global
        # hotkey uses its own (usually 0 s) delay from `_play_selected_library`.
        self.play_btn.clicked.connect(lambda: self.play(origin="toolbar"))
        layout.addWidget(self.play_btn)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setToolTip("Stop playback (or press Esc)")
        self.stop_btn.clicked.connect(self.stop)
        layout.addWidget(self.stop_btn)

        self.loop_box = QCheckBox("Loop")
        layout.addWidget(self.loop_box)

        layout.addSpacing(4)
        layout.addWidget(QLabel("Speed"))
        self.speed = QDoubleSpinBox()
        self.speed.setRange(0.5, 1.5)
        self.speed.setSingleStep(0.05)
        self.speed.setValue(1.0)
        self.speed.setSuffix("x")
        layout.addWidget(self.speed)

        self.metronome_box = QCheckBox("Metronome")
        layout.addWidget(self.metronome_box)

        layout.addStretch(1)

        layout.addWidget(QLabel("Target"))
        self.target_combo = QComboBox()
        self.target_combo.addItems(["Internal synth", "Roblox (keystrokes)"])
        self.target_combo.setToolTip(
            "Where Play sends the macro: the built-in piano, or Roblox's "
            "on-screen keyboard (needs Accessibility permission)."
        )
        layout.addWidget(self.target_combo)

        self.settings_btn = QPushButton("Settings")
        self.settings_btn.clicked.connect(self.requestSettings.emit)
        layout.addWidget(self.settings_btn)

        self._sync_enabled()

    # ----------------------------------------------------------------- state
    def _sync_enabled(self) -> None:
        has_score = self.state.score is not None
        self.play_btn.setEnabled(has_score)
        self.stop_btn.setEnabled(has_score)

    def set_target(self, target) -> None:
        self._target = target

    def set_preview_target(self, target) -> None:
        """The synth used by "Preview 5s" (always the internal one)."""
        self._preview_target = target

    @property
    def target(self):
        return self._target

    def set_start_provider(self, provider) -> None:
        """Install a callable returning the second playback should start at."""
        self._start_provider = provider

    def set_rewind_provider(self, provider) -> None:
        """Install a callable returning where Stop rewinds the playhead to."""
        self._rewind_provider = provider

    @property
    def resume_position(self) -> float | None:
        """The paused timestamp, or ``None`` when nothing is paused."""
        return self._resume_position

    @property
    def is_previewing(self) -> bool:
        return self._preview_active

    @property
    def is_playing(self) -> bool:
        """True while a countdown is pending or the engine is running."""
        return self._countdown_active or self._engine.is_playing

    def _start_seconds(self) -> float:
        if self._start_provider is None:
            return 0.0
        try:
            return max(0.0, float(self._start_provider()))
        except Exception:  # pragma: no cover - a bad provider must not stop Play
            return 0.0

    def _metronome_bpm(self) -> float | None:
        if self.metronome_box.isChecked() and self.state.score is not None:
            return self.state.score.bpm
        return None

    # -------------------------------------------------------------- playback
    def _target_delay(self, origin: str) -> float:
        """Seconds to wait before the first keystroke for ``origin``.

        Only Roblox needs a countdown (the internal synth is heard instantly).
        The toolbar and the global hotkey have separate configured delays: the
        toolbar waits so the user can switch windows, while a hotkey is pressed
        from inside the game and starts immediately by default. A delay of 0
        skips the countdown entirely.
        """
        target = self._target
        if target is None:
            return 0.0
        is_roblox = bool(getattr(target, "is_roblox", False)) or (
            getattr(target, "name", "") == "roblox"
        )
        if not is_roblox:
            return 0.0
        settings = getattr(self.state, "settings", None)
        if origin == "hotkey":
            value = getattr(settings, "roblox_start_delay_hotkey", 0.0)
        else:
            value = getattr(
                settings, "roblox_start_delay_toolbar",
                getattr(target, "countdown_seconds", 3.0),
            )
        try:
            delay = float(value)
        except (TypeError, ValueError):  # pragma: no cover - defensive
            delay = 0.0
        return max(0.0, min(10.0, delay))

    def play(self, *, origin: str = "toolbar") -> None:
        """Play from the configured start - a fresh run, never a resume.

        Toolbar Play and the F19 play-selected hotkey land here; both mean
        "start the song over", so a paused position is discarded (F18 is the
        pause/resume control).
        """
        if self.state.score is None or not self.state.events:
            self.statusMessage.emit("nothing to play")
            return
        self._resume_position = None
        self._pending_start = None
        if self._preview_active:
            self.stop_preview()  # a real run supersedes the 5 s preview
        delay = self._target_delay(origin)
        if delay > 0 and not self._countdown_active:
            self._countdown_active = True
            self.statusMessage.emit(
                f"Switch to the game window - starting in {delay:.1f}s..."
            )
            self._countdown_timer.start(int(round(delay * 1000)))
            return
        self._begin_play()

    def pause(self) -> None:
        """Freeze playback at the current timestamp (the F18 toggle, playing).

        Pause is a stop that *remembers*: the playhead and the cursor stay
        exactly where the song was, and the position is kept aside so the
        next F18 press ( :meth:`resume` ) continues from it - whatever the
        configured Play-from setting says.
        """
        if self._preview_active:
            self._end_preview()
        self._countdown_active = False
        self._countdown_timer.stop()
        self._pos_timer.stop()
        try:
            stopped_at = float(self._engine.position())
        except (TypeError, ValueError):  # pragma: no cover - stubbed engine
            stopped_at = 0.0
        if stopped_at <= 0.0:
            stopped_at = self._cursor
        self._cursor = stopped_at
        self._resume_position = stopped_at
        self._engine.stop()
        if self._target is not None:
            self._target.stop()
        self.playingChanged.emit(False)
        self.positionTick.emit(max(0.0, stopped_at))

    def resume(self, *, origin: str = "hotkey") -> None:
        """Continue from the paused timestamp (the F18 toggle, paused).

        A resume deliberately ignores the configured start position - pause
        then play again must continue the same performance, not restart it.
        With nothing paused (fresh state, after Stop, after the song
        finished, after a song switch) this is an ordinary :meth:`play`.
        """
        if self.state.score is None or not self.state.events:
            self.statusMessage.emit("nothing to play")
            return
        start = self._resume_position
        if start is None:
            self.play(origin=origin)
            return
        if self._preview_active:
            self.stop_preview()  # a real run supersedes the 5 s preview
        self._resume_position = None
        delay = self._target_delay(origin)
        if delay > 0 and not self._countdown_active:
            # Keep the resume point alive until the countdown fires.
            self._pending_start = start
            self._countdown_active = True
            self.statusMessage.emit(
                f"Switch to the game window - resuming in {delay:.1f}s..."
            )
            self._countdown_timer.start(int(round(delay * 1000)))
            return
        self._begin_play(start=start)

    def _begin_play(self, start: float | None = None) -> None:
        self._countdown_active = False
        if self.state.score is None or not self.state.events:
            return
        if start is None:
            start = self._pending_start
        self._pending_start = None
        if start is None:
            start = self._start_seconds()
        self._cursor = start
        self._engine.load(self.state.events, self.state.score.duration)
        if self._target is not None:
            self._target.start()
        self.playingChanged.emit(True)
        self.positionTick.emit(start)
        self._pos_timer.start()
        self._engine.play(
            start=start,
            loop=self.loop_box.isChecked(),
            speed=self.speed.value(),
            metronome_bpm=self._metronome_bpm(),
        )

    def stop(self) -> None:
        """Stop and rewind: the next Play starts at the song's beginning.

        The toolbar Stop button and the Esc "stop all" hotkey land here.
        Unlike :meth:`pause`, nothing is remembered - the playhead goes back
        to the rewind position (0.0 s, or the Trim Start when the configured
        Play-from setting is ``trim_start``, supplied by the window).
        """
        if self._preview_active:
            self._end_preview()
        self._countdown_active = False
        self._countdown_timer.stop()
        self._pos_timer.stop()
        self._engine.stop()
        if self._target is not None:
            self._target.stop()
        try:
            rewind_to = float(self._rewind_provider()) if self._rewind_provider is not None else 0.0
        except Exception:  # pragma: no cover - a bad provider must not break Stop
            rewind_to = 0.0
        rewind_to = max(0.0, rewind_to)
        self._cursor = rewind_to
        self._resume_position = None
        self._pending_start = None
        self.playingChanged.emit(False)
        self.positionTick.emit(rewind_to)
        # The piano-roll cursor is monotonic, so a rewind must be forced.
        self.rewound.emit(rewind_to)

    # --------------------------------------------------------------- preview
    def preview(self, *, start: float = 0.0, seconds: float = PREVIEW_SECONDS) -> None:
        """Play a short burst of the loaded song through the internal synth.

        Always the internal synth, even when the target is Roblox, so a user
        can hear a density/pitch tweak without touching the game window and
        without starting the full macro. Playback begins at ``start`` (the
        caller passes the playhead, or 0.0 at the end of the song) and stops
        itself after ``seconds``.
        """
        if self.state.score is None or not self.state.events:
            self.statusMessage.emit("Preview: nothing to play")
            return
        begin = max(0.0, float(start))
        window = max(0.1, float(seconds))
        events = [
            event for event in self.state.events
            if begin - 1e-9 <= event.time < begin + window
        ]
        target = self._preview_target
        if not events or target is None:
            self.statusMessage.emit(
                f"Preview: no notes in the next {window:.0f}s from {begin:.2f}s"
            )
            return
        # Anything already running (song or preview) must end first: a real
        # run would otherwise keep driving the Roblox target during a preview.
        if self.is_previewing or self.is_playing or self._countdown_active:
            self.stop()
        self._end_preview()
        self._engine.load(events, begin + window)
        target.start()
        self._preview_active = True
        self._pos_timer.start()
        self._engine.play(start=begin, loop=False, speed=self.speed.value())
        self._preview_timer.start(int(round(window * 1000)))
        self.previewStateChanged.emit(True)
        self.statusMessage.emit(
            f"Preview: {window:.0f}s from {begin:.2f}s (internal synth)"
        )

    def toggle_preview(self, start: float = 0.0) -> None:
        if self._preview_active:
            self.stop_preview()
        else:
            self.preview(start=start)

    def stop_preview(self) -> None:
        if self._preview_active:
            self._end_preview()
            self.stop()

    def _end_preview(self) -> None:
        """Release the preview clock/synth without touching the song track."""
        was_active = self._preview_active
        self._preview_active = False
        self._preview_timer.stop()
        target = self._preview_target
        try:
            if target is not None and target is not self._target:
                target.stop()
        except Exception:  # pragma: no cover - a target must never break Stop
            pass
        if was_active:
            self.previewStateChanged.emit(False)

    # ------------------------------------------------------- engine callbacks
    def _tick_position(self) -> None:
        try:
            position = float(self._engine.position())
        except (TypeError, ValueError):  # pragma: no cover - stubbed engine
            position = 0.0
        self._cursor = position
        self.positionTick.emit(position)

    def _on_song_loaded(self) -> None:
        """A different song was loaded: its playhead starts at the beginning.

        The stopped position belonged to the previous song - resuming a new
        song from the old song's timestamp (or keeping its playhead on
        screen) would be wrong, so the cursor goes back to 0 here. Only a
        song *switch* resets; a re-fit or edit of the same song keeps the
        playhead where the user left it.
        """
        self._cursor = 0.0
        self._resume_position = None
        self.positionTick.emit(0.0)

    def _on_engine_event(self, event) -> None:
        target = self._target
        if target is not None:
            if event.is_shift:
                if event.action == "shift_up":
                    target.shift_up()
                else:
                    target.shift_down()
            elif event.action == "down":
                target.note_on(event)
            else:
                target.note_off(event)
        if not event.is_shift:
            self.eventFired.emit(event.pitch, event.action == "down")

    def _on_engine_beat(self, time: float) -> None:
        if self._target is not None:
            self._target.beat()

    def _on_engine_thread_finished(self) -> None:
        """The engine ran to its natural end - reported on the ENGINE thread.

        Everything the finish path touches (the 20 ms tick timer, the preview
        timer, receivers that read widgets) belongs to the GUI thread: a
        ``QTimer.stop()`` from here is the ``QObject::killTimer: Timers
        cannot be stopped from another thread`` assertion that crashed the
        live app. Hop over with a queued invocation.
        """
        QMetaObject.invokeMethod(self, "_engine_finished", Qt.QueuedConnection)

    @Slot()
    def _engine_finished(self) -> None:
        """The finish path, on the GUI thread (see _on_engine_thread_finished)."""
        if self._preview_active:
            self._end_preview()
        self._pos_timer.stop()
        self.playingChanged.emit(False)
        # The song ran to its natural end: the next Play starts over (a
        # pause would have kept the position instead - see pause()).
        self._cursor = 0.0
        self._resume_position = None
        self.positionTick.emit(0.0)
