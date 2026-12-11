"""Tests for the main-view trim bar and piano-roll visual trim markers."""

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMainWindow

from pianoforge.app.inspector import Inspector
from pianoforge.app.main_window import MainWindow
from pianoforge.app.state import AppState
from pianoforge.app.widgets import TrimBar
from pianoforge.core.models import Note, Score


def _make_score() -> Score:
    return Score(notes=[
        Note(pitch=60, start=1.0, duration=1.0),
        Note(pitch=62, start=3.0, duration=1.0),
        Note(pitch=64, start=5.0, duration=1.0),
    ])


def test_trim_bar_initial_state(qapp):
    state = AppState()
    state.load_score(_make_score(), persist=False)

    bar = TrimBar(state)
    bar.show()
    qapp.processEvents()

    # Initially shows full song duration
    assert bar.start_spin.value() == 0.0
    assert bar.end_spin.value() == pytest.approx(6.0, abs=0.1)
    assert bar.start_spin.isEnabled()
    assert bar.end_spin.isEnabled()
    assert bar.auto_btn.isEnabled()
    assert bar.apply_btn.isEnabled()
    assert not bar.undo_btn.isEnabled()  # no trim history yet


def test_trim_bar_applies_trim_and_resets(qapp):
    state = AppState()
    state.load_score(_make_score(), persist=False)

    bar = TrimBar(state)
    bar.show()
    qapp.processEvents()

    # Set trim bounds
    bar.start_spin.setValue(2.0)
    bar.end_spin.setValue(4.0)
    qapp.processEvents()

    # Apply trim via state directly (simulating main window action)
    state.trim_song(2.0, 4.0)
    qapp.processEvents()

    # Trim bar should reset to new full duration (which is now 2.0s: 4-2)
    assert bar.start_spin.value() == 0.0
    assert bar.end_spin.value() == pytest.approx(2.0, abs=0.1)
    assert state.can_undo_trim


def test_trim_bar_undo_resets(qapp):
    state = AppState()
    state.load_score(_make_score(), persist=False)

    bar = TrimBar(state)
    bar.show()
    qapp.processEvents()

    # Apply a trim
    state.trim_song(2.0, 4.0)
    qapp.processEvents()

    assert bar.undo_btn.isEnabled()

    # Undo
    state.undo_trim()
    qapp.processEvents()

    # Should reset to full original duration
    assert bar.start_spin.value() == 0.0
    assert bar.end_spin.value() == pytest.approx(6.0, abs=0.1)
    assert not state.can_undo_trim


def _trim_window(qapp):
    """A MainWindow with only the trim-related parts built and wired.

    The full ``__init__`` starts the synth and the global hotkey tap, which the
    trim sync does not need.
    """
    win = MainWindow.__new__(MainWindow)
    QMainWindow.__init__(win)
    win.state = AppState()
    win._build_center()
    win.inspector = Inspector(win.state)
    win._wire_trim()
    win.state.load_score(_make_score(), persist=False)
    win.resize(900, 700)
    win._glass = False
    win.show()
    qapp.processEvents()
    return win


def _bounds(win):
    """(trim bar, piano-roll markers, inspector) as (start, end) pairs."""
    bar = win.trim_bar
    insp = win.inspector
    return (
        (bar.start_spin.value(), bar.end_spin.value()),
        win.piano_roll.canvas.trim_bounds(),
        (insp.trim_start.value(), insp.trim_end.value()),
    )


def test_markers_start_at_the_song_edges_and_are_draggable(qapp):
    win = _trim_window(qapp)
    roll = win.piano_roll.canvas
    assert _bounds(win) == ((0.0, 6.0), (0.0, 6.0), (0.0, 6.0))

    # The start handle at 0 s is grabbable; dragging it moves every control.
    QTest.mousePress(roll, Qt.LeftButton, Qt.NoModifier,
                     QPoint(int(roll._time_to_x(0.0)) + 3, 4))
    QTest.mouseMove(roll, QPoint(int(roll._time_to_x(2.5)), 4))
    QTest.mouseRelease(roll, Qt.LeftButton, Qt.NoModifier,
                       QPoint(int(roll._time_to_x(2.5)), 4))
    qapp.processEvents()

    (bar_start, _), (roll_start, roll_end), (insp_start, _) = _bounds(win)
    assert bar_start == pytest.approx(2.5, abs=0.01)
    assert roll_start == pytest.approx(2.5, abs=0.01)
    assert insp_start == pytest.approx(2.5, abs=0.01)
    assert roll_end == 6.0
    assert win.state.score.duration == 6.0  # dragging only marks; nothing applied
    win.close()


