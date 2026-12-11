"""Small reusable widgets shared by the panels."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core import trim


class CollapsibleSection(QWidget):
    """A disclosure header that shows/hides an arbitrary content widget.

    Used for the rare technical diagnostics so the main workspace stays
    focused on the music while the detail is still one click away.
    """

    toggled = Signal(bool)

    def __init__(
        self,
        title: str,
        content: QWidget,
        parent=None,
        *,
        expanded: bool = False,
    ) -> None:
        super().__init__(parent)
        self._content = content
        self._button = QToolButton(self)
        self._button.setObjectName("CollapsibleHeader")
        self._button.setText(title)
        self._button.setCheckable(True)
        self._button.setChecked(expanded)
        self._button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self._button.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)
        self._button.setCursor(Qt.PointingHandCursor)
        self._button.toggled.connect(self._on_toggled)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self._button)
        layout.addWidget(content)
        content.setVisible(expanded)

    def _on_toggled(self, expanded: bool) -> None:
        self._button.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)
        self._content.setVisible(expanded)
        self.toggled.emit(expanded)

    def is_expanded(self) -> bool:
        return self._button.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        self._button.setChecked(bool(expanded))


class TrimBar(QWidget):
    """Compact trim control bar displayed above the piano roll."""

    trimStartChanged = Signal(float)
    trimEndChanged = Signal(float)
    applyTrimRequested = Signal()
    undoTrimRequested = Signal()
    autoTrimRequested = Signal()

    def __init__(self, state: AppState, parent=None) -> None:
        super().__init__(parent)
        self.state = state
        self.setFixedHeight(36)
        self.setObjectName("TrimBar")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(8)

        title = QLabel("Trim")
        title.setProperty("role", "muted")
        layout.addWidget(title)

        self.start_spin = self._make_spin()
        self.start_spin.setToolTip("Trim start time (seconds). Notes before this are removed.")
        self.start_spin.valueChanged.connect(
            lambda v: self._on_start_changed(round(v, 2)))
        layout.addWidget(QLabel("Start (s)"))
        layout.addWidget(self.start_spin)

        self.end_spin = self._make_spin()
        self.end_spin.setToolTip("Trim end time (seconds). Notes after this are removed.")
        self.end_spin.valueChanged.connect(
            lambda v: self._on_end_changed(round(v, 2)))
        layout.addWidget(QLabel("End (s)"))
        layout.addWidget(self.end_spin)

        # Auto-trim button
        self.auto_btn = QPushButton("Auto-trim silence")
        self.auto_btn.setToolTip("Crop the empty lead-in/out around the first and last note.")
        self.auto_btn.clicked.connect(self.autoTrimRequested.emit)
        layout.addWidget(self.auto_btn)

        # Apply trim button
        self.apply_btn = QPushButton("Apply trim")
        self.apply_btn.setObjectName("AccentButton")
        self.apply_btn.setToolTip("Apply the trim and shift the song so the new start is 0 s.")
        self.apply_btn.clicked.connect(self.applyTrimRequested.emit)
        layout.addWidget(self.apply_btn)

        # Undo trim button
        self.undo_btn = QPushButton("Undo trim")
        self.undo_btn.setToolTip("Restore the song to its state before the last trim.")
        self.undo_btn.clicked.connect(self.undoTrimRequested.emit)
        layout.addWidget(self.undo_btn)

        layout.addStretch(1)

        state.scoreChanged.connect(self._refresh)
        state.scoreChanged.connect(self._update_undo_state)
        self._refresh()

    def _on_start_changed(self, value: float) -> None:
        if self.state.score is None:
            return
        end = self.end_spin.value()
        if value >= end:
            value = max(0.0, end - 0.01)
            self.start_spin.setValue(value)
        self.trimStartChanged.emit(value)

    def _on_end_changed(self, value: float) -> None:
        if self.state.score is None:
            return
        start = self.start_spin.value()
        dur = self.state.score.duration
        if value <= start:
            value = min(dur, start + 0.01)
            self.end_spin.setValue(value)
        self.trimEndChanged.emit(value)

    def _make_spin(self) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setRange(0.0, 100000.0)
        box.setDecimals(2)
        box.setSingleStep(0.05)
        box.setSuffix(" s")
        box.setFixedWidth(84)
        return box

    def _refresh(self) -> None:
        score = self.state.score
        has_score = score is not None and bool(score.notes)
        for widget in (self.start_spin, self.end_spin, self.auto_btn, self.apply_btn):
            widget.setEnabled(has_score)
        if not has_score:
            self.start_spin.setValue(0.0)
            self.end_spin.setValue(0.0)
            self._update_undo_state()
            return
        duration = max(score.duration, 0.01)
        self.start_spin.setMaximum(duration)
        self.end_spin.setMaximum(duration)
        # Initialize to full song
        self.start_spin.setValue(0.0)
        self.end_spin.setValue(duration)
        self._update_undo_state()

    def _update_undo_state(self) -> None:
        self.undo_btn.setEnabled(self.state.can_undo_trim)

    def trim_bounds(self) -> tuple[float | None, float | None]:
        return self.start_spin.value(), self.end_spin.value()

    def set_trim_bounds(self, start: float | None, end: float | None) -> None:
        """Move the spins as a user edit (what the window syncs from)."""
        if start is not None:
            self.start_spin.setValue(start)
        if end is not None:
            self.end_spin.setValue(end)

    def set_trim_start(self, value: float) -> None:
        self.start_spin.setValue(value)

    def set_trim_end(self, value: float) -> None:
        self.end_spin.setValue(value)
