import threading

from pianoforge.core import engine
from pianoforge.core.choreography import KeyEvent


def _events():
    return [
        KeyEvent(0.00, "down", "t", "t", 60, False),
        KeyEvent(0.10, "up", "t", "t", 60, False),
        KeyEvent(0.20, "down", "s", "S", 73, True),
        KeyEvent(0.30, "up", "s", "S", 73, True),
    ]


def test_engine_fires_events_in_order():
    seen = []
    finished = threading.Event()
    eng = engine.PlaybackEngine(
        on_event=lambda e: seen.append((e.action, e.physical_key)),
        on_finish=finished.set,
    )
    eng.load(_events(), duration=0.35)
    eng.play(speed=8.0)
    assert finished.wait(3.0)
    assert seen == [("down", "t"), ("up", "t"), ("down", "s"), ("up", "s")]


def test_engine_metronome_beats():
    beats = []
    finished = threading.Event()
    eng = engine.PlaybackEngine(on_beat=beats.append, on_finish=finished.set)
    eng.load(_events(), duration=0.4)
    eng.play(speed=8.0, metronome_bpm=120.0)
    assert finished.wait(3.0)
    assert len(beats) >= 1  # 120 bpm over 0.4s => a beat at t=0 and t=0.5(>dur)


def test_engine_stop_halts_playback():
    seen = []
    eng = engine.PlaybackEngine(on_event=lambda e: seen.append(e.action))
    eng.load([KeyEvent(1.0, "down", "t", "t", 60, False)], duration=2.0)
    eng.play(speed=1.0)
    eng.stop()
    assert eng.is_playing is False
    assert seen == []  # nothing fired before the stop


def test_engine_state_reports_duration():
    eng = engine.PlaybackEngine()
    eng.load(_events(), duration=0.35)
    state = eng.state()
    assert state.duration == 0.35
    assert state.playing is False
