"""Absolute-time playback scheduler built on ``time.perf_counter``.

Pure Python and GUI-free: the UI injects callbacks for key highlights,
synthesised audio and (optionally) keystroke injection. Runs on a daemon
thread so the Qt event loop stays responsive.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

from .choreography import KeyEvent

EventCallback = Callable[[KeyEvent], None]
BeatCallback = Callable[[float], None]
FinishCallback = Callable[[], None]


@dataclass(frozen=True)
class PlaybackState:
    playing: bool
    position: float
    duration: float


class PlaybackEngine:
    """Schedule and fire key events at absolute times with speed + loop."""

    def __init__(
        self,
        *,
        on_event: EventCallback | None = None,
        on_beat: BeatCallback | None = None,
        on_finish: FinishCallback | None = None,
    ) -> None:
        self._on_event = on_event
        self._on_beat = on_beat
        self._on_finish = on_finish
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._events: list[KeyEvent] = []
        self._duration = 0.0
        self._position = 0.0
        # Live-clock anchors so the cursor can be read between events without
        # stepping: position = start + (now - base) * speed, clamped to range.
        self._run_base = 0.0
        self._run_start = 0.0
        self._run_speed = 1.0
        self._live = False
        # True while a run is being torn down by stop(): a cancelled run must
        # not report on_finish, which callers treat as "the song reached its
        # natural end" (and reset the playhead on).
        self._cancelled = False

    # ---- configuration ---------------------------------------------------
    def load(self, events: list[KeyEvent], duration: float | None = None) -> None:
        self._events = sorted(events, key=lambda e: e.time)
        if duration is not None:
            self._duration = duration
        elif self._events:
            self._duration = self._events[-1].time
        else:
            self._duration = 0.0

    @property
    def duration(self) -> float:
        return self._duration

    @property
    def is_playing(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def position(self) -> float:
        if self._live:
            elapsed = (time.perf_counter() - self._run_base) * self._run_speed
            return max(0.0, min(self._duration, self._run_start + elapsed))
        return self._position

    def state(self) -> PlaybackState:
        return PlaybackState(self.is_playing, self.position(), self._duration)

    # ---- control ---------------------------------------------------------
    def play(
        self,
        *,
        start: float = 0.0,
        loop: bool = False,
        speed: float = 1.0,
        metronome_bpm: float | None = None,
    ) -> None:
        if self.is_playing:
            self.stop()
        self._cancelled = False
        speed = speed or 1.0
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            kwargs=dict(start=start, loop=loop, speed=speed, metronome_bpm=metronome_bpm),
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        # Flag the cancellation before the thread notices: its finally block
        # runs on the engine thread and would otherwise report a natural
        # finish for a run the user deliberately stopped.
        self._cancelled = True
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=1.5)
        self._thread = None
        self._live = False
        self._position = 0.0

    # ---- internals -------------------------------------------------------
    def _run(self, *, start: float, loop: bool, speed: float, metronome_bpm: float | None) -> None:
        try:
            begin = start
            while True:
                completed = self._run_once(begin, speed, metronome_bpm)
                if not completed or not loop or self._stop.is_set():
                    break
                begin = 0.0
        finally:
            self._live = False
            self._position = 0.0
            if not self._cancelled and self._on_finish is not None:
                self._on_finish()

    def _build_schedule(self, start: float, metronome_bpm: float | None):
        schedule: list[tuple[float, str, KeyEvent | None]] = []
        for ev in self._events:
            if ev.time >= start - 1e-9:
                schedule.append((ev.time, "event", ev))
        if metronome_bpm and self._duration > 0:
            period = 60.0 / metronome_bpm
            t = start
            while t < self._duration:
                schedule.append((t, "beat", None))
                t += period
        schedule.sort(key=lambda item: item[0])
        return schedule

    def _run_once(self, start: float, speed: float, metronome_bpm: float | None) -> bool:
        schedule = self._build_schedule(start, metronome_bpm)
        base = time.perf_counter()
        # Publish the clock anchors so ``position()`` can glide smoothly between
        # events instead of stepping from one key-press to the next.
        self._run_base = base
        self._run_start = start
        self._run_speed = speed
        self._live = True

        for t, kind, ev in schedule:
            delay = (t - start) / speed
            if not self._wait_until(base + delay):
                return False
            self._position = t
            if kind == "event" and self._on_event is not None and ev is not None:
                self._on_event(ev)
            elif kind == "beat" and self._on_beat is not None:
                self._on_beat(t)

        tail = (self._duration - start) / speed
        if not self._wait_until(base + tail):
            return False
        self._position = self._duration
        return True

    def _wait_until(self, deadline: float) -> bool:
        # Sleep off the bulk of the wait, tighten to short sleeps near the
        # deadline, then spin only the final ~0.3 ms. The spin is what gives
        # tight attacks; keeping it short avoids burning a core (and starving
        # the audio thread) on dense scores.
        while True:
            if self._stop.is_set():
                return False
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return True
            if remaining > 0.002:
                time.sleep(remaining - 0.001)
            elif remaining > 0.0003:
                time.sleep(0.0002)
            # else: spin the final fraction of a millisecond
