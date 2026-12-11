"""The on-screen keyboard must layer black keys above lit white keys."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap

from pianoforge.app.keyboard_widget import (
    _BLACK,
    _BLACK_DOWN,
    _WHITE,
    _WHITE_DOWN,
    KeyboardWidget,
)

#: C4 (white) and its right-hand black neighbour C#4.
C4 = 60
C_SHARP4 = 61


def _keyboard(qapp) -> KeyboardWidget:
    widget = KeyboardWidget()
    widget.resize(420, 120)
    widget.show()
    qapp.processEvents()
    return widget


def _paint(widget: KeyboardWidget, pixmap: QPixmap, dirty: QRectF) -> None:
    painter = QPainter(pixmap)
    painter.setClipRect(dirty)
    widget._paint_scene(painter, dirty)
    painter.end()


def _blank(widget: KeyboardWidget) -> QPixmap:
    pixmap = QPixmap(widget.size())
    pixmap.fill(Qt.transparent)
    _paint(widget, pixmap, QRectF(widget.rect()))
    return pixmap


def _pixel(pixmap: QPixmap, x: float, y: float) -> str:
    return QColor(pixmap.toImage().pixel(int(x), int(y))).name()


def _black_centre(widget: KeyboardWidget):
    rect = widget._key_rects[C_SHARP4]
    return rect.center().x(), rect.center().y()


def _white_body(widget: KeyboardWidget):
    rect = widget._key_rects[C4]
    return rect.center().x(), rect.height() * 0.75


def test_pressed_white_key_never_covers_its_black_neighbours(qapp):
    widget = _keyboard(qapp)
    widget.set_active(C4, True)
    pixmap = _blank(widget)

    assert _pixel(pixmap, *_black_centre(widget)) == _BLACK.name()
    assert _pixel(pixmap, *_white_body(widget)) == _WHITE_DOWN.name()
    widget.deleteLater()


def test_partial_repaint_of_a_white_key_keeps_the_black_key_on_top(qapp):
    widget = _keyboard(qapp)
    pixmap = _blank(widget)  # what is already on screen, unpressed

    black = widget._key_rects[C_SHARP4]
    area = widget.dirty_rect(C4)
    # The dirty rect must grow past the white key to cover the black key that
    # overhangs it, otherwise the black key would be left half-lit.
    assert area.contains(black)

    widget.set_active(C4, True)
    _paint(widget, pixmap, area)  # partial update, as Qt would issue it

    assert _pixel(pixmap, *_black_centre(widget)) == _BLACK.name()
    assert _pixel(pixmap, *_white_body(widget)) == _WHITE_DOWN.name()
    widget.deleteLater()


def test_a_lit_black_key_is_drawn_above_the_white_it_overlaps(qapp):
    widget = _keyboard(qapp)
    widget.set_active(C_SHARP4, True)
    pixmap = _blank(widget)
    assert _pixel(pixmap, *_black_centre(widget)) == _BLACK_DOWN.name()

    # Releasing it restores the raised look through a partial repaint.
    area = widget.dirty_rect(C_SHARP4)
    widget.set_active(C_SHARP4, False)
    _paint(widget, pixmap, area)
    assert _pixel(pixmap, *_black_centre(widget)) == _BLACK.name()
    widget.deleteLater()


def test_unlit_keys_keep_their_static_colours(qapp):
    widget = _keyboard(qapp)
    pixmap = _blank(widget)
    assert _pixel(pixmap, *_white_body(widget)) == _WHITE.name()
    assert _pixel(pixmap, *_black_centre(widget)) == _BLACK.name()
    widget.deleteLater()