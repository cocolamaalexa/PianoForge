"""A dense Black-MIDI song must load, resolve and choreograph without hanging.

``Rush E`` (19 232 notes, exported from a heap-sort MIDI writer, so most keys
carry two or three overlapping takes at the same instant) used to freeze the
window forever when it was clicked: ``conflicts.auto_resolve`` merged one
duplicate conflict, re-detected the whole score, and repeated that thousands of
times. These tests pin the fix: no note is thrown away to make it fast, and
reopening a song reuses the fitted score saved beside it.
"""

import time

import pytest

from pianoforge.app.state import AppState
from pianoforge.core import choreography, conflicts, library, range_fit
from pianoforge.core.models import Note, Score

#: The pattern that froze: several voices on the same key, all struck together,
#: plus a dense chromatic wall so every physical key also collides with its
#: own sharp.
_PITCHES = (36, 41, 43, 48, 50, 55, 60, 64, 67, 69, 72, 76, 79, 84, 88)


def _black_midi_notes(count: int = 105_000) -> list[Note]:
    """``count`` notes of stacked takes and dense clusters, all at unique ms.

    Onsets land on a 20 ms grid with a per-voice offset of one millisecond, so
    no two notes are exact duplicates (the range fit's safe dedupe may keep
    every one of them) while most keys still carry overlapping takes.
    """
    notes: list[Note] = []
    round_ = 0
    while len(notes) < count:
        base = round_ * 0.02
        for voice, pitch in enumerate(_PITCHES):
            notes.append(Note(pitch=pitch, start=base + voice * 0.001,
                              duration=0.05 + 0.03 * (voice % 3),
                              velocity=90))
            if voice % 5 == 0:
                notes.append(Note(pitch=pitch, start=base + voice * 0.001 + 0.0045,
                                  duration=0.06 + 0.02 * (voice % 2),
                                  velocity=70))
        round_ += 1
    return notes[:count]


def _library_song(root, notes: list[Note], title: str = "Rush E"):
    """Write a library entry the way an import does, and return its folder."""
    folder = root / f"20260101-000000_{library.slugify(title)}"
    folder.mkdir(parents=True)
    score = Score(title=title, notes=notes, source_kind="midi")
    library.save_score(folder, score)
    library.save_original(folder, score)
    return folder


@pytest.fixture(autouse=True)
def _isolated_library(tmp_path, monkeypatch):
    monkeypatch.setenv("PIANOFORGE_LIBRARY", str(tmp_path))
    return tmp_path


def test_stacked_takes_resolve_without_dropping_notes():
    """The exact loop that froze: resolving duplicate key strikes."""
    notes = _black_midi_notes(12_000)
    score = Score(notes=notes)
    started = time.perf_counter()
    resolved, log = conflicts.auto_resolve(score)
    elapsed = time.perf_counter() - started
    assert elapsed < 10.0, f"auto_resolve took {elapsed:.1f} s"
    # Resolving a key that cannot hold two notes never deletes a note.
    assert len(resolved.notes) == len(notes)
    assert sorted(n.pitch for n in resolved.notes) == sorted(n.pitch for n in notes)
    assert log


def test_a_stacked_key_is_left_playable():
    """Two takes of one key must still be two presses, not one lost note."""
    score = Score(notes=[
        Note(pitch=72, start=0.0, duration=0.5),
        Note(pitch=72, start=0.0, duration=0.25),
    ])
    resolved, _ = conflicts.auto_resolve(score)
    assert len(resolved.notes) == 2
    assert conflicts.detect_conflicts(resolved) == []
    first, second = sorted(resolved.notes, key=lambda n: n.start)
    assert second.start >= first.end


def test_opening_a_massive_song_keeps_every_note(_isolated_library):
    """105 000 notes: the window froze forever before; now it just loads."""
    notes = _black_midi_notes(105_000)
    folder = _library_song(_isolated_library, notes)

    state = AppState()
    started = time.perf_counter()
    state.load_from_library(folder)
    cold = time.perf_counter() - started

    assert cold < 20.0, f"opening the song took {cold:.1f} s"
    assert len(state.original.notes) == len(notes)
    assert len(state.score.notes) == len(notes)
    assert len(state.events) > 2 * len(notes) - 1  # a down and an up per note
    assert state.conflicts == []


def test_reopening_uses_the_cached_fit_and_stays_interactive(_isolated_library):
    """Clicking the song again must not re-run the fit on the Qt main thread."""
    notes = _black_midi_notes(20_000)  # Rush E's own size
    folder = _library_song(_isolated_library, notes)
    first = AppState()
    first.load_from_library(folder)

    calls: list[int] = []
    real = range_fit.fit_to_profile

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    range_fit.fit_to_profile = counting
    try:
        state = AppState()
        started = time.perf_counter()
        state.load_from_library(folder)
        elapsed = time.perf_counter() - started
    finally:
        range_fit.fit_to_profile = real

    assert calls == [], "reopening a song must reuse its cached fitted score"
    # The budget is a smoke check, not the real guard - a machine under load
    # (a game running, memory pressure) can stretch even a cache hit past
    # 1 s, while a full refit of this score takes several seconds. The
    # ``calls == []`` assertion above is what actually pins the cache.
    assert elapsed < 2.0, f"reopening took {elapsed * 1000:.0f} ms"
    assert len(state.score.notes) == len(first.score.notes)
    assert [(n.pitch, n.start) for n in state.score.notes] == [
        (n.pitch, n.start) for n in first.score.notes]


def test_a_changed_setting_refits_instead_of_using_a_stale_cache(_isolated_library):
    folder = _library_song(_isolated_library, _black_midi_notes(2_000))
    first = AppState()
    first.load_from_library(folder)
    assert first.score.notes

    calls: list[int] = []
    real = range_fit.fit_to_profile

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    range_fit.fit_to_profile = counting
    try:
        state = AppState()
        state.settings.fit_revoice = not state.settings.fit_revoice
        state.load_from_library(folder)
    finally:
        range_fit.fit_to_profile = real
    assert calls, "a changed fit setting must not reuse the old fitted score"


def test_build_events_on_a_massive_score_is_quick():
    notes = _black_midi_notes(105_000)
    score = Score(notes=notes)
    started = time.perf_counter()
    events = choreography.build_events(score)
    elapsed = time.perf_counter() - started
    assert elapsed < 10.0, f"build_events took {elapsed:.1f} s"
    assert len(events) >= 2 * len(notes) - 1
    # Building the event stream never edits the score itself.
    assert len(score.notes) == len(notes)
