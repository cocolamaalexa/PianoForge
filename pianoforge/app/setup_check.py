"""Setup Check: the external things PianoForge needs, in plain language.

The dialog only renders :func:`pianoforge.platform.macos.setup_report` and
wires its one-click actions, so every status rule stays testable offscreen.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from ..platform import macos
from .websites import site_links_widget
from .widgets import CollapsibleSection


class SetupCheckDialog(QDialog):
    """Shows Accessibility + YouTube-tool status with one-click fixes."""

    def __init__(self, parent=None, *, report=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Setup & Dependency Check")
        self.setMinimumWidth(520)
        self.rows = list(report if report is not None else macos.setup_report())
        self._buttons: dict[str, QPushButton] = {}
        self._labels: dict[str, QLabel] = {}
        self._markers: dict[str, QLabel] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 12)
        root.setSpacing(12)

        intro = QLabel(
            "Two external checks. Everything else in PianoForge runs on its own."
        )
        intro.setWordWrap(True)
        root.addWidget(intro)

        for index, row in enumerate(self.rows):
            if index:
                separator = QFrame()
                separator.setFrameShape(QFrame.HLine)
                separator.setObjectName("Divider")
                root.addWidget(separator)
            root.addWidget(self._build_row(row))

        separator = QFrame()
        separator.setFrameShape(QFrame.HLine)
        separator.setObjectName("Divider")
        root.addWidget(separator)
        # Same links as the Library sidebar: where free MIDI files live.
        self.sites_section = CollapsibleSection(
            "Where to get free MIDI files", site_links_widget(), expanded=False
        )
        root.addWidget(self.sites_section)

        root.addStretch(1)
        self.buttons = QDialogButtonBox()
        self.recheck_btn = self.buttons.addButton(
            "Re-check", QDialogButtonBox.ActionRole
        )
        self.recheck_btn.clicked.connect(self.recheck)
        self.close_btn = self.buttons.addButton("Close", QDialogButtonBox.AcceptRole)
        self.close_btn.clicked.connect(self.accept)
        root.addWidget(self.buttons)

    # --------------------------------------------------------------- layout
    def _build_row(self, row: dict) -> QFrame:
        key = str(row.get("key", ""))
        frame = QFrame()
        grid = QGridLayout(frame)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)

        marker = QLabel("\u2713" if row.get("ok") else "\u26a0")
        marker.setFixedWidth(18)
        marker.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        marker.setProperty("role", "success" if row.get("ok") else "warning")
        grid.addWidget(marker, 0, 0, 1, 1)
        self._markers[key] = marker

        title = QLabel(row.get("title", ""))
        title.setWordWrap(True)
        bold = title.font()
        bold.setBold(True)
        title.setFont(bold)
        grid.addWidget(title, 0, 1)

        status = QLabel(row.get("label", ""))
        status.setWordWrap(True)
        status.setProperty("role", "success" if row.get("ok") else "warning")
        grid.addWidget(status, 1, 1)
        self._labels[key] = status

        line = 2
        command = row.get("command") or ""
        if command:
            code = QLabel(command)
            code.setObjectName("SetupCommand")
            code.setTextInteractionFlags(Qt.TextSelectableByMouse)
            code_font = code.font()
            code_font.setFamily("Menlo")
            code.setFont(code_font)
            code.setStyleSheet(
                "QLabel#SetupCommand { background: rgba(127,127,127,0.14); "
                "padding: 4px 6px; border-radius: 4px; }"
            )
            grid.addWidget(code, line, 1)
            line += 1

        action = row.get("action") or ""
        if action:
            button = QPushButton(row.get("action_label") or "Fix")
            button.clicked.connect(
                lambda _checked=False, a=action, c=command: self._run(a, c)
            )
            self._buttons[action] = button
            holder = QHBoxLayout()
            holder.setContentsMargins(0, 0, 0, 0)
            holder.addWidget(button)
            holder.addStretch(1)
            grid.addLayout(holder, line, 1)

        grid.setColumnStretch(1, 1)
        return frame

    # -------------------------------------------------------------- actions
    def _run(self, action: str, command: str = "") -> None:
        if action == "open_accessibility":
            macos.open_accessibility_settings()
        elif action == "copy_command" and command:
            QApplication.clipboard().setText(command)
            button = self._buttons.get(action)
            if button is not None:
                button.setText("Copied")

    def button_for(self, action: str) -> QPushButton | None:
        return self._buttons.get(action)

    def recheck(self) -> None:
        """Refresh every status in place (after the user fixed something)."""
        fresh = {row.get("key"): row for row in macos.setup_report()}
        for key, row in fresh.items():
            label = self._labels.get(key)
            if label is not None:
                label.setText(row.get("label", ""))
                self._set_role(label, "success" if row.get("ok") else "warning")
            marker = self._markers.get(key)
            if marker is not None:
                marker.setText("\u2713" if row.get("ok") else "\u26a0")
                self._set_role(marker, "success" if row.get("ok") else "warning")
            existing = next(
                (r for r in self.rows if r.get("key") == key), None
            )
            if existing is not None:
                existing.update(row)

    @staticmethod
    def _set_role(widget, role: str) -> None:
        widget.setProperty("role", role)
        widget.style().unpolish(widget)
        widget.style().polish(widget)