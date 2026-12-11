"""A single, modern, macOS-flavoured visual theme for PianoForge.

The whole interface is themed from one stylesheet so it stays consistent and
is trivial to tweak. When native glass is available the window background
becomes a translucent scrim so the macOS blur shows through; otherwise the
same sheet renders as a clean opaque dark theme. Colour tokens are substituted
into the sheet (rather than using an f-string) so the many CSS braces stay
literal.
"""

from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

ACCENT = "#0a84ff"
ACCENT_HOVER = "#3a9bff"
ACCENT_PRESSED = "#0060df"
TEXT = "#ececf2"
MUTED = "#9a9aa8"
WINDOW_OPAQUE = "#161619"
WINDOW_GLASS = "rgba(16, 16, 20, 0.50)"

# Shared surfaces.
PANEL = "rgba(255, 255, 255, 0.045)"
PANEL_STRONG = "rgba(255, 255, 255, 0.075)"
PANEL_HOVER = "rgba(255, 255, 255, 0.12)"
INSET = "rgba(0, 0, 0, 0.22)"
BORDER = "rgba(255, 255, 255, 0.09)"
BORDER_HOVER = "rgba(255, 255, 255, 0.20)"

_CSS = """
* {
    font-size: 13px;
    color: @TEXT@;
}
QMainWindow, QDialog {
    background: @WINDOW@;
}
QToolTip {
    background: #202024;
    color: @TEXT@;
    border: 1px solid @BORDER@;
    padding: 5px 7px;
    border-radius: 6px;
}

/* ---- transport bar ---- */
QToolBar {
    background: @PANEL@;
    border: none;
    border-bottom: 1px solid @BORDER@;
    padding: 7px 10px;
    spacing: 7px;
}
QToolBar::separator {
    width: 1px;
    background: @BORDER@;
    margin: 3px 5px;
}

/* ---- docks ---- */
QDockWidget {
    background: transparent;
    titlebar-close-icon: none;
    titlebar-normal-icon: none;
    font-weight: 600;
}
QDockWidget::title {
    background: @PANEL@;
    padding: 8px 12px;
    border-bottom: 1px solid @BORDER@;
    color: @MUTED@;
    letter-spacing: 0.4px;
}
QDockWidget::close-button, QDockWidget::float-button {
    background: transparent;
    border: none;
    padding: 0px;
}
#Sidebar, #BottomPanel { background: transparent; }
QScrollArea, QAbstractScrollArea { background: transparent; border: none; }

/* ---- text ---- */
QLabel { background: transparent; }
QLabel[role="muted"] { color: @MUTED@; }
QLabel[role="title"] { font-size: 15px; font-weight: 700; }

/* ---- buttons ---- */
QPushButton {
    background: @PANEL_STRONG@;
    border: 1px solid @BORDER@;
    border-radius: 8px;
    padding: 6px 14px;
    color: @TEXT@;
}
QPushButton:hover { background: @PANEL_HOVER@; border-color: @BORDER_HOVER@; }
QPushButton:pressed { background: rgba(255, 255, 255, 0.08); }
QPushButton:disabled { color: @MUTED@; background: rgba(255, 255, 255, 0.025); border-color: transparent; }
QPushButton#AccentButton {
    background: @ACCENT@;
    border: 1px solid transparent;
    color: #ffffff;
    font-weight: 600;
    padding: 6px 20px;
}
QPushButton#AccentButton:hover { background: @ACCENT_HOVER@; }
QPushButton#AccentButton:pressed { background: @ACCENT_PRESSED@; }
QPushButton#AccentButton:disabled { background: rgba(10, 132, 255, 0.30); color: rgba(255, 255, 255, 0.55); }
QToolButton#CollapsibleHeader {
    background: transparent;
    border: none;
    color: @MUTED@;
    font-weight: 600;
    padding: 5px 2px;
    text-align: left;
}
QToolButton#CollapsibleHeader:hover { color: @TEXT@; }
QToolButton#CollapsibleHeader::menu-indicator { image: none; width: 0px; }

/* ---- inputs ---- */
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {
    background: @INSET@;
    border: 1px solid @BORDER@;
    border-radius: 7px;
    padding: 5px 8px;
    color: @TEXT@;
    min-height: 18px;
}
QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover, QLineEdit:hover { border-color: @BORDER_HOVER@; }
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus { border-color: @ACCENT@; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView {
    background: #202024;
    border: 1px solid @BORDER@;
    border-radius: 8px;
    selection-background-color: @ACCENT@;
    outline: none;
}
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button { width: 16px; border: none; background: transparent; }

QCheckBox { spacing: 7px; background: transparent; }
QCheckBox::indicator {
    width: 16px; height: 16px;
    border-radius: 5px;
    border: 1px solid @BORDER_HOVER@;
    background: @INSET@;
}
QCheckBox::indicator:hover { border-color: @ACCENT@; }
QCheckBox::indicator:checked { background: @ACCENT@; border-color: @ACCENT@; }

/* ---- lists / logs ---- */
QListWidget, QPlainTextEdit, QTextEdit, QTextBrowser {
    background: @INSET@;
    border: 1px solid @BORDER@;
    border-radius: 10px;
    padding: 4px;
}
QListWidget::item { padding: 7px 9px; border-radius: 7px; }
QListWidget::item:hover { background: rgba(255, 255, 255, 0.06); }
QListWidget::item:selected { background: rgba(10, 132, 255, 0.32); color: #ffffff; }

/* ---- tabs ---- */
QTabWidget::pane {
    border: 1px solid @BORDER@;
    border-radius: 10px;
    background: @PANEL@;
    top: -1px;
}
QTabBar { background: transparent; }
QTabBar::tab {
    background: transparent;
    color: @MUTED@;
    padding: 7px 14px;
    margin-right: 2px;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
}
QTabBar::tab:hover { color: @TEXT@; }
QTabBar::tab:selected { color: @TEXT@; background: @PANEL_STRONG@; }

/* ---- groups ---- */
QGroupBox {
    border: 1px solid @BORDER@;
    border-radius: 10px;
    margin-top: 16px;
    padding: 12px 10px 10px 10px;
    background: @PANEL@;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: @MUTED@;
    font-weight: 600;
}

/* ---- menus ---- */
QMenuBar { background: transparent; }
QMenuBar::item { padding: 4px 10px; border-radius: 6px; background: transparent; }
QMenuBar::item:selected { background: rgba(255, 255, 255, 0.10); }
QMenu { background: #202024; border: 1px solid @BORDER@; border-radius: 8px; padding: 5px; }
QMenu::item { padding: 6px 24px 6px 14px; border-radius: 6px; }
QMenu::item:selected { background: @ACCENT@; }

/* ---- scrollbars ---- */
QScrollBar:vertical { background: transparent; width: 11px; margin: 2px; }
QScrollBar::handle:vertical { background: rgba(255, 255, 255, 0.18); border-radius: 5px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: rgba(255, 255, 255, 0.32); }
QScrollBar:horizontal { background: transparent; height: 11px; margin: 2px; }
QScrollBar::handle:horizontal { background: rgba(255, 255, 255, 0.18); border-radius: 5px; min-width: 30px; }
QScrollBar::handle:horizontal:hover { background: rgba(255, 255, 255, 0.32); }
QScrollBar::add-line, QScrollBar::sub-line { width: 0px; height: 0px; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QSplitter::handle { background: transparent; }
"""


def build_stylesheet(*, translucent: bool = False) -> str:
    """Return the theme sheet, with the window scrim chosen for the host."""
    window = WINDOW_GLASS if translucent else WINDOW_OPAQUE
    return (
        _CSS.replace("@WINDOW@", window)
        .replace("@ACCENT_PRESSED@", ACCENT_PRESSED)
        .replace("@ACCENT_HOVER@", ACCENT_HOVER)
        .replace("@ACCENT@", ACCENT)
        .replace("@PANEL_STRONG@", PANEL_STRONG)
        .replace("@PANEL_HOVER@", PANEL_HOVER)
        .replace("@PANEL@", PANEL)
        .replace("@INSET@", INSET)
        .replace("@BORDER_HOVER@", BORDER_HOVER)
        .replace("@BORDER@", BORDER)
        .replace("@MUTED@", MUTED)
        .replace("@TEXT@", TEXT)
    )


def apply_theme(app: QApplication, *, translucent: bool = False) -> None:
    """Apply the PianoForge theme to a running application."""
    font = QFont()
    font.setPointSize(13)
    app.setFont(font)
    app.setStyleSheet(build_stylesheet(translucent=translucent))
