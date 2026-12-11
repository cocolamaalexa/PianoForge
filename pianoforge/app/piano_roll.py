"""Editable piano-roll timeline.

Notes are drawn on a time (x) / pitch (y) canvas. Drag the body to move,
drag the right edge to resize, press Delete to remove, and ``Cmd+D`` to
duplicate. Every edit is pushed back through :class:`AppState.replace_notes`.
"""

from __future__ import annotations

import bisect

from PySide6.QtCore import QRect, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QScrollArea, QWidget

from ..core import keymap
from ..core.models import Note
from .state import AppState

_ROWS = keymap.MAX_PITCH - keymap.MIN_PITCH + 1

_WHITE_ROW = QColor("#1b1b21")
_BLACK_ROW = QColor("#121216")
_ROW_EDGE = QColor("#0c0c0f")
_GRID = QColor("#2a2a31")
_BAR = QColor("#3c3c46")
_NOTE = QColor("#0a84ff")
_NOTE_SEL = QColor("#ffd60a")
_NOTE_BLACK = QColor("#7d5cff")
_CONFLICT = QColor("#ff453a")
_PLAYHEAD = QColor("#30d158")
_TRIM_START = QColor("#ff9f0a")   # orange marker for trim start
_TRIM_END = QColor("#0a84ff")     # blue marker for trim end
_TRIM_SHADE = QColor(0, 0, 0, 120)  # shaded excluded region
_TRIM_HANDLE = QColor("#ffffff")

_HANDLE = 6  # px grab zone for the resize handle
_TRIM_HANDLE_W = 12  # width of the draggable trim handle at top of ruler

#: The note layer is cached for one column page of the score - several
#: viewports wide - and is only rebuilt when playback scrolls past the page
#: (see ``PianoRoll._page_span``). Re-rendering on every scrolled pixel is
#: what made following the playhead on a dense song stall.
#: A cache page is the viewport plus this much on each side (the playhead
#: scrolling through a page costs nothing) but never wider than the score.
_PAGE = 480


