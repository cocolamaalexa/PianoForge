"""The piano roll blits a cached QPixmap: a frame never redraws the notes."""

import time

from PySide6.QtWidgets import QApplication

from pianoforge.app.piano_roll import PianoRoll, PianoRollView
from pianoforge.app.state import AppState
from pianoforge.core.models import Note, Score


def _view(notes, width=900, height=400):
    state = AppState()
    state.score = Score(notes=notes)
    view = PianoRollView(state)
    view.resize(width, height)
    view.show()
    QApplication.processEvents()  # settle the layout (scrollbar etc.)
    view.canvas.grab()            # the first paint builds both layers
    return state, view


def _dense(count: int = 4_000) -> list[Note]:
    return [Note(pitch=36 + i % 48, start=i * 0.02, duration=0.3, velocity=90)
            for i in range(count)]


def _stack() -> list[Note]:
    """500 notes: 25 pitches, 10 identical onsets on the very same pixels."""
    notes = []
    for i in range(10):
        for k in range(50):
            notes.append(Note(pitch=36 + k % 25, start=float(k // 25),
                              duration=0.2, velocity=90))
    return notes


class TestPlayheadReusesTheCache:
    def test_playhead_updates_do_not_rebuild_the_pixmap(self, qapp):
        state, view = _view(_dense())
        roll = view.canvas
        cache = roll._cache
        assert cache is not None and not cache.isNull()
        rebuilds = []
        original = roll._paint_notes

        def counting(painter, span):
            rebuilds.append(span)
            return original(painter, span)

        roll._paint_notes = counting
        try:
            for tick in range(60):
                roll.set_position(tick * 0.03, force=True)
                qapp.processEvents()
                roll.grab()  # a real paintEvent for every tick
        finally:
            del roll._paint_notes
        # Same pixmap object, and not one note was redrawn.
        assert roll._cache is cache
        assert rebuilds == []

    def test_a_frame_costs_a_blit_not_a_redraw(self, qapp):
        _state, view = _view(_dense(8_000))
        roll = view.canvas
        roll.grab()  # warm up
        # The budget is relative, not absolute: a machine under load slows
        # blits and rebuilds by the same factor, so "a blit is a fraction of
        # a rebuild" stays meaningful where a fixed millisecond figure does
        # not (a rebuild of this layer is ~10 ms on an idle machine).
        roll._invalidate()
        t0 = time.perf_counter()
        roll.grab()  # a full layer rebuild
        rebuild = time.perf_counter() - t0
        started = time.perf_counter()
        for tick in range(40):
            roll.set_position(tick * 0.03, force=True)
            qapp.processEvents()
            roll.grab()
        per_frame = (time.perf_counter() - started) / 40
        assert per_frame < rebuild * 0.6, (
            f"frame took {per_frame * 1000:.1f} ms, "
            f"a rebuild {rebuild * 1000:.1f} ms"
        )

    def test_selection_rebuilds_only_the_note_layer(self, qapp):
        state, view = _view(_dense())
        roll = view.canvas
        rows = roll._rows
        assert rows is not None
        state.select(3)
        roll.grab()
        assert roll._rows is rows       # the backdrop is not re-rendered
        assert roll._cache is not None   # the note layer was rebuilt once


class TestCacheInvalidation:
    def test_rebuilt_when_the_score_changes(self, qapp):
        state, view = _view(_dense(200))
        roll = view.canvas
        first = roll._cache
        state.score = Score(notes=_dense(400))
        roll.grab()
        assert roll._cache is not first
        assert roll._cache.width() == roll.width()

    def test_rebuilt_on_resize_and_zoom(self, qapp):
        _state, view = _view(_dense())
        roll = view.canvas
        first = roll._cache
        roll.set_zoom(1.5)
        roll.grab()
        assert roll._cache is not first
        before_resize = roll._cache
        roll.setFixedHeight(520)
        qapp.processEvents()
        roll.grab()
        assert roll._cache is not before_resize
        assert roll._cache.height() == roll.height()

    def test_following_the_playhead_does_not_rerender_the_notes(self, qapp):
        # The view scrolls a pixel at a time while the playhead follows the
        # score; the cached page must survive that, or every tick re-renders
        # a dense song (this is what made playback stall).
        state = AppState()
        state.score = Score(notes=[Note(pitch=36 + i % 48, start=i * 0.02,
                                        duration=0.3) for i in range(6_000)])
        view = PianoRollView(state)
        view.resize(900, 400)
        view.show()
        qapp.processEvents()
        roll = view.canvas
        roll.grab()
        renders = []
        original = roll._paint_notes

        def counting(painter, span):
            renders.append(span)
            return original(painter, span)

        roll._paint_notes = counting
        try:
            for tick in range(40):
                roll.set_position(4.0 + tick * 0.05, force=True)
                qapp.processEvents()
                roll.grab()
        finally:
            del roll._paint_notes
        assert view.horizontalScrollBar().value() > 0     # it really scrolled
        # Only the first tick, which places the page, may render; 40 scrolled
        # pixels used to render 40 times.
        assert len(renders) <= 1, f"re-rendered {len(renders)}x while following"

    def test_the_page_only_moves_once_the_playhead_leaves_it(self, qapp):
        state = AppState()
        state.score = Score(notes=[Note(pitch=60, start=i * 0.5, duration=0.4)
                                   for i in range(600)])
        view = PianoRollView(state)
        view.resize(900, 400)
        view.show()
        qapp.processEvents()
        roll = view.canvas
        roll.grab()
        bar = view.horizontalScrollBar()
        page = roll._page_span()
        # A small scroll stays inside the page's margin: same slice.
        bar.setValue(bar.value() + 5)
        qapp.processEvents()
        assert roll._page_span() == page
        # Scrolling past the margin has to bring a new page in.
        bar.setValue(bar.value() + 2_000)
        qapp.processEvents()
        assert roll._page_span() != page

    def test_rebuilt_when_the_viewport_scrolls(self, qapp):
        state = AppState()
        state.score = Score(notes=[Note(pitch=60, start=i * 0.5, duration=0.4)
                                   for i in range(400)])
        view = PianoRollView(state)
        view.resize(900, 400)
        view.show()
        qapp.processEvents()
        roll = view.canvas
        roll.grab()
        first = roll._cache
        view.horizontalScrollBar().setValue(20_000)
        qapp.processEvents()
        roll.grab()
        assert roll._viewport_span() == (20_000, 20_880)
        assert roll._cache is not first


class TestOverdrawCull:
    def test_dense_stack_draws_one_note_per_pixel(self, qapp):
        notes = _stack()
        _state, view = _view(notes)
        roll = view.canvas
        visible = roll._visible_notes(*roll._viewport_span())
        drawn = roll._cell_cull(visible, roll._spp, None, set())
        # 10 notes share the pixels of each pitch: 500 -> 50 rectangles.
        assert len(visible) == 500
        assert len(drawn) == 50
        rects = [(roll._time_to_x(n.start), roll._time_to_x(n.end), n.pitch)
                 for n in drawn]
        assert len(set(rects)) == len(rects)  # no rectangle drawn twice

    def test_notes_differing_only_in_length_are_all_drawn(self, qapp):
        # Notes stacked on one onset but of different lengths must all keep
        # their tail and their end outline: culling them would change the
        # picture (they are not identical rectangles).
        notes = [Note(pitch=60, start=1.0, duration=d)
                 for d in (0.1, 0.2, 0.3, 0.5, 0.9)]
        _state, view = _view(notes)
        roll = view.canvas
        visible = roll._visible_notes(*roll._viewport_span())
        drawn = roll._cell_cull(visible, roll._spp, None, set())
        assert len(drawn) == len(visible) == 5

    def test_highlighted_notes_are_never_culled(self, qapp):
        state, view = _view(_stack())
        roll = view.canvas
        visible = roll._visible_notes(*roll._viewport_span())
        target = visible[0]
        state.select(state.score.notes.index(target))
        drawn = roll._cell_cull(visible, roll._spp, target, set())
        assert target in drawn
        # Outlined (conflicting) notes are never culled, so every one of
        # them survives while the rest is still thinned down.
        clashes = roll._cell_cull(visible, roll._spp, None, {target.pitch})
        kept = [n for n in clashes if n.pitch == target.pitch]
        assert len(kept) == len([n for n in visible if n.pitch == target.pitch])
        assert len(clashes) < len(visible)

    def test_every_note_stays_in_the_score(self, qapp):
        state, view = _view(_dense(2_000))
        roll = view.canvas
        score_before = state.score
        before = list(state.score.notes)
        for tick in range(10):
            roll.set_position(tick * 0.05, force=True)
            qapp.processEvents()
            roll.grab()
        roll.set_zoom(2.0)
        roll.grab()
        after = list(state.score.notes)
        assert state.score is score_before
        assert after == before                    # identical, same order
        assert all(a is b for a, b in zip(after, before))

    def test_culling_never_changes_playback(self, qapp):
        # The cull only decides what is drawn: the event stream is the same
        # whether or not the layer is built.
        from pianoforge.core import choreography

        state, view = _view(_stack())
        events = choreography.build_events(state.score)
        view.canvas.set_zoom(1.5)
        view.canvas.grab()
        assert choreography.build_events(state.score) == events
        assert len(state.score.notes) == 500
        assert len([e for e in events if e.action == "down"]) <= 500


class TestTrimMarkersSurviveEdits:
    def _roll(self, start=5.0, end=25.0):
        notes = [Note(pitch=60 + i % 24, start=i * 0.25, duration=0.9)
                 for i in range(200)]
        state, view = _view(notes)
        assert view.canvas.trim_bounds() == (0.0, state.score.duration)
        return state, view, start, end

    def test_a_marker_set_on_load_is_kept(self, qapp):
        state, view, start, end = self._roll()
        roll = view.canvas
        roll.set_trim_bounds(start=start, end=end)
        notes = list(state.score.notes)
        state.replace_notes(notes[:100])          # any edit emits scoreChanged
        assert roll.trim_bounds() == (start, end)  # not snapped back to 0..end

    def test_an_announced_reset_snaps_to_the_new_song(self, qapp):
        state, view, start, end = self._roll()
        roll = view.canvas
        roll.set_trim_bounds(start=start, end=end)
        # What an import / trim does on scoreChanged, in signal order.
        state.score = Score(notes=state.score.notes[:50])  # a shorter song
        roll.apply_pending_trim_reset()
        assert roll.trim_bounds() == (0.0, state.score.duration)

    def test_trim_action_resets_its_own_handles(self, qapp):
        state, view, start, end = self._roll()
        roll = view.canvas
        roll.set_trim_bounds(start=start, end=end)
        state.trim_song(2.0, 10.0)
        roll.apply_pending_trim_reset()            # what _apply_trim does
        assert roll.trim_bounds() == (0.0, state.score.duration)
