"""Playable on-screen piano with the JJS Advanced key labels.

Each key shows the note name and the character the macro presses (``s`` for
C5, ``S`` for C#5). Clicking or typing a key emits press/release signals the
main window routes to the internal synth and to the playback engine.

Optimized for low energy impact: the static keyboard layer is cached in a
QPixmap and only the dirty key rect is repainted when a key is pressed/released.

**Z-order:** white keys always paint before black keys. A lit white key is a
rectangle that reaches under the black keys on either side of it, so if it were
painted last it would cover them. Every repaint therefore layers the keys
itself - all whites (lit or not), then every black key that intersects the
dirty rect on top - and a white key's dirty rect is widened to include the
black keys that overlap it, so no black key can be clipped by a partial update.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from ..core import keymap

_WHITE = QColor("#f2f2f4")
_WHITE_DOWN = QColor("#8ec5ff")
_BLACK = QColor("#1a1a1d")
_BLACK_DOWN = QColor("#0a84ff")
_EDGE = QColor("#2c2c30")
_LABEL_WHITE = QColor("#3a3a3c")
_LABEL_BLACK = QColor("#ffffff")


class KeyboardWidget(QWidget):
    """A 61-key (C2..C7) piano rendered to fit its width."""

    keyPressed = Signal(int)    # MIDI pitch
    keyReleased = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(120)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self._active: set[int] = set()
        self._mouse_pitch: int | None = None
        self._rects: list[tuple[int, QRectF, bool]] = []  # (pitch, rect, black)
        self._cache: QPixmap | None = None  # static layer (keys + labels)
        self._key_rects: dict[int, QRectF] = {}  # pitch -> rect for partial updates

    # ---------------------------------------------------------- active set
    def _ensure_layout(self) -> None:
        """Populate the key geometry so partial updates are possible pre-paint."""
        if not self._rects and self.width() > 0 and self.height() > 0:
            self._rects = self._layout()
            self._key_rects = {pitch: rect for pitch, rect, _black in self._rects}

    def dirty_rect(self, pitch: int) -> QRectF | None:
        """Area to repaint for a key, widened over the black keys on top of it.

        A black key overhangs the whites on both sides of it, so repainting
        only a lit white key's own rectangle would leave the part of a black
        key it covers untouched - the black key would look clipped. The union
        makes the partial update cover every key that shares that area.
        """
        self._ensure_layout()
        rect = self._key_rects.get(pitch)
        if rect is None:
            return None
        area = QRectF(rect)
        for _other, other, black in self._rects:
            if black and other.intersects(area):
                area = area.united(other)
        return area

    def _repaint_key(self, pitch: int) -> None:
        rect = self.dirty_rect(pitch)
        if rect is not None:
            self.update(rect.toRect())
        else:  # geometry not ready yet
            self.update()

    def set_active(self, pitch: int, active: bool) -> None:
        changed = (pitch not in self._active) if active else (pitch in self._active)
        if not changed:
            return
        if active:
            self._active.add(pitch)
        else:
            self._active.discard(pitch)
        # Repaint only the keys that changed (plus any black key on top).
        self._repaint_key(pitch)

    def clear_active(self) -> None:
        if self._active:
            for pitch in list(self._active):
                self._repaint_key(pitch)
            self._active.clear()

    def active_pitches(self) -> set[int]:
        return set(self._active)

    def flash(self, pitch: int, ms: int = 160) -> None:
        if not keymap.is_playable(pitch):
            return
        self.set_active(pitch, True)
        from PySide6.QtCore import QTimer

        QTimer.singleShot(ms, lambda: self.set_active(pitch, False))

    # ------------------------------------------------------------- geometry
    def _layout(self) -> list[tuple[int, QRectF, bool]]:
        width = float(self.width())
        height = float(self.height())
        whites = keymap.WHITE_PITCHES
        n = len(whites) or 1
        ww = width / n
        bw = ww * 0.62
        white_index = {p: i for i, p in enumerate(whites)}

        rects: list[tuple[int, QRectF, bool]] = []
        # White keys first.
        for i, pitch in enumerate(whites):
            rects.append((pitch, QRectF(i * ww, 0.0, ww, height), False))
        # Black keys on top, centred over the boundary to their left neighbour.
        for pitch in keymap.BLACK_PITCHES:
            left = pitch - 1
            if left not in white_index:
                continue
            x = (white_index[left] + 1) * ww - bw / 2.0
            rects.append((pitch, QRectF(x, 0.0, bw, height * 0.62), True))
        return rects

    def _pitch_at(self, pos) -> int | None:
        self._ensure_layout()
        # Black keys are drawn last / on top, so test them first.
        for pitch, rect, black in reversed(self._rects):
            if rect.contains(pos):
                return pitch
        return None

    # -------------------------------------------------------------- painting
    def _key_font(self):
        font = QFont(self.font())
        font.setPointSizeF(max(6.0, min(9.0, self.width() / 90.0)))
        return font

    def _paint_key(self, painter, pitch: int, rect: QRectF, black: bool,
                   active: bool) -> None:
        """Paint one whole key: body, edge and the JJS characters on it."""
        if black:
            color = _BLACK_DOWN if active else _BLACK
        else:
            color = _WHITE_DOWN if active else _WHITE
        painter.fillRect(rect, color)
        painter.setPen(QPen(_EDGE))
        painter.drawRect(rect)

        pk = keymap.pitch_to_key(pitch)
        if pk is None:
            return
        painter.setPen(_LABEL_BLACK if black else _LABEL_WHITE)
        if black:
            painter.drawText(
                rect.adjusted(0, rect.height() * 0.45, 0, -2),
                Qt.AlignHCenter | Qt.AlignBottom, pk.display_char,
            )
        else:
            painter.drawText(rect.adjusted(0, 0, 0, -16),
                             Qt.AlignHCenter | Qt.AlignBottom, pk.display_char)
            painter.drawText(rect.adjusted(0, 0, 0, -2),
                             Qt.AlignHCenter | Qt.AlignBottom, pk.name)

    def _static_cache(self):
        # Build or reuse the static cache (keys + labels, no highlights).
        cache = self._cache
        if (cache is None or cache.width() != self.width()
                or cache.height() != self.height()):
            cache = self._render_static()
            self._cache = cache
        return cache

    def _paint_scene(self, painter, dirty: QRectF) -> None:
        """Draw the keyboard, layering whites under blacks inside ``dirty``."""
        painter.drawPixmap(0, 0, self._static_cache())
        if not self._active:
            return
        painter.setRenderHint(QPainter.Antialiasing, False)
        painter.setFont(self._key_font())
        # 1) Lit white keys first. Their highlight reaches under the
        #    neighbouring black keys, so they must never be last.
        for pitch, rect, black in self._rects:
            if black or pitch not in self._active:
                continue
            self._paint_key(painter, pitch, rect, False, True)
        # 2) Every black key touching the repaint area, on top - whether it is
        #    lit or not - so a white highlight can never clip it.
        for pitch, rect, black in self._rects:
            if not black or not rect.intersects(dirty):
                continue
            self._paint_key(painter, pitch, rect, True, pitch in self._active)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        self._paint_scene(painter, QRectF(event.rect()))
        painter.end()

    def _render_static(self) -> QPixmap:
        """Render the static keyboard layer (keys + labels, no active highlights)."""
        pm = QPixmap(max(1, self.width()), max(1, self.height()))
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.Antialiasing, False)

        self._rects = self._layout()
        self._key_rects.clear()
        painter.setFont(self._key_font())

        # Whites first, blacks last: the static layer already has the correct
        # stacking, so a partial repaint only has to restore what it touches.
        for pitch, rect, black in self._rects:
            self._key_rects[pitch] = rect
            self._paint_key(painter, pitch, rect, black, False)
        painter.end()
        return pm

    def resizeEvent(self, event) -> None:  # noqa: N802
        # Invalidate both the static cache and the key geometry, so a partial
        # update right after a resize cannot use stale rectangles.
        self._cache = None
        self._rects = []
        self._key_rects.clear()
        super().resizeEvent(event)

    # ---------------------------------------------------------------- mouse
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.LeftButton:
            return
        pitch = self._pitch_at(event.position())
        if pitch is None:
            return
        self._mouse_pitch = pitch
        self.set_active(pitch, True)
        self.keyPressed.emit(pitch)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._mouse_pitch is None:
            return
        pitch = self._pitch_at(event.position())
        if pitch != self._mouse_pitch:
            if self._mouse_pitch is not None:
                self.set_active(self._mouse_pitch, False)
                self.keyReleased.emit(self._mouse_pitch)
            self._mouse_pitch = pitch
            if pitch is not None:
                self.set_active(pitch, True)
                self.keyPressed.emit(pitch)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._mouse_pitch is not None:
            self.set_active(self._mouse_pitch, False)
            self.keyReleased.emit(self._mouse_pitch)
            self._mouse_pitch = None

    # ------------------------------------------------------------- keyboard
    def _char_to_pitch(self, event) -> int | None:
        text = event.text()
        if not text:
            return None
        return keymap.display_char_to_pitch(text)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        pitch = self._char_to_pitch(event)
        if pitch is None:
            super().keyPressEvent(event)
            return
        if event.isAutoRepeat():
            return
        self.set_active(pitch, True)
        self.keyPressed.emit(pitch)

    def keyReleaseEvent(self, event) -> None:  # noqa: N802
        pitch = self._char_to_pitch(event)
        if pitch is None:
            super().keyReleaseEvent(event)
            return
        if event.isAutoRepeat():
            return
        self.set_active(pitch, False)
        self.keyReleased.emit(pitch)