class PianoRoll(QWidget):
    """A horizontally scrolling, zoomable note canvas.

    Painting is layered so a frame never redraws the notes:

    - ``_rows``   an offscreen backdrop for the current viewport: keyboard
                  rows, the second grid and the bar lines;
    - ``_cache``  ``_rows`` + every visible note - the note layer;
    - overlay     selection, conflict outlines, trim, playhead, all drawn
                  straight onto the widget on every frame.

    A layer is rebuilt only when the score, the widget size, the zoom or the
    scroll position change; a playhead tick or a scrub just blits ``_cache``.
    The cache changes what is *drawn*, never what is *played* or exported:
    ``Score.notes`` is never modified (see ``_cell_cull``).
    """

    editRequested = Signal()   # emitted after any mutation (for dirty state)
    positionChanged = Signal(float)  # playhead moved (seconds)
    trimStartChanged = Signal(float)   # trim start moved (seconds)
    trimEndChanged = Signal(float)     # trim end moved (seconds)


    def __init__(self, state: AppState, parent=None) -> None:
        super().__init__(parent)
        self.state = state
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumHeight(220)
        self._spp = 160.0          # pixels per second (zoom)
        self._drag: dict | None = None
        self._position = 0.0
        # Offscreen layers for the current viewport (never the whole score).
        self._rows: QPixmap | None = None     # rows + grid, no notes
        self._rows_key: tuple | None = None   # (zoom, height, viewport, width)
        self._cache: QPixmap | None = None    # rows + the visible notes
        self._cache_key: tuple | None = None  # (notes, rows built for, span)
        self._viewport: tuple[int, int] | None = None  # (left, right) on screen
        # The column page the layers were rendered for (see ``_page_span``)
        # and the viewport its margin is centred on (see ``_anchor_span``).
        self._page_of: tuple[int, int] | None = None
        self._anchor: tuple[int, int] | None = None
        # Notes in the current viewport, start-sorted, with their onsets, ends
        # and the longest duration. Rebuilt when the score / zoom / viewport
        # change - not on every paint.
        self._span_cache: tuple[object, int, float, tuple, list[Note],
                                list[float], list[float], float] | None = None
        # The same index for the whole score, valid as long as the notes are
        # the same list (it is what the cache's pages are cut from).
        self._index_cache: tuple[object, int, list[Note], list[float],
                                 list[float], float] | None = None
        # Trim markers (None = not active / at boundary). They only move when
        # the user drags a handle or a trim control does, and when the song is
        # swapped (see apply_pending_trim_reset) - a song edit keeps them.
        self._trim_markers: tuple[float | None, float | None] = (None, None)
        score = state.score
        if score is not None and score.notes:
            self._trim_markers = (0.0, score.duration)
        self._trim_drag: str | None = None  # "start" | "end" | None
        _ = state.scoreChanged.connect(self.release_caches)
        _ = state.scoreChanged.connect(self._on_score_edited)
        _ = state.scoreChanged.connect(self._refresh_size)
        _ = state.eventsChanged.connect(self._refresh_width)
        # Colours of the cache depend on the selection and on the conflicts.
        state.selectionChanged.connect(self._invalidate_notes)
        state.conflictsChanged.connect(self._invalidate_notes)
        _ = self._refresh_size()

    # ------------------------------------------------------------- geometry
    def _row_h(self) -> float:
        return max(9.0, self.height() / _ROWS)

    def _time_to_x(self, t: float) -> float:
        return t * self._spp + 1.0

    def _x_to_time(self, x: float) -> float:
        return max(0.0, (x - 1.0) / self._spp)

    def _pitch_to_y(self, pitch: int) -> float:
        row = keymap.MAX_PITCH - pitch
        return row * self._row_h()

    def _y_to_pitch(self, y: float) -> int:
        row = int(y // self._row_h())
        pitch = keymap.MAX_PITCH - row
        return max(keymap.MIN_PITCH, min(keymap.MAX_PITCH, pitch))

    def _content_width(self) -> int:
        dur = self.state.score.duration if self.state.score else 4.0
        return max(int(dur * self._spp) + 24, self.parent().width() if self.parent() else 400)

    def _refresh_size(self) -> None:
        self.setMinimumWidth(self._content_width())
        self._sync_viewport()
        self._invalidate()

    def _refresh_width(self) -> None:
        # The key events were rebuilt: the canvas may need a new width.
        self.setMinimumWidth(self._content_width())
        _ = self.update()

    # ------------------------------------------------------------ cache state
    def release_caches(self) -> None:
        """Drop every cached layer and note index (a song is being swapped).

        The QPixmap layers live in the window server until explicitly dropped,
        and the whole-score note index holds start-sorted copies of tens of
        thousands of notes; both must go *before* the next song renders, not
        lazily at the first repaint after it.
        """
        self._rows = None
        self._rows_key = None
        self._cache = None
        self._cache_key = None
        self._span_cache = None
        self._index_cache = None
        self._page_of = None
        self._anchor = None
        _ = self.update()

    def _invalidate(self) -> None:
        # A new score, a resize or a zoom: start the page fresh at the viewport.
        self._anchor = None
        """Drop both layers; the next paint rebuilds them (one paint event)."""
        self._cache = None
        self._cache_key = None
        self._rows = None
        self._rows_key = None
        _ = self.update()

    def _invalidate_notes(self) -> None:
        # The notes (or their selection / conflicts) changed: only the note
        # layer is stale, the row backdrop is still valid.
        self._cache = None
        self._cache_key = None
        _ = self.update()

    def _sync_viewport(self) -> bool:
        """Re-render the layers only when the viewport leaves the cached page.

        Returns True when they are rebuilt. Playback scrolls a pixel at a
        time, so this keeps a playhead tick to a pixmap blit; a stale cache is
        still repaired on the next paint, never on every paint.
        """
        viewport = self._viewport_span()
        page = self._page_span()
        self._viewport = viewport
        if page == self._page_of:
            return False
        self._page_of = page
        self._invalidate()
        return True

    def _page_span(self) -> tuple[int, int]:
        """The columns the layers are cached for: the viewport plus a margin.

        Playback scrolls the roll a pixel at a time; while the viewport stays
        on its page it is only blitted, so the notes are rendered once every
        few screen widths instead of once per scrolled pixel.
        """
        left, right = self._anchor_span()
        first = max(0, left - _PAGE)
        last = min(self.width(), right + _PAGE)
        return first, last

    def _anchor_span(self) -> tuple[int, int]:
        """The viewport the page is measured from.

        While the playhead follows the score the viewport slides a pixel at a
        time; re-centring the margin on every step would move the page with it
        and re-render forever. The anchor is kept until the viewport leaves
        the margin, so the page holds still until it has to move.
        """
        viewport = self._viewport_span()
        anchor = self._anchor
        if anchor is not None and anchor[0] - _PAGE < viewport[0] and viewport[1] < anchor[1] + _PAGE:
            return anchor
        self._anchor = viewport
        return viewport

    def _viewport_span(self) -> tuple[int, int]:
        area = self.parentWidget()
        scroll = area.parentWidget() if area is not None else None
        width = self.width()
        try:
            if area is None or scroll is None:
                # Not inside the scroll view (a plain widget in tests / dialogs):
                # the widget's own width is the visible slice.
                return 0, width
            # mapTo ignores the widget's current position once it was already
            # mapped, so read the offset the scroll area actually applied.
            area_x = area.x()
            offset = -area_x if area_x < 0 else scroll.horizontalScrollBar().value()
            visible = scroll.viewport().width()
        except (AttributeError, RuntimeError):  # pragma: no cover - bare widget
            return 0, width
        left = max(0, min(offset, max(0, width - 1)))
        right = max(left, min(left + visible, width))
        return left, right

    def _geometry_key(self) -> tuple:
        # What the layers are drawn for: zoom, size and the cached columns.
        # The exact viewport is deliberately not part of it: playback scrolls
        # a pixel at a time and must only blit the page (see ``_page_span``).
        return (round(self._spp, 6), self.height(), self._page_span(),
                self.width())

    def _note_key(self) -> tuple:
        # What the note layer is drawn for: the notes (kept by identity, so an
        # in-place list is not mistaken for an edit), the selection, the
        # conflicts, and the geometry it sits on.
        score = self.state.score
        notes = score.notes if score is not None else []
        return (id(notes), len(notes), score, self.state.selected,
                len(self.state.conflicts), self._geometry_key())

    def _page_width(self) -> int:
        first, last = self._page_of or self._page_span()
        return max(1, last - first)

    def ensure_cache(self) -> QPixmap:
        """Return the note layer for the cached page, rebuilt if stale.

        The layers are page-sized, not canvas-sized: a long song is tens of
        thousands of pixels wide and a full-width pixmap per layer would cost
        hundreds of megabytes of memory for columns nobody can see.
        """
        _ = self._sync_viewport()
        page = self._page_of or self._page_span()
        width = self._page_width()
        rows = self._rows
        rows_key = self._rows_key
        if rows is None or self._rows_key != self._geometry_key():
            rows = self._render_static(width, self.height(), span=page)
            self._rows = rows
            rows_key = self._geometry_key()
            self._rows_key = rows_key
        cache = self._cache
        key = self._note_key()
        if (
            cache is None
            or cache.width() != width
            or cache.height() != self.height()
            or self._cache_key != key
            or key[5] != rows_key
        ):
            pm = QPixmap(width, max(1, self.height()))
            pm.fill(Qt.transparent)
            painter = QPainter(pm)
            painter.drawPixmap(0, 0, rows)
            # The layers are drawn in canvas coordinates; the page starts at
            # ``page[0]``.
            painter.translate(-page[0], 0)
            self._paint_notes(painter, page)
            painter.end()
            cache = pm
            self._cache_key = key
            self._cache = cache
        return cache

    # --------------------------------------------------------- note index
    def _ordered_index(self):
        """(every note in start order, onsets, ends, longest duration).

        Kept until the note list itself changes, so scrolling and playing only
        bisect it: sorting 20k notes is not something a repaint may repeat.
        """
        score = self.state.score
        if score is None or not score.notes:
            return [], [], [], 0.0
        notes = score.notes
        cached = self._index_cache
        if cached is not None and cached[0] is notes and cached[1] == len(notes):
            return cached[2], cached[3], cached[4], cached[5]
        ordered = sorted(notes, key=lambda n: n.start)
        starts = [n.start for n in ordered]
        ends = [n.start + n.duration for n in ordered]
        longest = max(ends) - starts[0] if ordered else 0.0
        self._index_cache = (notes, len(notes), ordered, starts, ends, longest)
        return ordered, starts, ends, longest

    def _note_lookup(self):
        """(notes in start order, onsets, ends, longest duration) on the page.

        The page's slice is kept until the score or the page changes, so a
        repaint only bisects the whole-score index.
        """
        ordered, starts, ends, longest = self._ordered_index()
        span = self._page_span()
        cached = self._span_cache
        if (cached is not None and cached[0] is ordered
                and cached[1] == len(ordered) and cached[2] == span):
            return ordered, starts, ends, longest
        first, last = self._span_slice(starts, ends, longest, span[0], span[1],
                                        round(self._spp, 6))
        self._span_cache = (ordered, len(ordered), span, (first, last))
        return ordered, starts, ends, longest

    def _visible_notes(self, left: float, right: float) -> list[Note]:
        # Only the notes that can overlap the [left, right] pixel span, found
        # by bisect over the start-sorted index, so a repaint never walks a
        # 20k-note Black-MIDI stack to draw the notes that are on screen.
        ordered, starts, ends, longest = self._ordered_index()
        if not ordered:
            return []
        lo, hi = self._span_slice(starts, ends, longest, left, right, self._spp)
        if hi - lo == len(ordered):
            return list(ordered)
        # ``ends`` holds absolute end times, so this only tests the pixels.
        return [ordered[i] for i in range(lo, hi)
                if ends[i] * self._spp + 1.0 >= left]

    @staticmethod
    def _span_slice(starts: list[float], ends: list[float], longest: float,
                    left: float, right: float, spp: float) -> tuple[int, int]:
        """Index range of the notes that can overlap the pixels [left, right]."""
        # A note starting before the left edge can still reach into view when
        # it is long, so walk back by the longest note in the score; a note
        # starting before the right edge without reaching it is filtered out
        # by the caller.
        lo = bisect.bisect_left(starts, (left - 1.0) / spp - longest)
        hi = bisect.bisect_right(starts, (right - 1.0) / spp)
        return lo, hi

    def _nearby_notes(self, x: float, reach: float = 4.0) -> list[Note]:
        # Notes that can be under the cursor at pixel column ``x``.
        return self._visible_notes(x - reach, x + reach)

    def set_zoom(self, factor: float) -> None:
        self._spp = max(20.0, min(900.0, self._spp * factor))
        self._refresh_size()

    def set_position(self, seconds: float, *, force: bool = False) -> None:
        # The cursor is monotonic while playing: a stray late event must never
        # kick it backwards (which read as the playhead flickering back and
        # forth). Only an explicit reset to 0 (play/stop) may move it left.
        # ``force`` is used when playback starts from an earlier position
        # (playhead/trim modes) and must jump back before the first tick.
        if not force and 0.0 < seconds < self._position:
            return
        old_x = int(self._time_to_x(self._position))
        self._position = seconds
        new_x = int(self._time_to_x(self._position))
        # Repaint only the strip the cursor moved across instead of the whole
        # (often tens-of-thousands-of-pixels-wide) canvas - a full repaint every
        # tick is what made the bar visibly flicker on long scores.
        left = min(old_x, new_x) - 3
        self.update(QRect(left, 0, max(old_x, new_x) - left + 3, self.height()))
        self.positionChanged.emit(self._position)

    def position(self) -> float:
        """Current playhead position in seconds (for playback start modes)."""
        return self._position

    # ----------------------------------------------------------- trim markers
    @property
    def _trim_start(self) -> float | None:
        return self._trim_markers[0]

    @_trim_start.setter
    def _trim_start(self, value: float | None) -> None:
        self._trim_markers = (value, self._trim_markers[1])

    @property
    def _trim_end(self) -> float | None:
        return self._trim_markers[1]

    @_trim_end.setter
    def _trim_end(self, value: float | None) -> None:
        self._trim_markers = (self._trim_markers[0], value)

    def _on_score_edited(self) -> None:
        """A song edit keeps the markers where the user put them.

        Only a song *swap* (an import, Apply trim, Undo trim) moves them, and
        those announce it themselves (see :meth:`apply_pending_trim_reset`).
        """
        self._trim_drag = None
        _ = self.update()

    # ------------------------------------------------------------ trim resets
    def apply_pending_trim_reset(self) -> None:
        """Put the markers back at the song's edges (a new, trimmed song).

        Every path that swaps the song (an import, Apply trim, Undo trim) calls
        this right after the swap: the trim bar and the Inspector reset
        themselves on the same ``scoreChanged``, so the old markers reach these
        ones in no guaranteed order, and only this decides on the new song.
        A song edit never gets here, so it keeps the user's markers.
        """
        score = self.state.score
        self._trim_markers = ((0.0, score.duration) if score is not None and score.notes
                              else (None, None))
        self._trim_drag = None
        _ = self.update()

    def set_trim_bounds(self, start: float | None = None, end: float | None = None,
                        *, emit: bool = True) -> None:
        """Update trim markers from the trim bar / inspector.

        Arguments can be passed individually or together. ``None`` means
        "don't change this marker". ``emit=False`` shows markers the controls
        already show, without reporting them as a drag.
        """
        if self.state.score is None or not self.state.score.notes:
            return
        if start is not None and self._trim_start != start:
            self._trim_start = start
            if emit:
                self.trimStartChanged.emit(start)
        if end is not None and self._trim_end != end:
            self._trim_end = end
            if emit:
                self.trimEndChanged.emit(end)
        # Markers are an overlay on top of the cached layer: no re-render.
        _ = self.update()

    def trim_bounds(self) -> tuple[float | None, float | None]:
        return self._trim_start, self._trim_end

    def _trim_handle_at(self, pos) -> str | None:
        """Return 'start' or 'end' if the mouse is over a trim handle."""
        if self._trim_start is None and self._trim_end is None:
            return None
        y = pos.y()
        if y > _TRIM_HANDLE_W:
            return None
        if self._trim_start is not None:
            x = self._time_to_x(self._trim_start)
            if abs(pos.x() - x) <= _TRIM_HANDLE_W:
                return "start"
        if self._trim_end is not None:
            x = self._time_to_x(self._trim_end)
            if abs(pos.x() - x) <= _TRIM_HANDLE_W:
                return "end"
        return None

    # -------------------------------------------------------------- painting
    def _paint_span(self, event) -> tuple[int, int]:
        # Pixel span that must be (re)painted. Qt hands partial updates for
        # scrolling and the playhead, so a strip is enough; anything wider
        # than the viewport is clamped, since only it can be on screen.
        rect = event.rect() if event is not None else None
        left = rect.left() if rect is not None else 0
        right = rect.right() if rect is not None else self.width()
        left = max(0, min(left, self.width()))
        right = max(left, min(right, self.width()))
        return left, right

    def paintEvent(self, event) -> None:  # noqa: N802
        # Blit the cached note layer; only the overlays are drawn per frame,
        # so a playhead tick (or a scrub) costs a pixmap copy, not a redraw of
        # thousands of notes.
        cache = self.ensure_cache()
        left, right = self._paint_span(event)
        painter = QPainter(self)
        # The layer holds the cached page, which starts at ``page[0]``.
        page_left = self._page_of[0] if self._page_of is not None else 0
        right = min(right, page_left + cache.width())
        left = max(left, page_left)
        if left < right:
            src = QRect(left - page_left, 0, right - left, cache.height())
            painter.drawPixmap(QRect(left, 0, right - left, cache.height()),
                                cache, src)

        # Draw trim shaded regions and markers (on top of cache, under playhead)
        self._draw_trim_overlay(painter)

        # Playhead is the only thing that changes between frames, so it is drawn
        # straight on top of the cached layer.
        px = self._time_to_x(self._position)
        painter.setPen(QPen(_PLAYHEAD, 2))
        painter.drawLine(int(px), 0, int(px), self.height())
        painter.end()

    def _render_static(self, w: int | None = None, h: int | None = None,
                        span: tuple[int, int] | None = None) -> QPixmap:
        """The backdrop: row backgrounds, the second grid and the bar lines.

        ``span`` is the pixel slice the pixmap covers (defaults to the current
        viewport), so building the cache never walks the whole score. Its
        lines are drawn in canvas coordinates, so the pixmap starts at
        ``span[0]``.
        """
        h = max(1, self.height() if h is None else h)
        if span is None:
            span = self._viewport_span()
        span_left, span_right = span
        w = max(1, (span_right - span_left) if w is None else w)
        pm = QPixmap(w, h)
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        painter.translate(-span_left, 0)
        painter.setRenderHint(QPainter.Antialiasing, False)
        score = self.state.score
        # Read once: ``Score.duration`` walks every note, and the grid below
        # asks for it on every line.
        dur = score.duration if score is not None else 0.0
        row_h = self._row_h()

        # Row backgrounds.
        for pitch in range(keymap.MAX_PITCH, keymap.MIN_PITCH - 1, -1):
            y = self._pitch_to_y(pitch)
            black = keymap.pitch_to_key(pitch).black
            painter.fillRect(QRectF(span_left, y, w, row_h),
                             _BLACK_ROW if black else _WHITE_ROW)
            painter.setPen(QPen(_ROW_EDGE))
            painter.drawLine(span_left, int(y), span_right, int(y))

        # Second grid, clamped to the score so it never runs off into blank
        # space (the painted span is always inside the canvas).
        painter.setPen(QPen(_GRID))
        last_second = min(max(int(max(0.0, (span_right - 1.0) / self._spp)) + 2, 0),
                           int(dur) + 2 if score is not None else 0)
        for sec in range(0, last_second + 1):
            x = self._time_to_x(sec)
            if span_left <= x <= span_right:
                painter.drawLine(int(x), 0, int(x), h)

        if score is None:
            painter.end()
            return pm

        # Bar lines.
        painter.setPen(QPen(_BAR))
        beats_per_sec = score.bpm / 60.0
        bar_seconds = beats_per_sec and (score.time_signature[0] / beats_per_sec)
        if bar_seconds:
            t = 0.0
            while t <= dur + bar_seconds:
                x = self._time_to_x(t)
                if span_left <= x <= span_right:
                    painter.drawLine(int(x), 0, int(x), h)
                t += bar_seconds

        painter.end()
        return pm

    def _paint_notes(self, painter: QPainter, span: tuple[int, int]) -> None:
        """Paint every note the viewport shows into ``painter``."""
        left, right = span
        # Read the score once: the cull never touches (let alone mutates) the
        # notes, it only decides which of them are their own pixels.
        notes = [n for n in self._visible_notes(left, right)]
        if not notes:
            return
        painter.setRenderHint(QPainter.Antialiasing, False)
        row_h = self._row_h()
        spp = self._spp
        score = self.state.score
        selected = self.state.selected
        selected_note = (score.notes[selected]
                         if score is not None and 0 <= selected < len(score.notes)
                         else None)
        conflict_pitches = set()
        for c in self.state.conflicts:
            conflict_pitches.add(c.first_pitch)
            conflict_pitches.add(c.second_pitch)

        for n in self._cell_cull(notes, spp, selected_note, conflict_pitches):
            x0 = self._time_to_x(n.start)
            x1 = self._time_to_x(n.end)
            y = self._pitch_to_y(n.pitch)
            rect = QRectF(x0, y + 0.5, max(2.0, x1 - x0), row_h - 1.0)
            if n is selected_note:
                color = _NOTE_SEL
            elif keymap.pitch_to_key(n.pitch).black:
                color = _NOTE_BLACK
            else:
                color = _NOTE
            painter.fillRect(rect, color)
            clash = n.pitch in conflict_pitches
            painter.setPen(QPen(_CONFLICT if clash else _ROW_EDGE, 1.2 if clash else 1))
            painter.drawRect(rect)

    def _cell_cull(self, notes: list[Note], spp: float,
                    selected_note: Note | None,
                    conflict_pitches: set[int]) -> list[Note]:
        """The notes worth drawing: one per exactly identical rectangle.

        A dense Black-MIDI stack puts thousands of notes on the very same
        pixels. A note whose rectangle is identical to one already drawn (same
        pitch, same edges to the pixel) lands on the same fill *and* the same
        outline, so drawing it again cannot change a single pixel. Only those
        are skipped, so the picture is exactly what drawing every note gives.

        This only skips *drawing*: every note stays in ``Score.notes`` for
        playback and export. The selected note (its own colour) and the
        conflicting ones (an outline on top) are always drawn.
        """
        keep: list[Note] = []
        seen: set[tuple[int, int, int]] = set()
        for n in notes:
            if n is selected_note or n.pitch in conflict_pitches:
                seen.add((int(round(self._time_to_x(n.start))),
                          int(round(self._time_to_x(n.end))), n.pitch))
        for n in notes:
            if n is selected_note or n.pitch in conflict_pitches:
                keep.append(n)
                continue
            # A note is only invisible when the rectangle it paints - edges
            # included - has already been painted by one of its own colour.
            cell = (int(round(self._time_to_x(n.start))),
                    int(round(self._time_to_x(n.end))), n.pitch)
            if cell in seen:
                continue
            seen.add(cell)
            keep.append(n)
        # Draw in the original (start, pitch) order so zooming never changes
        # which note of a stack is highlighted on top.
        keep.sort(key=lambda n: (n.start, n.pitch))
        return keep

    # ---------------------------------------------------------- trim overlay
    def _draw_trim_overlay(self, painter: QPainter) -> None:
        """Draw shaded excluded regions and draggable trim markers."""
        score = self.state.score
        if score is None or not score.notes:
            return
        dur = score.duration
        if dur <= 0:
            return

        # Shaded excluded regions
        if self._trim_start is not None and self._trim_start > 0:
            x0 = 0
            x1 = self._time_to_x(self._trim_start)
            painter.fillRect(QRectF(x0, 0, x1 - x0, self.height()), _TRIM_SHADE)
        if self._trim_end is not None and self._trim_end < dur:
            x0 = self._time_to_x(self._trim_end)
            x1 = self.width()
            painter.fillRect(QRectF(x0, 0, x1 - x0, self.height()), _TRIM_SHADE)

        # Vertical marker lines with a flag-shaped handle at the top. The flag
        # points into the kept region so it stays visible at 0 s and at the end.
        for t, color, inward in ((self._trim_start, _TRIM_START, 1),
                                 (self._trim_end, _TRIM_END, -1)):
            if t is None:
                continue
            xi = int(self._time_to_x(t))
            painter.setPen(QPen(color, 2))
            painter.drawLine(xi, 0, xi, self.height())
            painter.setPen(QPen(color, 1))
            painter.setBrush(QBrush(_TRIM_HANDLE))
            left = xi if inward > 0 else xi - _TRIM_HANDLE_W
            painter.drawRect(QRectF(left, 0, _TRIM_HANDLE_W, _TRIM_HANDLE_W))
        painter.setBrush(Qt.NoBrush)

    # --------------------------------------------------------------- helpers
    def _note_rect(self, index: int) -> QRectF | None:
        score = self.state.score
        if score is None or not (0 <= index < len(score.notes)):
            return None
        n = score.notes[index]
        x0 = self._time_to_x(n.start)
        x1 = self._time_to_x(n.end)
        y = self._pitch_to_y(n.pitch)
        return QRectF(x0, y, max(2.0, x1 - x0), self._row_h())

    def _note_at(self, pos) -> int | None:
        score = self.state.score
        if score is None:
            return None
        # Only the notes near the cursor can be under it; walk them newest
        # first (the order the drawing uses) and map back to the score index
        # through identity, so the hit test scales with the score's zoom, not
        # with its note count.
        cursor_x = pos.x()
        candidates = self._nearby_notes(cursor_x)
        if not candidates:
            return None
        ordered_notes = sorted(candidates, key=lambda n: (n.start, n.pitch), reverse=True)
        for n in ordered_notes:
            hit = self._note_hit(n, pos)
            if hit:
                return self._note_index_of(n)
        return None

    def _note_hit(self, note: Note, pos) -> bool:
        x0 = self._time_to_x(note.start)
        x1 = self._time_to_x(note.end)
        y = self._pitch_to_y(note.pitch)
        return QRectF(x0, y, max(2.0, x1 - x0), self._row_h()).contains(pos)

    def _note_index_of(self, note: Note) -> int:
        # Notes are hashable value objects, so an exact duplicate shares its
        # key; fall back to a linear search only then.
        notes = self.state.score.notes if self.state.score else []
        found = -1
        for idx, current in enumerate(notes):
            if current is note:
                return idx
            if found < 0 and current == note:
                found = idx
        return found

    # ---------------------------------------------------------------- mouse
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.LeftButton:
            return
        self.setFocus()

        # Check for trim handle drag first
        handle = self._trim_handle_at(event.position())
        if handle is not None:
            self._trim_drag = handle
            self.setCursor(Qt.SizeHorCursor)
            _ = self.update()
            return

        idx = self._note_at(event.position())
        if idx is None:
            self.state.select(-1)
            return
        self.state.select(idx)
        rect = self._note_rect(idx)
        note = self.state.score.notes[idx]
        mode = "resize" if rect and (rect.right() - event.position().x()) <= _HANDLE else "move"
        self._drag = {
            "index": idx,
            "mode": mode,
            "grab_x": event.position().x(),
            "grab_y": event.position().y(),
            "orig": note,
        }
        _ = self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._trim_drag is not None:
            # Dragging a trim marker
            score = self.state.score
            if score is None:
                return
            new_time = self._x_to_time(event.position().x())
            dur = score.duration
            new_time = max(0.0, min(dur, new_time))
            if self._trim_drag == "start":
                if self._trim_end is not None and new_time >= self._trim_end:
                    new_time = max(0.0, self._trim_end - 0.01)
                if self._trim_start != new_time:
                    self._trim_start = new_time
                    self.trimStartChanged.emit(new_time)
                    _ = self.update()
            else:  # "end"
                if self._trim_start is not None and new_time <= self._trim_start:
                    new_time = min(dur, self._trim_start + 0.01)
                if self._trim_end != new_time:
                    self._trim_end = new_time
                    self.trimEndChanged.emit(new_time)
                    _ = self.update()
            return

        if self._drag is None:
            idx = self._note_at(event.position())
            # Check for trim handle hover
            handle = self._trim_handle_at(event.position())
            if handle is not None:
                self.setCursor(Qt.SizeHorCursor)
            else:
                self.setCursor(Qt.SizeHorCursor if idx is not None else Qt.ArrowCursor)
            return
        score = self.state.score
        if score is None:
            return
        note: Note = self._drag["orig"]
        delta_t = (event.position().x() - self._drag["grab_x"]) / self._spp
        delta_row = round((event.position().y() - self._drag["grab_y"]) / self._row_h())
        new_pitch = max(keymap.MIN_PITCH,
                        min(keymap.MAX_PITCH, note.pitch - delta_row))
        if self._drag["mode"] == "resize":
            new_dur = max(0.02, note.duration + delta_t)
            new_start = note.start
        else:
            new_start = max(0.0, note.start + delta_t)
            new_dur = note.duration
        notes = list(score.notes)
        notes[self._drag["index"]] = Note(
            pitch=new_pitch, start=new_start, duration=new_dur,
            velocity=note.velocity, confidence=note.confidence,
            hand=note.hand, source=note.source,
        )
        self.state.replace_notes(notes)
        self.state.select(self._drag["index"])

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._trim_drag is not None:
            self._trim_drag = None
            self.setCursor(Qt.ArrowCursor)
            _ = self.update()
            return
        if self._drag is not None:
            self._drag = None
            self.editRequested.emit()

    def wheelEvent(self, event) -> None:  # noqa: N802
        if event.modifiers() & Qt.ControlModifier:
            self.set_zoom(1.15 if event.angleDelta().y() > 0 else 1 / 1.15)
            event.accept()
        else:
            super().wheelEvent(event)

    # ------------------------------------------------------------- keyboard
    def keyPressEvent(self, event) -> None:  # noqa: N802
        score = self.state.score
        if score is None or self.state.selected < 0:
            super().keyPressEvent(event)
            return
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            notes = list(score.notes)
            notes.pop(self.state.selected)
            self.state.replace_notes(notes)
            self.editRequested.emit()
        elif event.key() == Qt.Key_D and event.modifiers() & Qt.ControlModifier:
            note = score.notes[self.state.selected]
            dup = Note(
                pitch=note.pitch, start=min(note.end, note.start + note.duration),
                duration=note.duration, velocity=note.velocity,
                confidence=note.confidence, hand=note.hand, source=note.source,
            )
            notes = list(score.notes)
            notes.append(dup)
            self.state.replace_notes(notes)
            self.state.select(len(notes) - 1)
            self.editRequested.emit()
        else:
            super().keyPressEvent(event)


class PianoRollView(QScrollArea):
    """Scroll container that owns a :class:`PianoRoll`."""

    def __init__(self, state: AppState, parent=None) -> None:
        super().__init__(parent)
        self.canvas = PianoRoll(state, self)
        self.setWidget(self.canvas)
        self.setWidgetResizable(False)
        self.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        # When the window is made short, let the roll scroll vertically rather
        # than clipping the lowest notes (each row keeps its 9 px minimum).
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        _ = state.scoreChanged.connect(self._resize_canvas)
        _ = state.eventsChanged.connect(self._resize_canvas)
        # Re-render the cached layers when the page under the viewport changes.
        # Done here (not from ``valueChanged``): Qt scrolls the canvas with a
        # synchronous repaint of its own, which would paint a frame before the
        # move was known; ``scrollContentsBy`` runs after the content moved and
        # before that repaint.
        _ = self.horizontalScrollBar().valueChanged.connect(self._flip_viewport)
        self.canvas.positionChanged.connect(self._follow_playhead)
        _ = self._resize_canvas()

    def _canvas_height(self) -> int:
        return max(self.viewport().height(), _ROWS * 9)

    def _resize_canvas(self) -> None:
        self.canvas.setMinimumWidth(self.canvas._content_width())
        self.canvas.setFixedHeight(self._canvas_height())
        _ = self._flip_viewport()

    def _flip_viewport(self) -> None:
        """Repaint from the slice of the score that is actually on screen."""
        self.canvas._sync_viewport()

    def _follow_playhead(self, seconds: float) -> None:
        """Keep the playhead centred while the score plays."""
        x = self.canvas._time_to_x(seconds)
        self.horizontalScrollBar().setValue(int(x - self.viewport().width() / 2))

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802
        """The viewport moved: keep the cached page and repaint in step."""
        super().scrollContentsBy(dx, dy)
        if dx:
            _ = self.canvas._sync_viewport()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        _ = self._resize_canvas()
