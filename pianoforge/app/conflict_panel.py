"""Conflict panel: physical-key collisions with a per-note fix."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import conflicts as conflicts_mod
from .state import AppState


class ConflictPanel(QWidget):
    """List every white/sharp collision and let the user pick a fix."""

    def __init__(self, state: AppState, parent=None) -> None:
        super().__init__(parent)
        self.state = state

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)

        header = QHBoxLayout()
        self.summary = QLabel("No collisions")
        header.addWidget(self.summary)
        header.addStretch(1)
        self.auto_btn = QPushButton("Resolve all")
        self.auto_btn.clicked.connect(self._auto_resolve)
        header.addWidget(self.auto_btn)
        root.addLayout(header)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Collision", "Fix", ""])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(0, QHeaderView.Stretch)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._locate)
        root.addWidget(self.table)

        state.conflictsChanged.connect(self.refresh)
        state.scoreChanged.connect(self.refresh)
        self.refresh()

    # ------------------------------------------------------------- refresh
    def refresh(self) -> None:
        conflicts = self.state.conflicts
        self.table.setRowCount(0)
        if not conflicts:
            self.summary.setText("No collisions")
            self.auto_btn.setEnabled(False)
            return
        self.summary.setText(f"{len(conflicts)} collision(s)")
        self.auto_btn.setEnabled(True)

        for row, conflict in enumerate(conflicts):
            self.table.insertRow(row)
            item = QTableWidgetItem(conflict.describe())
            item.setData(Qt.UserRole, row)
            self.table.setItem(row, 0, item)

            combo = QComboBox()
            combo.addItems(conflicts_mod.STRATEGIES)
            default = (self.state.settings.black_strategy
                       if conflict.kind == "shift" else "merge")
            combo.setCurrentText(default)
            self.table.setCellWidget(row, 1, combo)

            apply_btn = QPushButton("Apply")
            apply_btn.clicked.connect(
                lambda _=False, r=row: self._apply(r)
            )
            self.table.setCellWidget(row, 2, apply_btn)

    # --------------------------------------------------------------- actions
    def _apply(self, row: int) -> None:
        if self.state.score is None or row >= len(self.state.conflicts):
            return
        conflict = self.state.conflicts[row]
        combo = self.table.cellWidget(row, 1)
        strategy = combo.currentText() if combo else "manual"
        new_score, desc = conflicts_mod.apply_fix(self.state.score, conflict, strategy)
        self.state.replace_notes(new_score.notes)
        self.state.log(f"conflict fix: {desc}")

    def _auto_resolve(self) -> None:
        if self.state.score is None:
            return
        s = self.state.settings
        new_score, log = conflicts_mod.auto_resolve(
            self.state.score,
            white_strategy=s.white_strategy,
            black_strategy=s.black_strategy,
        )
        self.state.replace_notes(new_score.notes)
        self.state.log(f"auto-resolved {len(log)} collision(s)")

    def _locate(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        row = rows[0].row()
        if row >= len(self.state.conflicts):
            return
        conflict = self.state.conflicts[row]
        index = conflict.white_index if conflict.white_index is not None \
            else conflict.first_index
        self.state.select(index)
