"""Inspector: editable properties of the selected note/event."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core import keymap, trim
from ..core.models import HAND_LEFT, HAND_RIGHT, HAND_UNKNOWN, Note
from .state import AppState

_HAND_LABELS = {HAND_LEFT: "left", HAND_RIGHT: "right", HAND_UNKNOWN: "unknown"}


class Inspector(QWidget):
    """Shows and edits the currently selected note."""

    previewRequested = Signal(int)  # pitch to audition
    trimStartChanged = Signal(float)  # trim marker moved here (seconds)
    trimEndChanged = Signal(float)

    def __init__(self, state: AppState, parent=None) -> None:
        super().__init__(parent)
        self.state = state
        self._loading = False

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(10)
        root.addWidget(self._trim_group())

        box = QGroupBox("Selected note")
        form = QFormLayout(box)

        self.name_label = QLabel("-")
        form.addRow("Note", self.name_label)
        self.key_label = QLabel("-")
        form.addRow("Key", self.key_label)

        self.pitch = QSpinBox()
        self.pitch.setRange(keymap.MIN_PITCH, keymap.MAX_PITCH)
        self.pitch.valueChanged.connect(self._apply)
        form.addRow("Pitch", self.pitch)

        self.start = self._dspin(0.0, 600.0)
        form.addRow("Start (s)", self.start)
        self.duration = self._dspin(0.02, 60.0)
        form.addRow("Duration (s)", self.duration)

        self.velocity = QSpinBox()
        self.velocity.setRange(1, 127)
        self.velocity.valueChanged.connect(self._apply)
        form.addRow("Velocity", self.velocity)

        self.hand = QComboBox()
        for value, label in _HAND_LABELS.items():
            self.hand.addItem(label, value)
        self.hand.currentIndexChanged.connect(self._apply)
        form.addRow("Hand", self.hand)

        self.meta = QLabel("-")
        self.meta.setWordWrap(True)
        self.meta.setProperty("role", "muted")
        form.addRow(self.meta)

        self.play_btn = QPushButton("Audition")
        self.play_btn.clicked.connect(self._audition)
        form.addRow(self.play_btn)

        root.addWidget(box)
        root.addStretch(1)

        state.selectionChanged.connect(self.refresh)
        state.scoreChanged.connect(self.refresh)
        state.scoreChanged.connect(self._refresh_trim)
        self.trim_start.valueChanged.connect(
            lambda v: self.trimStartChanged.emit(round(v, 2)))
        self.trim_end.valueChanged.connect(
            lambda v: self.trimEndChanged.emit(round(v, 2)))
        self.refresh()
        self._refresh_trim()

    # ------------------------------------------------------ external trim sync
    def set_trim_bounds(self, start: float | None, end: float | None) -> None:
        """Update trim spinboxes from the main trim bar (without triggering apply)."""
        if self.state.score is None:
            return
        if start is not None:
            self.trim_start.blockSignals(True)
            self.trim_start.setValue(start)
            self.trim_start.blockSignals(False)
        if end is not None:
            self.trim_end.blockSignals(True)
            self.trim_end.setValue(end)
            self.trim_end.blockSignals(False)

    def _dspin(self, lo: float, hi: float) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setRange(lo, hi)
        box.setDecimals(3)
        box.setSingleStep(0.01)
        box.valueChanged.connect(self._apply)
        return box

    # ---------------------------------------------------------------- trim
    def _trim_group(self) -> QGroupBox:
        box = QGroupBox("Trim / crop song")
        layout = QVBoxLayout(box)
        form = QFormLayout()
        self.trim_start = self._trim_spin()
        self.trim_start.setToolTip("Remove everything before this timestamp.")
        form.addRow("Start (s)", self.trim_start)
        self.trim_end = self._trim_spin()
        self.trim_end.setToolTip("Remove everything after this timestamp.")
        form.addRow("End (s)", self.trim_end)
        layout.addLayout(form)

        row = QHBoxLayout()
        self.auto_trim_btn = QPushButton("Auto-trim silence")
        self.auto_trim_btn.setToolTip(
            "Crop the empty lead-in/out around the first and last note."
        )
        self.auto_trim_btn.clicked.connect(self._auto_trim)
        row.addWidget(self.auto_trim_btn)
        self.apply_trim_btn = QPushButton("Apply trim")
        self.apply_trim_btn.setObjectName("AccentButton")
        self.apply_trim_btn.clicked.connect(self._apply_trim)
        row.addWidget(self.apply_trim_btn)
        layout.addLayout(row)

        self.undo_trim_btn = QPushButton("Undo trim")
        self.undo_trim_btn.clicked.connect(self._undo_trim)
        layout.addWidget(self.undo_trim_btn)

        hint = QLabel(
            "Trimmed notes are shifted so the new start is 0 s. The library "
            "copy is updated."
        )
        hint.setWordWrap(True)
        hint.setProperty("role", "muted")
        layout.addWidget(hint)
        return box

    def _trim_spin(self) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setRange(0.0, 100000.0)
        box.setDecimals(2)
        box.setSingleStep(0.05)
        box.setSuffix(" s")
        return box

    def _refresh_trim(self) -> None:
        score = self.state.score
        has_score = score is not None and bool(score.notes)
        for widget in (self.trim_start, self.trim_end, self.auto_trim_btn,
                       self.apply_trim_btn):
            widget.setEnabled(has_score)
        self.undo_trim_btn.setEnabled(self.state.can_undo_trim)
        if not has_score:
            self.trim_start.setValue(0.0)
            self.trim_end.setValue(0.0)
            return
        duration = max(score.duration, 0.01)
        self.trim_start.setMaximum(duration)
        self.trim_end.setMaximum(duration)
        self.trim_start.setValue(0.0)
        self.trim_end.setValue(duration)

    def _auto_trim(self) -> None:
        score = self.state.score
        if score is None or not score.notes:
            return
        start, end = trim.auto_trim_bounds(score.notes)
        self.trim_start.setValue(start)
        self.trim_end.setValue(end)
        self._apply_trim()

    def _apply_trim(self) -> None:
        if self.state.score is None:
            return
        self.state.trim_song(self.trim_start.value(), self.trim_end.value())
        self._refresh_trim()

    def _undo_trim(self) -> None:
        self.state.undo_trim()
        self._refresh_trim()

    # ------------------------------------------------------------- refresh
    def refresh(self) -> None:
        note = self.state.selected_note()
        enabled = note is not None
        for w in (self.pitch, self.start, self.duration, self.velocity,
                  self.hand, self.play_btn):
            w.setEnabled(enabled)
        if note is None:
            self.name_label.setText("-")
            self.key_label.setText("-")
            self.meta.setText("-")
            return
        pk = keymap.pitch_to_key(note.pitch)
        self._loading = True
        self.name_label.setText(f"{pk.name}" if pk else str(note.pitch))
        self.key_label.setText(
            f"'{pk.display_char}'" + ("  (Shift)" if pk.shift else "") if pk else "-"
        )
        self.pitch.setValue(note.pitch)
        self.start.setValue(note.start)
        self.duration.setValue(note.duration)
        self.velocity.setValue(note.velocity)
        idx = self.hand.findData(note.hand)
        self.hand.setCurrentIndex(idx if idx >= 0 else 2)
        self.meta.setText(
            f"{note.source}  |  confidence {note.confidence:.2f}  |  "
            f"hand {_HAND_LABELS.get(note.hand, '?')}"
        )
        self._loading = False

    # -------------------------------------------------------------- editing
    def _apply(self, *_) -> None:
        if self._loading:
            return
        note = self.state.selected_note()
        if note is None or self.state.score is None:
            return
        updated = Note(
            pitch=self.pitch.value(),
            start=self.start.value(),
            duration=max(0.01, self.duration.value()),
            velocity=self.velocity.value(),
            confidence=note.confidence,
            hand=self.hand.currentData() if self.hand.currentData() is not None else HAND_UNKNOWN,
            source=note.source,
        )
        notes = list(self.state.score.notes)
        notes[self.state.selected] = updated
        self.state.replace_notes(notes)
        self.state.select(self.state.selected)

    def _audition(self) -> None:
        note = self.state.selected_note()
        if note is not None:
            self.previewRequested.emit(note.pitch)
