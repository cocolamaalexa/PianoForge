"""The piano roll only draws the notes its viewport can show."""

import time

from pianoforge.app.piano_roll import PianoRoll, PianoRollView
from pianoforge.app.state import AppState
from pianoforge.core.models import Note, Score


def _heavy_state(count: int = 20_000) -> AppState:
    state = AppState()
    notes = [Note(pitch=36 + i % 48, start=i * 0.02, duration=0.3, velocity=90)
             for i in range(count)]
    state.score = Score(notes=notes)
    return state


class TestViewportCulling:
    def test_visible_notes_is_a_subset_of_the_viewport(self, qapp):
        state = _heavy_state()
        view = PianoRollView(state)
        view.resize(900, 400)
        view.show()
        qapp.processEvents()
        roll = view.canvas
        left, right = roll._viewport_span()
        assert right - left == 880  # the window, not the 32008 px canvas
        visible = roll._visible_notes(left, right)
        assert 0 < len(visible) < len(state.score.notes) * 0.1
        for note in visible:
            # every drawn note can actually reach the painted span
            assert roll._time_to_x(note.start) <= right
            assert roll._time_to_x(note.end) >= left

    def test_zooming_in_shrinks_the_drawn_set(self, qapp):
        state = _heavy_state()
        view = PianoRollView(state)
        view.resize(900, 400)
        view.show()
        qapp.processEvents()
        roll = view.canvas
        wide = len(roll._visible_notes(*roll._viewport_span()))
        roll._spp = 400.0
        narrow = len(roll._visible_notes(*roll._viewport_span()))
        assert narrow < wide

    def test_query_cost_does_not_track_the_score_size(self, qapp):
        state = _heavy_state()
        view = PianoRollView(state)
        view.resize(900, 400)
        view.show()
        qapp.processEvents()
        roll = view.canvas
        span = roll._viewport_span()
        roll._visible_notes(*span)  # build the index once
        started = time.perf_counter()
        for _ in range(500):
            roll._visible_notes(*span)
        elapsed = (time.perf_counter() - started) / 500
        assert elapsed < 0.002, f"viewport query took {elapsed * 1000:.2f} ms"

    def test_index_rebuilds_when_the_notes_change(self, qapp):
        state = _heavy_state()
        roll = PianoRoll(state)
        first = roll._note_lookup()
        state.score = Score(notes=state.score.notes[:10])
        second = roll._note_lookup()
        assert len(second[0]) == 10
        assert second[0] is not first[0]

    def test_hit_test_finds_the_note_under_the_cursor(self, qapp):
        state = AppState()
        state.score = Score(notes=[
            Note(pitch=60, start=1.0, duration=0.5),
            Note(pitch=64, start=3.0, duration=0.5),
        ])
        roll = PianoRoll(state)
        roll.setFixedWidth(2000)
        roll.resize(2000, 400)
        note_rect = roll._time_to_x(3.0), roll._pitch_to_y(64)
        pos = roll.rect().center()
        pos.setX(int(note_rect[0]) + 2)
        pos.setY(int(note_rect[1]) + 2)
        assert roll._note_at(pos) == 1
        far = roll.rect().center()
        assert roll._note_at(far) is None


class TestScrollRepaintsTheViewport:
    def test_scrolling_moves_the_painted_slice(self, qapp):
        state = AppState()
        state.score = Score(notes=[Note(pitch=60, start=i * 0.5, duration=0.4)
                                   for i in range(400)])
        view = PianoRollView(state)
        view.resize(900, 400)
        view.show()
        qapp.processEvents()
        canvas = view.canvas
        assert canvas._viewport_span() == (0, 880)
        view.horizontalScrollBar().setValue(20_000)
        qapp.processEvents()
        assert canvas._viewport_span() == (20_000, 20_880)
        canvas.grab()  # forces a paintEvent, which rebuilds the cache
        assert canvas._cache is not None
        # The layer covers the cached page around the viewport, not the whole
        # (tens of thousands of pixels wide) canvas: a full-width pixmap would
        # cost hundreds of megabytes on a long song.
        page_left, page_right = canvas._page_of
        assert canvas._cache.width() == page_right - page_left
        assert page_left <= 20_000 and 20_880 <= page_right
        assert canvas._cache.width() < canvas.width()