def test_end_marker_drag_cannot_cross_the_start(qapp):
    win = _trim_window(qapp)
    roll = win.piano_roll.canvas
    win.trim_bar.start_spin.setValue(3.0)
    QTest.mousePress(roll, Qt.LeftButton, Qt.NoModifier,
                     QPoint(int(roll._time_to_x(6.0)) - 3, 4))
    QTest.mouseMove(roll, QPoint(int(roll._time_to_x(1.0)), 4))
    qapp.processEvents()
    start, end = roll.trim_bounds()
    assert start == 3.0
    assert end == pytest.approx(3.01, abs=0.001)
    assert win.trim_bar.end_spin.value() == pytest.approx(3.01, abs=0.001)
    win.close()


def test_trim_bar_and_inspector_edits_move_the_markers(qapp):
    win = _trim_window(qapp)
    win.trim_bar.start_spin.setValue(1.5)
    win.trim_bar.end_spin.setValue(4.5)
    qapp.processEvents()
    assert _bounds(win) == ((1.5, 4.5), (1.5, 4.5), (1.5, 4.5))

    win.inspector.trim_start.setValue(2.0)
    win.inspector.trim_end.setValue(5.0)
    qapp.processEvents()
    assert _bounds(win) == ((2.0, 5.0), (2.0, 5.0), (2.0, 5.0))
    win.close()


def test_apply_and_undo_buttons_trim_and_restore(qapp):
    win = _trim_window(qapp)
    bar = win.trim_bar
    bar.start_spin.setValue(2.0)
    bar.end_spin.setValue(4.0)

    QTest.mouseClick(bar.apply_btn, Qt.LeftButton)
    qapp.processEvents()
    assert win.state.score.duration == pytest.approx(2.0)
    assert [n.start for n in win.state.score.notes] == [pytest.approx(1.0)]
    # Every control now shows the whole (shorter) song.
    assert _bounds(win) == ((0.0, 2.0), (0.0, 2.0), (0.0, 2.0))
    assert bar.undo_btn.isEnabled()
    assert win.inspector.undo_trim_btn.isEnabled()

    QTest.mouseClick(bar.undo_btn, Qt.LeftButton)
    qapp.processEvents()
    assert win.state.score.duration == pytest.approx(6.0)
    assert _bounds(win) == ((0.0, 6.0), (0.0, 6.0), (0.0, 6.0))
    assert not bar.undo_btn.isEnabled()
    assert not win.inspector.undo_trim_btn.isEnabled()
    win.close()


def test_auto_trim_button_removes_the_silent_lead_in(qapp):
    win = _trim_window(qapp)
    QTest.mouseClick(win.trim_bar.auto_btn, Qt.LeftButton)
    qapp.processEvents()
    assert win.state.can_undo_trim
    assert win.state.score.notes[0].start < 1.0  # the 1 s lead-in is gone
    assert win.trim_bar.undo_btn.isEnabled()
    win.close()


def test_inspector_trim_updates_the_trim_bar(qapp):
    win = _trim_window(qapp)
    win.inspector.trim_start.setValue(2.0)
    win.inspector.trim_end.setValue(4.0)
    QTest.mouseClick(win.inspector.apply_trim_btn, Qt.LeftButton)
    qapp.processEvents()
    assert win.state.score.duration == pytest.approx(2.0)
    assert _bounds(win) == ((0.0, 2.0), (0.0, 2.0), (0.0, 2.0))
    assert win.trim_bar.undo_btn.isEnabled()
    win.close()
