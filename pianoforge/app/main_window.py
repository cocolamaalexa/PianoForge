"""Main window: a clean transport bar, library sidebar, piano-roll canvas,
analysis/inspector tabs and the playable keyboard. Theming comes from
:mod:`pianoforge.app.style`, with native macOS glass where available.
"""

from __future__ import annotations

import time
import types
from pathlib import Path

from PySide6.QtCore import QEvent, QRect, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDockWidget,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from ..core import audio_io, library, macro, trim
from .analysis_panel import AnalysisPanel
from .conflict_panel import ConflictPanel
from .inspector import Inspector
from .keyboard_widget import KeyboardWidget
from .piano_roll import PianoRollView
from .settings import SettingsDialog, load_settings, save_settings
from .setup_check import SetupCheckDialog
from .source_panel import (
    SourcePanel,
    _ImportWorker,
    dropped_import_path,
    import_path,
)
from .state import AppState
from .transport import Transport, resolve_start_position
from .websites import site_links_widget
from .widgets import CollapsibleSection, TrimBar

#: Qt's "no maximum" value (QWIDGETSIZE_MAX); used while macOS fullscreen is
#: active so the window is not letterboxed by a windowed-mode size cap.
_MAX_WINDOW_SIZE = 16777215


def _note_event(pitch: int, velocity: int = 100) -> types.SimpleNamespace:
    """A duck-typed stand-in for a KeyEvent used by the synth preview."""
    return types.SimpleNamespace(pitch=pitch, velocity=velocity, physical_key="",
                                 shift=False, action="down", is_shift=False)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.state = AppState(load_settings())
        self._hotkeys = None
        self._hotkey_shortcuts: list[QShortcut] = []
        self._last_hotkey: dict[str, float] = {}
        # Keeps the in-flight re-analysis worker alive while it runs.
        self._reanalyze_worker = None
        # Geometry saved when the window enters fullscreen, restored on exit.
        self._windowed_geometry: QRect | None = None
        self._was_fullscreen = False
        # Tracked so minimize/restore can pause/resume the visual timers.
        self._was_minimized = False

        self.setWindowTitle("Piano Forge")
        self.resize(1280, 820)
        # Drop a MIDI or audio file anywhere on the window to import it. The
        # Library list still handles its own internal reorder drags.
        self.setAcceptDrops(True)

        # Playback targets (internal synth is reused for on-screen previews).
        from ..platform import capture, macos

        self._macos = macos
        self._capture = capture
        self.internal = capture.make_target("internal")
        self.roblox = capture.make_target("roblox")

        # Native glass: when available the window is translucent so the frosted
        # macOS material shows through the theme scrim (installed in showEvent).
        self._glass = macos.supports_native_glass()
        if self._glass:
            self.setAttribute(Qt.WA_TranslucentBackground, True)

        self._build_transport()
        self._build_center()
        self._build_library_dock()
        self._build_inspector_dock()
        self._build_bottom_dock()
        self._build_menu()
        self._wire_signals()
        self._refresh_library()
        self._setup_hotkeys(prompt=False)
        self.import_worker = None  # a dropped file is imported off the GUI thread
        self._append_log("PianoForge ready. Import a score or audio to begin.")

    # ---------------------------------------------------------------- window
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self.property("pf_fitted"):
            self.setProperty("pf_fitted", True)
            self._fit_to_screen()
            # Start with the list focused, not the import checkbox: a focused
            # checkbox paints a large focus ring in the sidebar on launch.
            library_list = getattr(self, "library_list", None)
            if library_list is not None:
                QTimer.singleShot(0, library_list.setFocus)
        if not self.property("pf_screen_hooked"):
            # Re-clamp when the window is dragged onto another display.
            self.setProperty("pf_screen_hooked", True)
            handle = self.windowHandle()
            if handle is not None:
                handle.screenChanged.connect(lambda *_: self._fit_to_screen())
        if self._glass and not self.property("pf_glass_applied"):
            self.setProperty("pf_glass_applied", True)
            QTimer.singleShot(0, lambda: self._macos.apply_window_glass(self))
        # A restored (or re-shown) window resumes the playhead/keyboard timers
        # that were paused while it was hidden or minimized.
        if not (self.windowState() & Qt.WindowMinimized):
            self._resume_visual_updates()

    def _is_fullscreen(self) -> bool:
        return bool(self.windowState() & Qt.WindowFullScreen) or self.isFullScreen()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            self._sync_fullscreen_bounds()
            self._on_window_state_changed()

    def _on_window_state_changed(self) -> None:
        """Pause non-essential visual updates when minimized.

        Global hotkeys and Roblox playback stay active in the background;
        only the playhead timer and key highlights are suspended so a
        minimized window costs nothing while a macro keeps playing.
        """
        is_minimized = bool(self.windowState() & Qt.WindowMinimized)
        was_minimized = bool(getattr(self, "_was_minimized", False))
        if is_minimized and not was_minimized:
            self._pause_visual_updates()
        elif not is_minimized and was_minimized:
            self._resume_visual_updates()
        self._was_minimized = is_minimized

    def _pause_visual_updates(self) -> None:
        """Stop UI timers and visual updates while keeping background playback alive."""
        # Stop the playhead position timer (transport handles engine/target stop separately)
        if getattr(self, "transport", None) is not None:
            self.transport._pos_timer.stop()
        # Clear keyboard highlights (they'll resume on next event when restored)
        if getattr(self, "keyboard", None) is not None:
            self.keyboard.clear_active()

    def _resume_visual_updates(self) -> None:
        """Restart UI timers when window becomes visible again."""
        if getattr(self, "transport", None) is not None:
            if self.transport.is_playing:
                self.transport._pos_timer.start()

    def _sync_fullscreen_bounds(self) -> None:
        fullscreen = self._is_fullscreen()
        if fullscreen and not self._was_fullscreen:
            self._was_fullscreen = True
            self._enter_fullscreen_bounds()
        elif not fullscreen and self._was_fullscreen:
            self._was_fullscreen = False
            self._exit_fullscreen_bounds()

    def _enter_fullscreen_bounds(self) -> None:
        """Lift the windowed maximum size before macOS enters fullscreen.

        ``availableGeometry`` excludes the menu bar and Dock, so the maximum
        pinned by :meth:`_fit_to_screen` is shorter than the display. macOS
        honours that cap in fullscreen too, producing black letterbox bars at
        the top and bottom. Removing the cap lets the content fill the screen.
        """
        if self._windowed_geometry is None:
            self._windowed_geometry = self.geometry()
        self._was_fullscreen = True
        self.setMaximumSize(_MAX_WINDOW_SIZE, _MAX_WINDOW_SIZE)

    def _exit_fullscreen_bounds(self) -> None:
        preferred = self._windowed_geometry
        self._windowed_geometry = None
        self._was_fullscreen = False
        self._fit_to_screen(preferred=preferred)

    def _fit_to_screen(self, *, preferred: QRect | None = None) -> None:
        """Clamp the whole window frame inside the usable screen area.

        ``availableGeometry`` already excludes the macOS menu bar and the Dock,
        but it measures *content* only while the window frame (the traffic-light
        title bar) sits outside it. So the frame - not just the widget - is what
        must fit, and a maximum size is pinned so the window can never creep
        down behind the Dock again. While fullscreen the cap is lifted instead:
        a capped maximum is what letterboxes the display.
        """
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        if self._is_fullscreen():
            self.setMaximumSize(_MAX_WINDOW_SIZE, _MAX_WINDOW_SIZE)
            return

        avail = screen.availableGeometry()
        frame = self.frameGeometry()
        extra_h = max(frame.height() - self.height(), 0)
        extra_w = max(frame.width() - self.width(), 0)
        margin = 8
        max_w = max(480, avail.width() - extra_w - margin)
        max_h = max(320, avail.height() - extra_h - margin)
        self.setMaximumSize(avail.width() - extra_w, avail.height() - extra_h)

        if preferred is not None:
            w = min(preferred.width(), max_w)
            h = min(preferred.height(), max_h)
        else:
            w = min(self.width(), max_w)
            h = min(self.height(), max_h)
        self.resize(w, h)
        if preferred is not None:
            x = min(max(preferred.x(), avail.x()),
                    avail.x() + avail.width() - w - extra_w)
            y = min(max(preferred.y(), avail.y()),
                    avail.y() + avail.height() - h - extra_h)
        else:
            x = avail.x() + max(0, (avail.width() - w - extra_w) // 2)
            y = avail.y() + max(0, (avail.height() - h - extra_h) // 2)
        self.move(x, y)

    # --------------------------------------------------------------- layout
    def _build_transport(self) -> None:
        self.transport = Transport(self.state, self.internal, self)
        # "Preview 5s" always goes through the internal synth.
        self.transport.set_preview_target(self.internal)
        bar = QToolBar("Transport")
        bar.setObjectName("TransportBar")
        bar.setMovable(False)
        bar.addWidget(self.transport)
        bar.addSeparator()
        self.export_btn = QPushButton("Export")
        self.export_btn.setToolTip("Export the JJS Advanced macro")
        self.export_btn.clicked.connect(self._export)
        bar.addWidget(self.export_btn)
        self.setup_btn = QPushButton("Setup Check")
        self.setup_btn.setToolTip(
            "Check the Accessibility permission and the YouTube download tools"
        )
        self.setup_btn.clicked.connect(self.open_setup_check)
        bar.addWidget(self.setup_btn)
        self.addToolBar(Qt.TopToolBarArea, bar)

    def _build_center(self) -> None:
        # Central widget: trim bar (top) + piano roll (bottom, expanding)
        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)

        self.trim_bar = TrimBar(self.state, self)
        central_layout.addWidget(self.trim_bar)

        self.piano_roll = PianoRollView(self.state, self)
        # The roll is the elastic part of the window: it absorbs every pixel
        # gained or lost when the window is resized while the toolbar and
        # keyboard keep their natural heights.
        self.piano_roll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.piano_roll.setMinimumHeight(90)
        central_layout.addWidget(self.piano_roll, 1)

        self.setCentralWidget(central)

    def _build_library_dock(self) -> None:
        dock = QDockWidget("Library", self)
        dock.setObjectName("LibraryDock")
        dock.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea)
        panel = QWidget()
        panel.setObjectName("Sidebar")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        # Import option: a full band MIDI otherwise dumps bass, pads and drums
        # into the piano roll. Persisted in settings, on by default.
        self.piano_only_check = QCheckBox("Piano / Lead Only")
        self.piano_only_check.setToolTip(
            "Piano / Lead Instruments Only (Skip Drums & Backing). "
            "Drum tracks are always skipped when importing a MIDI file."
        )
        self.piano_only_check.setChecked(
            bool(getattr(self.state.settings, "midi_piano_only", True))
        )
        # No big blue focus frame in the sidebar; the list owns focus.
        self.piano_only_check.setAttribute(Qt.WA_MacShowFocusRect, False)
        self.piano_only_check.toggled.connect(self._on_midi_piano_only)
        layout.addWidget(self.piano_only_check)

        self.library_list = QListWidget()
        self.library_list.itemDoubleClicked.connect(self._open_library_item)
        # Selecting another song previews that song's own Song Style in the
        # side panel (without re-analyzing anything).
        self.library_list.currentItemChanged.connect(self._on_library_selection)
        # Drag to reorder; the order is persisted so it survives a restart.
        self.library_list.setDragDropMode(QAbstractItemView.InternalMove)
        self.library_list.setDefaultDropAction(Qt.MoveAction)
        self.library_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.library_list.customContextMenuRequested.connect(self._library_menu)
        self.library_list.model().rowsMoved.connect(self._on_library_reordered)
        layout.addWidget(self.library_list, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        for label, tip, slot in (
            ("Delete", "Delete the selected song from the library", self._delete_library_item),
            ("\u25b2", "Move the selected song up", lambda: self._move_library_item(-1)),
            ("\u25bc", "Move the selected song down", lambda: self._move_library_item(1)),
        ):
            button = QPushButton(label)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        layout.addLayout(buttons)

        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self._refresh_library)
        layout.addWidget(refresh)

        # Free MIDI sources: collapsed until wanted, so the sidebar stays clean.
        # The list wraps inside the dock, so the sidebar keeps its narrow width.
        self.sites_list = site_links_widget()
        self.sites_list.setMinimumWidth(0)
        # The rich-text labels (and the disclosure arrow) would otherwise
        # request their full natural width and blow the dock open.
        self.websites_body = QWidget()
        self.websites_body.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        body = QVBoxLayout(self.websites_body)
        body.setContentsMargins(0, 0, 0, 0)
        body.addWidget(self.sites_list)
        self.websites_section = CollapsibleSection(
            "Websites", self.websites_body, expanded=False
        )
        self.websites_section.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.websites_section.setToolTip("Free MIDI files to import")
        layout.addWidget(self.websites_section)
        # The list, not the import toggle, owns the initial focus so the
        # checkbox does not open with a focus ring around it.
        self.library_list.setFocus()
        dock.setWidget(panel)
        dock.setMinimumWidth(230)
        dock.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        self.addDockWidget(Qt.LeftDockWidgetArea, dock)

    def _build_inspector_dock(self) -> None:
        dock = QDockWidget("Analysis && Inspector", self)
        dock.setObjectName("InspectorDock")
        dock.setAllowedAreas(Qt.RightDockWidgetArea | Qt.LeftDockWidgetArea)
        tabs = QTabWidget()
        self.analysis_panel = AnalysisPanel(self.state, self)
        self.conflict_panel = ConflictPanel(self.state, self)
        self.inspector = Inspector(self.state, self)
        # Each page is tall on its own; a scroll area keeps the dock's minimum
        # height small so the window can actually shrink without clipping.
        tabs.addTab(self._scrollable(self.analysis_panel), "Analysis")
        tabs.addTab(self._scrollable(self.conflict_panel), "Conflicts")
        tabs.addTab(self._scrollable(self.inspector), "Inspector")
        # The diagnostic log lives here as a tab so the bottom dock stays a
        # clean, full-width keyboard.
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setObjectName("Log")
        tabs.addTab(self.log, "Log")
        dock.setWidget(tabs)
        dock.setMinimumWidth(310)
        dock.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        self.addDockWidget(Qt.RightDockWidgetArea, dock)

    def _scrollable(self, widget: QWidget) -> QScrollArea:
        """Wrap a tall side-panel page so it scrolls instead of setting a
        large minimum height for the whole window."""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        area.setWidget(widget)
        return area

    def _build_bottom_dock(self) -> None:
        dock = QDockWidget("Keyboard", self)
        dock.setObjectName("KeyboardDock")
        panel = QWidget()
        panel.setObjectName("BottomPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 8, 10, 10)
        self.keyboard = KeyboardWidget()
        # The key labels sit at the very bottom of the widget, so it must never
        # be squeezed. ``Fixed`` keeps the keyboard at its natural height while
        # the central roll absorbs all of the window's extra/removed height.
        self.keyboard.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        layout.addWidget(self.keyboard, 1)
        dock.setWidget(panel)
        # 120 px of keys + 18 px panel margins + the dock title bar. Keeping
        # this explicit prevents the bottom edge (and its labels) being clipped.
        dock.setMinimumHeight(self.keyboard.minimumHeight() + 56)
        dock.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.addDockWidget(Qt.BottomDockWidgetArea, dock)

    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("File")
        act_import = QAction("Import...", self)
        act_import.setShortcut(QKeySequence.Open)
        act_import.triggered.connect(self._open_source_panel)
        file_menu.addAction(act_import)

        act_export = QAction("Export macro...", self)
        act_export.setShortcut(QKeySequence("Ctrl+E"))
        act_export.triggered.connect(self._export)
        file_menu.addAction(act_export)

        file_menu.addSeparator()
        act_quit = QAction("Quit", self)
        act_quit.setShortcut(QKeySequence.Quit)
        act_quit.triggered.connect(self.close)
        file_menu.addAction(act_quit)

        help_menu = self.menuBar().addMenu("Help")
        act_setup = QAction("Setup Check...", self)
        act_setup.setShortcut(QKeySequence("Ctrl+Shift+D"))
        act_setup.triggered.connect(self.open_setup_check)
        help_menu.addAction(act_setup)
        act_ax = QAction("Check Accessibility permission", self)
        act_ax.triggered.connect(self._check_accessibility)
        help_menu.addAction(act_ax)

        # Panic stop: Esc / Cmd-.
        for seq in (QKeySequence(Qt.Key_Escape), QKeySequence("Ctrl+.")):
            shortcut = QShortcut(seq, self)
            shortcut.activated.connect(self._panic_stop)

    # --------------------------------------------------------------- signals
    def _wire_signals(self) -> None:
        t = self.transport
        t.eventFired.connect(self._on_event_fired)
        t.positionTick.connect(self.piano_roll.canvas.set_position)
        t.playingChanged.connect(self._on_playing_changed)
        t.statusMessage.connect(self._append_log)
        t.requestImport.connect(self._open_source_panel)
        t.requestSettings.connect(self._open_settings)
        t.target_combo.currentTextChanged.connect(self._on_target_changed)
        # The Play button (and every play hotkey) asks the window where the
        # configured start position currently is.
        t.set_start_provider(self._playback_start)
        # Stop rewinds the playhead to the song's start (or the Trim Start
        # when the Play-from setting is trim_start).
        t.set_rewind_provider(self._rewind_position)
        t.rewound.connect(self._rewind_playhead)

        self.keyboard.keyPressed.connect(self._on_keyboard_press)
        self.keyboard.keyReleased.connect(self._on_keyboard_release)
        self.inspector.previewRequested.connect(self._audition)
        self.analysis_panel.reanalyzeRequested.connect(self._reanalyze_current)
        self.analysis_panel.songStyleChanged.connect(self._on_song_style_changed)
        self.analysis_panel.fineTuneChanged.connect(self._persist_settings)
        self.analysis_panel.previewRequested.connect(self._toggle_preview)
        t.previewStateChanged.connect(self.analysis_panel.set_preview_active)
        self.state.pitchShiftChanged.connect(self._on_pitch_shift_changed)

        self._from_reset = False
        self._wire_trim()
        self._reset_trim_controls()

        self.state.logMessage.connect(self._append_log)
        self.state.libraryChanged.connect(self._refresh_library)
        self.state.scoreChanged.connect(lambda: self._append_log(
            f"Score: {self.state.score.title}" if self.state.score else "Score cleared"))
        self.state.scoreChanged.connect(self._close_preview_if_empty)

    def _close_preview_if_empty(self) -> None:
        """Stop the 5 s preview when its song is gone."""
        if self.state.score is None and self.transport.is_previewing:
            self.transport.stop_preview()

    def _wire_trim(self) -> None:
        """Keep the trim bar, the piano-roll markers and the Inspector in sync.

        One user edit crosses the window once, and a song edit never reads as
        a fresh trim (which used to snap the user's markers back to the song's
        edges). A trim control tells the roll where its marker goes; the roll
        only reports a handle the user drags, never a marker it was given.
        """
        canvas = self.piano_roll.canvas
        trim_bar = self.trim_bar
        inspector = self.inspector

        def bar_edit(start: float | None = None, end: float | None = None) -> None:
            if not getattr(self, "_from_reset", False):  # skip a reset echo
                canvas.set_trim_bounds(start=start, end=end)

        def inspector_edit(start: float | None = None,
                           end: float | None = None) -> None:
            if getattr(self, "_from_reset", False):
                return
            canvas.set_trim_bounds(start=start, end=end)
            trim_bar.set_trim_bounds(start, end)

        trim_bar.trimStartChanged.connect(lambda v: bar_edit(start=v))
        trim_bar.trimEndChanged.connect(lambda v: bar_edit(end=v))
        inspector.trimStartChanged.connect(lambda v: inspector_edit(start=v))
        inspector.trimEndChanged.connect(lambda v: inspector_edit(end=v))
        # A dragged handle -> trim bar and Inspector.
        canvas.trimStartChanged.connect(
            lambda v: self._show_trim(start=v, end=None))
        canvas.trimEndChanged.connect(
            lambda v: self._show_trim(start=None, end=v))
        # Every score change rewrites both controls (silently).
        self.state.scoreChanged.connect(self._reset_trim_controls)
        trim_bar.applyTrimRequested.connect(self._apply_trim)
        trim_bar.undoTrimRequested.connect(self._undo_trim)
        trim_bar.autoTrimRequested.connect(self._auto_trim)

    def _reset_trim_controls(self) -> None:
        """Show the roll's markers on both trim controls, silently.

        Writing spin boxes emits, and an echo would travel back to the roll as
        a user edit; showing the roll's own markers without those signals is
        what keeps one edit one edit (see :meth:`_wire_trim`).
        """
        start, end = self.piano_roll.canvas.trim_bounds()
        score = self.state.score
        if score is None or not score.notes:
            start = end = 0.0
        if start is None:
            start = 0.0  # both controls show the song's edges, never "none"
        self._from_reset = True
        try:
            self.trim_bar.set_trim_bounds(start, end)
            self.inspector.set_trim_bounds(start=start, end=end)
        finally:
            self._from_reset = False
        # The controls now show both edges; the roll shows the same.
        if self.piano_roll.canvas.trim_bounds() != (start, end):
            self.piano_roll.canvas.set_trim_bounds(start, end, emit=False)

    def _show_trim(self, start: float | None = None, end: float | None = None) -> None:
        """Show markers the piano roll reports -> trim bar and Inspector."""
        self.trim_bar.set_trim_bounds(start, end)
        self.inspector.set_trim_bounds(start=start, end=end)

    # --------------------------------------------------------------- helpers
    def _append_log(self, message: str) -> None:
        self.log.appendPlainText(message)

    def _panic_stop(self) -> None:
        self._stop_all_playback()

    def _stop_all_playback(self, *, rewind: bool = True) -> None:
        """Stop the transport plus both targets (synth and Quartz injector).

        ``rewind=True`` (Esc "stop all", panic stop, song switch, window
        close) is a full stop: the playhead goes back to the start and the
        paused position is forgotten. ``rewind=False`` is the F18 toggle's
        pause - same teardown and key release, but the playhead and the
        resume point freeze exactly where the song was.
        """
        if not hasattr(self, "transport"):
            return
        active = self.transport.target
        if rewind:
            self.transport.stop()
        else:
            self.transport.pause()
        # ``transport.stop``/``pause`` already stopped the selected target;
        # stop the other one too in case previews or a previous run left
        # voices/keys alive. This also releases every key the Roblox
        # injector still holds.
        for target in (self.internal, self.roblox):
            if target is active:
                continue
            try:
                target.stop()
            except Exception as exc:  # pragma: no cover - defensive
                self._append_log(f"could not stop {target.name}: {exc}")
        self.keyboard.clear_active()
        self._append_log("Stopped all playback - all keys released")

    def _on_event_fired(self, pitch: int, is_down: bool) -> None:
        self.keyboard.set_active(pitch, is_down)

    def _on_playing_changed(self, playing: bool) -> None:
        if playing:
            # Playback may start earlier than the current playhead (trim-start
            # or playhead modes); the monotonic cursor would otherwise refuse
            # to jump backwards, so force it to the resolved start.
            self.piano_roll.canvas.set_position(self._playback_start(), force=True)

    # ------------------------------------------------------------ on-screen
    def _on_keyboard_press(self, pitch: int) -> None:
        self.internal.note_on(_note_event(pitch))

    def _on_keyboard_release(self, pitch: int) -> None:
        self.internal.note_off(_note_event(pitch))

    def _audition(self, pitch: int) -> None:
        self.internal.preview(pitch)

    # -------------------------------------------------------------- hotkeys
    def _hotkey_specs(self) -> tuple[tuple[str, str], ...]:
        settings = self.state.settings
        return (
            ("play_selected", settings.play_selected_hotkey),
            ("stop_all", settings.stop_all_hotkey),
            ("play_toggle", settings.play_toggle_hotkey),
        )

    def _setup_hotkeys(self, *, prompt: bool = False) -> None:
        """(Re)install the global tap and the in-window fallback shortcuts."""
        from ..platform.hotkeys import GlobalHotkeys, binding_from_sequence

        if self._hotkeys is None:
            self._hotkeys = GlobalHotkeys(self)
            # Explicit queued connections: the tap thread must never run UI
            # code, even if a future receiver is a plain (non-QObject)
            # callable, which Qt would deliver directly on the caller's
            # thread. (_emit_hotkey/_emit_status already hop; this pins it.)
            self._hotkeys.triggered.connect(self._on_hotkey, Qt.QueuedConnection)
            self._hotkeys.status.connect(self._append_log, Qt.QueuedConnection)
        self._hotkeys.stop()

        for shortcut in self._hotkey_shortcuts:
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self._hotkey_shortcuts.clear()

        bindings = []
        for name, text in self._hotkey_specs():
            if not text:
                continue
            try:
                binding = binding_from_sequence(name, text)
            except ValueError as exc:
                self._append_log(f"Hotkey '{text}' disabled: {exc}")
                continue
            if binding is None:
                continue
            bindings.append(binding)
            shortcut = QShortcut(QKeySequence(text), self)
            shortcut.setContext(Qt.WindowShortcut)
            shortcut.activated.connect(lambda n=name: self._on_hotkey(n))
            self._hotkey_shortcuts.append(shortcut)

        self._hotkeys.set_bindings(bindings, prompt=prompt)

    def _suspend_hotkeys(self) -> None:
        """Stop global shortcuts while the Settings dialog records a new key."""
        if getattr(self, "_hotkeys", None) is not None:
            self._hotkeys.stop()
        for shortcut in self._hotkey_shortcuts:
            shortcut.setEnabled(False)

    def _on_hotkey(self, name: str) -> None:
        # A global tap and the in-window QShortcut can both fire for one press
        # when PianoForge is focused; ignore the duplicate.
        now = time.monotonic()
        if now - self._last_hotkey.get(name, 0.0) < 0.35:
            return
        self._last_hotkey[name] = now
        if name == "play_selected":
            self._play_selected_library()
        elif name == "stop_all":
            self._stop_all_playback()
        elif name == "play_toggle":
            self._toggle_playback()

    # ------------------------------------------------------------ trim actions
    # ``AppState.trim_song`` / ``undo_trim`` emit ``scoreChanged``, which resets
    # the trim bar, the piano-roll markers and the Inspector to the new song.
    def _apply_trim(self) -> None:
        start, end = self.trim_bar.trim_bounds()
        self._trim_to(start, end)

    def _undo_trim(self) -> None:
        self.state.undo_trim()
        self.piano_roll.canvas.apply_pending_trim_reset()
        self._reset_trim_controls()

    def _auto_trim(self) -> None:
        self._trim_to(*trim.auto_trim_bounds(self.state.score.notes))

    def _trim_to(self, start: float, end: float) -> None:
        """Crop the song to the trim bar's markers (Apply / Auto-trim)."""
        self.state.trim_song(start, end)
        self.piano_roll.canvas.apply_pending_trim_reset()
        self._reset_trim_controls()

    def _toggle_playback(self) -> None:
        """The F18 Play / Stop toggle: a true pause & resume.

        While playing it freezes the performance at the current timestamp
        (keys released, playhead left where it is); while paused it resumes
        from that exact timestamp - deliberately ignoring the configured
        Play-from setting, which only governs a fresh start (toolbar Play,
        F19). With nothing loaded at all it still offers to play whatever is
        selected in the Library.
        """
        if self.transport.is_playing:
            self._stop_all_playback(rewind=False)
            self._append_log("Paused - press the play/stop toggle to resume")
        elif self.state.events:
            self.transport.resume(origin="hotkey")
        else:
            self._play_selected_library()

    def _playback_start(self) -> float:
        """Resolve the configured playback start position to seconds."""
        if self.state.score is None:
            return 0.0
        return resolve_start_position(
            self.state.settings.playback_start,
            playhead=self.piano_roll.canvas.position(),
            trim_start=self.inspector.trim_start.value(),
            duration=self.state.score.duration,
        )

    def _rewind_position(self) -> float:
        """Where Stop/Esc rewind the playhead to (never the old playhead)."""
        if self.state.settings.playback_start == "trim_start":
            return resolve_start_position(
                "trim_start",
                trim_start=self.inspector.trim_start.value(),
                duration=self.state.score.duration if self.state.score else None,
            )
        return 0.0

    def _rewind_playhead(self, position: float) -> None:
        # The piano-roll cursor refuses to move left while a run is live;
        # a rewind is exactly the forced jump that guard exists for.
        self.piano_roll.canvas.set_position(position, force=True)

    def _play_selected_library(self) -> None:
        """Play the song selected in the Library sidebar (loading it if needed)."""
        item = self.library_list.currentItem()
        if item is not None:
            folder = Path(item.data(Qt.UserRole))
            if self.state.score is None or self.state.source_folder != folder:
                try:
                    self.state.load_from_library(folder)
                except (OSError, ValueError) as exc:
                    self._append_log(f"Could not load selected song: {exc}")
                    return
            self.library_list.setCurrentItem(item)
        if self.state.score is None or not self.state.events:
            self._append_log("Play selected: nothing is selected in the Library")
            return
        # A global hotkey is pressed from inside the game, so it uses the
        # separate (default 0 s) hotkey start delay.
        self.transport.play(origin="hotkey")

    # ---------------------------------------------------------- re-analysis
    def _reanalyze_current(self) -> None:
        """Re-run the full audio transcription on the saved source audio.

        The saved audio is what makes this possible without re-downloading a
        YouTube link or re-importing a file. Running it on a worker thread keeps
        the window responsive; an older entry with no saved audio gets a clear
        explanation instead of a silent failure.
        """
        if self.state.original is None:
            self._append_log("Re-analyze: no song is loaded")
            return
        audio = self.state.saved_audio_path()
        if audio is None:
            QMessageBox.information(
                self, "No saved audio",
                "This library song has no saved audio file, so it cannot be "
                "re-analyzed. Re-import the original audio or YouTube link to "
                "run the transcription again.",
            )
            self._append_log(
                "Re-analyze: this song has no saved audio file - re-import it"
            )
            return

        title = self.state.original.title
        source_ref = self.state.original.source_ref
        settings = self.state.settings.transcription

        def job():
            score = audio_io.audio_to_score(audio, title=title, settings=settings)
            if source_ref:
                score.source_ref = source_ref
            return score, b"", audio.name

        self._append_log(f"Re-analyzing '{title}' from saved audio...")
        self.analysis_panel.reanalyze_btn.setEnabled(False)
        worker = _ImportWorker(job, self)
        self._reanalyze_worker = worker
        worker.done.connect(self._on_reanalyzed)
        worker.failed.connect(self._on_reanalyze_failed)
        worker.start()

    def _on_reanalyzed(self, score, raw: bytes, name: str) -> None:
        self._reanalyze_worker = None
        self.analysis_panel.reanalyze_btn.setEnabled(True)
        self.state.apply_reanalysis(score)
        self._append_log(
            f"Re-analysis complete: {len(score.notes)} notes from '{name}'"
        )

    def _on_reanalyze_failed(self, message: str) -> None:
        self._reanalyze_worker = None
        self.analysis_panel.reanalyze_btn.setEnabled(True)
        self._append_log(f"Re-analyze failed: {message}")
        QMessageBox.warning(self, "Re-analysis failed", message)

    # ------------------------------------------------------------- targets
    def _on_target_changed(self, text: str) -> None:
        if text.startswith("Roblox"):
            if not self._check_accessibility():
                self.transport.target_combo.setCurrentText("Internal synth")
                return
            self.transport.set_target(self.roblox)
            self.state.settings.playback_target = "roblox"
            self._append_log("Playback target: Roblox (keystroke injection)")
        else:
            self.transport.set_target(self.internal)
            self.state.settings.playback_target = "internal"
            self._append_log("Playback target: internal synth")
        # If humanisation was on, switching to Roblox must remove the jitter
        # from the already-fitted score. This only refits when it matters.
        if self.state.settings.humanize and self.state.original is not None:
            self.state.refit()

    def _check_accessibility(self) -> bool:
        if self._macos.is_accessibility_trusted(prompt=True):
            return True
        QMessageBox.warning(self, "Accessibility permission required",
                            self._macos.accessibility_hint())
        return False

    # -------------------------------------------------------------- library
    def _refresh_library(self) -> None:
        self.library_list.clear()
        for entry in library.list_imports(self.state.library_root):
            item = QListWidgetItem(entry.display)
            item.setData(Qt.UserRole, str(entry.folder))
            item.setToolTip(f"{entry.source_ref}\n{entry.folder}")
            self.library_list.addItem(item)

    def _open_library_item(self, item: QListWidgetItem) -> None:
        folder = Path(item.data(Qt.UserRole))
        try:
            self.state.load_from_library(folder)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Open failed", str(exc))
            return
        # The state applies the song's saved Song Style; mirror it in the panel.
        self.analysis_panel.sync_song_style(self.state.song_style)

    def _on_library_selection(self, current: QListWidgetItem | None,
                              _previous=None) -> None:
        """Show the selected song's saved Song Style and pitch in the panel."""
        if current is None:
            return
        folder = current.data(Qt.UserRole)
        if folder is None:
            return
        try:
            style = library.load_song_style(Path(folder))
            pitch = library.load_pitch_shift(Path(folder))
        except OSError:
            style = library.DEFAULT_SONG_STYLE
            pitch = 0
        self.analysis_panel.sync_song_style(style)
        self.analysis_panel.sync_pitch_shift(pitch)

    def _on_pitch_shift_changed(self, semitones: int) -> None:
        """A per-song transpose was applied; nothing to re-transcribe."""
        if self.state.original is not None and getattr(
            self.state.original, "is_transcribed", False
        ):
            self._append_log(
                "Pitch shift applied live - no re-analysis needed.")

    def _on_song_style_changed(self, style_id: str) -> None:
        """Apply a manually picked Song Style to the loaded song.

        The preset is saved with the song and the score is refitted at once.
        When the preset also changes a transcription knob (merge gap, detector
        floor, frequency window...), the saved audio is transcribed again so
        the choice actually changes what is heard.
        """
        needs_retranscribe = self.state.set_song_style(style_id)
        if not needs_retranscribe or self.state.original is None:
            return
        if not self.state.original.is_transcribed:
            return
        if self.state.saved_audio_path() is None:
            self._append_log(
                "This song has no saved audio, so it was only refitted.")
            return
        if self._reanalyze_worker is not None:
            return  # a re-analysis is already running; it will pick the style up
        self._reanalyze_current()

    def _library_menu(self, pos) -> None:
        item = self.library_list.itemAt(pos)
        if item is None:
            return
        self.library_list.setCurrentItem(item)
        menu = QMenu(self)
        menu.addAction("Open", lambda: self._open_library_item(item))
        menu.addAction("Move Up", lambda: self._move_library_item(-1))
        menu.addAction("Move Down", lambda: self._move_library_item(1))
        menu.addSeparator()
        menu.addAction("Delete", self._delete_library_item)
        menu.exec(self.library_list.viewport().mapToGlobal(pos))

    def _move_library_item(self, delta: int) -> None:
        row = self.library_list.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < self.library_list.count():
            return
        item = self.library_list.takeItem(row)
        self.library_list.insertItem(target, item)
        self.library_list.setCurrentRow(target)
        self._save_library_order()

    def _delete_library_item(self) -> None:
        item = self.library_list.currentItem()
        if item is None:
            return
        folder = Path(item.data(Qt.UserRole))
        reply = QMessageBox.question(
            self, "Delete from library",
            f"Delete '{item.text()}'?\n\nThis removes PianoForge's saved copy, "
            f"not the original file.",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        try:
            library.delete_import(folder)
        except OSError as exc:
            QMessageBox.warning(self, "Delete failed", str(exc))
            return
        if self.state.source_folder == folder:
            self.state.clear()
        self._append_log(f"Deleted '{item.text()}' from library")
        self._refresh_library()

    def _on_library_reordered(self, *_args) -> None:
        # rowsMoved fires mid-move; persist on the next event-loop turn.
        QTimer.singleShot(0, self._save_library_order)

    def _save_library_order(self) -> None:
        folders = [
            self.library_list.item(i).data(Qt.UserRole)
            for i in range(self.library_list.count())
        ]
        try:
            library.save_order(self.state.library_root, folders)
        except OSError as exc:
            self._append_log(f"could not save library order: {exc}")

    # --------------------------------------------------------------- import
    def _open_source_panel(self) -> None:
        from ..platform import macos

        panel = SourcePanel(self.state.settings, macos.cache_dir(), self)
        panel.imported.connect(self._on_imported)
        panel.exec()
        # The dialog can flip the import filter; follow it in the sidebar (and
        # re-read a MIDI song that is already loaded).
        if self.piano_only_check.isChecked() != bool(self.state.settings.midi_piano_only):
            self.piano_only_check.setChecked(bool(self.state.settings.midi_piano_only))

    def _on_imported(self, score, raw: bytes, name: str) -> None:
        self.state.load_score(score, raw_bytes=raw or None, raw_name=name)
        self.piano_roll.canvas.apply_pending_trim_reset()
        self._reset_trim_controls()
        if self.state.original is not None and self.state.original.is_transcribed:
            self._append_log("Note: audio transcription is approximate - "
                             "review the piano roll before exporting.")

    # ------------------------------------------------------------ drag/drop
    def drop_event_path(self, mime) -> str | None:
        """The importable file a dropped payload carries, or ``None``."""
        if mime is None or not mime.hasUrls():
            return None
        return dropped_import_path(mime.urls())

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self.drop_event_path(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self.drop_event_path(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        path = self.drop_event_path(event.mimeData())
        if not path:
            super().dropEvent(event)
            return
        event.acceptProposedAction()
        self.import_file(path)

    def _on_midi_piano_only(self, checked: bool) -> None:
        """Apply the import filter now and remember it for the next import."""
        enabled = bool(checked)
        if not self.state.set_piano_only(enabled):
            box = self.piano_only_check
            blocked = box.blockSignals(True)
            box.setChecked(not enabled)
            box.blockSignals(blocked)
            self._append_log(
                "That MIDI has no piano or lead track left - keeping every "
                "non-drum track instead."
            )

    def import_file(self, path: str | Path) -> None:
        """Import a dropped (or picked) .mid/.midi/audio file into the Library.

        Files are read in place and copied into the library folder, so the
        original is never moved or modified.
        """
        path = Path(path)
        worker = self.import_worker
        if worker is not None and worker.is_running():
            self._append_log("An import is already running - wait for it to finish.")
            return
        self._append_log(f"Importing {path.name}...")
        self.import_worker = _ImportWorker(
            lambda: import_path(path, self.state.settings), self
        )
        self.import_worker.done.connect(self._on_dropped_imported)
        self.import_worker.failed.connect(self._on_dropped_import_failed)
        self.import_worker.start()

    def _on_dropped_imported(self, score, raw: bytes, name: str) -> None:
        self.import_worker = None
        self._on_imported(score, raw, name)

    def _on_dropped_import_failed(self, message: str) -> None:
        self.import_worker = None
        self._append_log(f"Import failed: {message}")
        QMessageBox.warning(self, "Import failed", message)

    # --------------------------------------------------------- setup check
    def open_setup_check(self) -> None:
        """Show what PianoForge needs from macOS, with one-click fixes."""
        SetupCheckDialog(self).exec()

    # ------------------------------------------------------------- preview
    def _toggle_preview(self) -> None:
        """Play / stop the 5 s internal-synth preview from Fine-Tune."""
        transport = self.transport
        if transport.is_previewing:
            transport.stop_preview()
            return
        transport.preview(start=self.preview_start())

    def preview_start(self) -> float:
        """Where "Preview 5s" begins: the playhead, or 0.0 at the end."""
        score = self.state.score
        if score is None or not score.notes:
            return 0.0
        playhead = float(self.piano_roll.canvas.position() or 0.0)
        if playhead >= score.duration - 0.01:
            return 0.0
        return max(0.0, playhead)
    # --------------------------------------------------------------- export
    def _export(self) -> None:
        if self.state.score is None:
            QMessageBox.information(self, "Nothing to export", "Import a score first.")
            return
        start = str(Path.home() / "Desktop")
        out_dir = QFileDialog.getExistingDirectory(self, "Choose export folder", start)
        if not out_dir:
            return
        s = self.state.settings
        kwargs = dict(
            name=self.state.score.title,
            write_json=s.export_json,
            write_events_txt=s.export_events_txt,
        )
        try:
            paths = macro.write_exports(self.state.score, self.state.events, out_dir, **kwargs)
        except ValueError as exc:
            reply = QMessageBox.warning(
                self, "Choreography validation failed",
                f"{exc}\n\nExport anyway (may mis-play in game)?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return
            paths = macro.write_exports(self.state.score, self.state.events,
                                        out_dir, force=True, **kwargs)
        self._append_log("Exported: " + ", ".join(p.name for p in paths))
        QMessageBox.information(self, "Export complete",
                                "Wrote:\n" + "\n".join(str(p) for p in paths))

    def _persist_settings(self) -> None:
        """Persist a live Fine-Tune change made in the Analysis panel."""
        try:
            save_settings(self.state.settings)
        except OSError as exc:
            self._append_log(f"could not save settings: {exc}")

    def _open_settings(self) -> None:
        # The tap must be paused while the dialog records a key sequence,
        # otherwise pressing the old shortcut would start/stop playback
        # instead of being captured.
        self._suspend_hotkeys()
        dialog = SettingsDialog(self.state.settings, self)
        accepted = bool(dialog.exec())
        if accepted:
            try:
                save_settings(self.state.settings)
            except OSError as exc:
                self._append_log(f"could not save settings: {exc}")
            self._append_log("Settings updated")
        self._setup_hotkeys(prompt=accepted)

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        # Window hidden (e.g., Cmd+H, or another app fullscreened over us)
        self._pause_visual_updates()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._stop_all_playback()
        if getattr(self, "_hotkeys", None) is not None:
            self._hotkeys.stop()
        super().closeEvent(event)
