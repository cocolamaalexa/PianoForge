"""Memory footprint: lazy heavy imports, slotted data models, buffer release.

The app idled at ~800 MB because heavy ML/audio libraries loaded with the
UI and dense scores kept every intermediate buffer alive. These tests pin
the three fixes: heavy transcription libraries stay out of RAM until an
audio import really needs them, the per-note/per-event dataclasses are
slotted, and switching songs drops the previous song's buffers.
"""

from __future__ import annotations

import subprocess
import sys

from pianoforge.app.piano_roll import PianoRollView
from pianoforge.app.state import AppState
from pianoforge.core import choreography, conflicts
from pianoforge.core.conflicts import Conflict
from pianoforge.core.choreography import KeyEvent
from pianoforge.core.models import Note, Score


HEAVY_MODULES = ("basic_pitch", "librosa", "scipy", "soundfile", "numba",
                 "tensorflow", "onnx", "onnxruntime")


# --------------------------------------------------------------------------
# 1. Heavy ML / audio libraries are lazy
# --------------------------------------------------------------------------
def test_ui_and_midi_startup_do_not_import_heavy_libraries():
    """Importing the window and the MIDI pipeline must stay lean.

    Runs in a fresh interpreter: once ``librosa`` is in ``sys.modules`` it
    stays there, so a clean process is the only honest measurement.
    """
    code = (
        "import sys\n"
        "import pianoforge.app.main_window\n"
        "import pianoforge.core.midi_io\n"
        "import pianoforge.core.audio_io\n"
        "heavy = sorted({m.split('.')[0] for m in sys.modules\n"
        "               if m.split('.')[0] in "
        f"{HEAVY_MODULES!r}}})\n"
        "assert not heavy, f'eagerly imported: {heavy}'\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert "eagerly imported" not in proc.stdout


def test_audio_transcription_entry_points_lazy_import():
    """The heavy imports sit inside the functions that use them."""
    import inspect

    import pianoforge.core.audio_io as audio_io

    source = inspect.getsource(audio_io)
    for module in ("basic_pitch", "librosa", "soundfile", "scipy", "numba"):
        # No module-level import: every occurrence must be indented (a lazy
        # import inside a function body).
        for line in source.splitlines():
            if module in line and "import" in line:
                assert line.lstrip() != line, (
                    f"{module} is imported at module level: {line.strip()}"
                )


# --------------------------------------------------------------------------
# 2. High-volume data models are slotted
# --------------------------------------------------------------------------
def test_note_keyevent_conflict_are_slotted():
    """Tens of thousands of instances must not carry a per-object dict."""
    note = Note(pitch=60, start=0.0, duration=1.0)
    event = choreography.KeyEvent(time=0.0, action="down", physical_key="s",
                                  display_char="s", pitch=60, shift=False)
    conflict = conflicts.Conflict(physical_key="s", kind="duplicate",
                                  first_index=0, second_index=1,
                                  first_pitch=60, second_pitch=60,
                                  overlap_start=0.0, overlap_end=1.0)
    for obj in (note, event, conflict):
        assert not hasattr(obj, "__dict__"), (
            type(obj).__name__ + " instances carry a __dict__ (no slots)"
        )
    assert Note.__slots__ and KeyEvent.__slots__ and Conflict.__slots__

def test_slotted_models_keep_their_behaviour():
    """replace/asdict/copy keep working through the slots change."""
    from dataclasses import asdict, replace

    note = Note(pitch=60, start=1.0, duration=0.5)
    assert asdict(note)["pitch"] == 60
    trimmed = replace(note, duration=0.25)
    assert trimmed.duration == 0.25 and trimmed.end == 1.25

    score = Score(title="t", notes=[note])
    copy = score.copy()
    assert copy.notes == score.notes and copy.title == "t"
    assert Score.from_dict(score.to_dict()).notes == score.notes

    event = choreography.KeyEvent(0.0, "down", "s", "s", 60, False)
    assert event.is_shift is False
    moved = choreography.KeyEvent(event.time, event.action, event.physical_key,
                                  event.display_char, event.pitch, event.shift)
    assert moved == event


# --------------------------------------------------------------------------
# 3. Switching songs releases the previous buffers
# --------------------------------------------------------------------------
def _dense_score(notes_count: int, title: str) -> Score:
    notes = [Note(pitch=40 + (i % 40), start=i * 0.01, duration=0.3)
             for i in range(notes_count)]
    return Score(title=title, notes=notes)


def test_song_switch_releases_previous_buffers(qapp, monkeypatch, tmp_path):
    """A large previous song triggers a collection; its refs are dropped."""
    state = AppState()
    state.library_root = tmp_path  # never write into the real library
    calls = []
    monkeypatch.setattr("pianoforge.app.state.gc.collect",
                        lambda: calls.append(1))

    state.load_score(_dense_score(6_000, "big"))
    assert state.original is not None and state.midi_source is None

    # Loading the next song drops the previous references before it allocates.
    state.load_score(_dense_score(10, "small"))
    assert state.original.title == "small"
    assert calls, "expected gc.collect() after switching away from >5k notes"

    # A small previous song dies by refcounting - no forced collection.
    calls.clear()
    state.load_score(_dense_score(10, "tiny"))
    state.load_score(_dense_score(10, "tiny2"))
    assert not calls


def test_piano_roll_releases_caches_on_song_change(qapp, tmp_path):
    """The pixmap layers and the note index die before the next song paints."""
    state = AppState()
    state.library_root = tmp_path  # never write into the real library
    roll = PianoRollView(state)
    state.load_score(_dense_score(500, "cached"))
    # Force the caches to build.
    roll.canvas._ordered_index()
    roll.canvas._sync_viewport()
    canvas = roll.canvas
    assert canvas._cache is not None or canvas._rows is not None \
        or canvas._index_cache is not None

    canvas.release_caches()
    assert canvas._cache is None and canvas._rows is None
    assert canvas._span_cache is None and canvas._index_cache is None

    # The signal path releases them too, before the new song renders.
    state.load_score(_dense_score(500, "next"))
    assert canvas._index_cache is None
