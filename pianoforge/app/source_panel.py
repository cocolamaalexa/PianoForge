"""Source panel: import a MuseScore URL, YouTube URL or local file.

Network fetching and audio transcription run on a worker thread so the UI
stays responsive; a drag-and-drop zone accepts files directly.
"""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from ..core import audio_io, midi_io, musescore
from ..core.models import Score
from .settings import AppSettings, save_settings

#: Extensions accepted by the import dialog, the window drop zone and the
#: import job (MIDI scores plus the audio formats the pipeline can decode).
MIDI_EXT = {".mid", ".midi"}
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac", ".opus"}
IMPORT_EXT = MIDI_EXT | AUDIO_EXT

#: Qt file-dialog filter covering every importable file.
IMPORT_FILTER = (
    "Scores & audio (*.mid *.midi *.wav *.mp3 *.m4a *.flac *.ogg);;"
    "MIDI (*.mid *.midi);;"
    "Audio (*.wav *.mp3 *.m4a *.flac *.ogg *.aac *.opus);;"
    "All files (*)"
)


def is_import_path(path: str | Path) -> bool:
    """Whether ``path`` is a file type the import pipeline understands."""
    return Path(path).suffix.lower() in IMPORT_EXT


def dropped_import_path(urls) -> str | None:
    """The first importable local file among dragged ``urls`` (or None)."""
    for url in urls or ():
        if not url.isLocalFile():
            continue
        path = url.toLocalFile()
        if path and is_import_path(path):
            return path
    return None


def import_path(path: str | Path, settings: AppSettings) -> tuple[Score, bytes, str]:
    """Synchronously import a local MIDI or audio file into a Score."""
    path = Path(path)
    ext = path.suffix.lower()
    raw = path.read_bytes()
    if ext in MIDI_EXT:
        score = midi_io.parse_midi(
            raw,
            title=path.stem,
            source_ref=str(path),
            piano_only=getattr(settings, "midi_piano_only", False),
        )
        # Exact material: nothing is transcribed, so the audio-only knobs
        # (drums, merge gaps, confidence) have no effect on it.
        return score, raw, path.name
    if ext not in AUDIO_EXT:
        raise ValueError(
            f"unsupported file type '{ext or path.name}' - import a .mid, "
            f".midi, .wav, .mp3, .m4a or .flac file"
        )
    score = audio_io.audio_to_score(path, settings=settings.transcription)
    return score, raw, path.name


def import_url(url: str, settings: AppSettings, cache_dir: Path) -> tuple[Score, bytes, str]:
    """Synchronously import a MuseScore or YouTube URL into a Score."""
    if audio_io.is_youtube_url(url):
        work = cache_dir / "youtube"
        score, wav = audio_io.youtube_to_score(
            url, work_dir=work, settings=settings.transcription
        )
        return score, wav.read_bytes() if wav.exists() else b"", wav.name
    raw = musescore.fetch_from_url(url, cache_dir=cache_dir / "musescore")
    score = midi_io.parse_midi(
        raw,
        title=f"musescore_{musescore.extract_score_id(url)}",
        source_ref=url,
        piano_only=getattr(settings, "midi_piano_only", False),
    )
    return score, raw, "source.mid"


class _ImportWorker(QObject):
    """Runs an import job off the GUI thread.

    This deliberately uses a plain daemon thread rather than ``QThread``. A
    ``QThread`` that is still running when its ``QObject`` parent is destroyed
    makes Qt abort the whole process at shutdown with "QThread: Destroyed
    while thread is still running" - so closing the dialog mid-download used
    to take the whole app down with it. A daemon thread simply stops with the
    process, and the result is delivered back through a queued signal.
    """

    done = Signal(object, bytes, str)
    failed = Signal(str)

    def __init__(self, job, parent=None) -> None:
        super().__init__(parent)
        self._job = job
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def is_running(self) -> bool:
        return self._thread.is_alive()

    def _run(self) -> None:
        try:
            score, raw, name = self._job()
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI
            self._emit(self.failed, str(exc))
            return
        self._emit(self.done, score, raw, name)

    def _emit(self, signal, *args) -> None:
        """Emit a result, tolerating a dialog that closed meanwhile."""
        try:
            signal.emit(*args)
        except RuntimeError:
            # The owning dialog was destroyed while the job was in flight.
            pass


class SourcePanel(QDialog):
    """Import dialog with URL entry, file browse and drag-and-drop."""

    imported = Signal(object, bytes, str)  # Score, raw bytes, raw name

    def __init__(self, settings: AppSettings, cache_dir: Path, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Import")
        self.setAcceptDrops(True)
        self._settings = settings
        self._cache = Path(cache_dir)
        self._worker: _ImportWorker | None = None

        root = QVBoxLayout(self)
        root.addWidget(QLabel("MuseScore URL, YouTube URL, or a local MIDI/audio file:"))

        row = QHBoxLayout()
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://musescore.com/... or https://youtu.be/...")
        self.url.returnPressed.connect(self._fetch_url)
        row.addWidget(self.url)
        self.fetch_btn = QPushButton("Fetch URL")
        self.fetch_btn.clicked.connect(self._fetch_url)
        row.addWidget(self.fetch_btn)
        root.addLayout(row)

        row2 = QHBoxLayout()
        self.open_btn = QPushButton("Open File...")
        self.open_btn.clicked.connect(self._open_file)
        row2.addWidget(self.open_btn)
        root.addLayout(row2)

        self.drop_hint = QLabel(
            "...or drop a MIDI (.mid, .midi) or audio (.wav, .mp3, .m4a, "
            ".flac) file here - or anywhere on the main window"
        )
        self.drop_hint.setWordWrap(True)
        self.drop_hint.setAlignment(Qt.AlignCenter)
        root.addWidget(self.drop_hint)

        # Full band arrangements import as a thicket of bass, pads and drums.
        # Drums are always skipped; this also drops the backing instruments.
        self.piano_only = QCheckBox(
            "Piano / Lead Instruments Only (Skip Drums && Backing)"
        )
        self.piano_only.setChecked(bool(getattr(settings, "midi_piano_only", True)))
        self.piano_only.setToolTip(
            "Keep only General MIDI pianos (and a lead instrument when the "
            "file has no piano track). Drum tracks are always skipped."
        )
        self.piano_only.toggled.connect(self._on_piano_only)
        root.addWidget(self.piano_only)

        self.status = QLabel("Ready")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        root.addWidget(close)

    # --------------------------------------------------------------- actions
    def _open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open score or audio", "", IMPORT_FILTER,
        )
        if path:
            self._start(lambda: import_path(path, self._settings), f"Importing {Path(path).name}")

    def _fetch_url(self) -> None:
        url = self.url.text().strip()
        if not url:
            return
        self._start(lambda: import_url(url, self._settings, self._cache), f"Fetching {url}")

    def _start(self, job, label: str) -> None:
        if self._worker is not None and self._worker.is_running():
            return
        self.status.setText(label + "...")
        self._set_busy(True)
        self._worker = _ImportWorker(job, self)
        self._worker.done.connect(self._on_done)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_piano_only(self, checked: bool) -> None:
        self._settings.midi_piano_only = bool(checked)
        try:
            save_settings(self._settings)
        except OSError:  # pragma: no cover - read-only home
            pass

    def _set_busy(self, busy: bool) -> None:
        for w in (self.fetch_btn, self.open_btn, self.url, self.piano_only):
            w.setEnabled(not busy)

    def _on_done(self, score: Score, raw: bytes, name: str) -> None:
        self._set_busy(False)
        self.status.setText(f"Imported '{score.title}' ({len(score.notes)} notes)")
        self.imported.emit(score, raw, name)
        self.accept()

    def _on_failed(self, message: str) -> None:
        self._set_busy(False)
        self.status.setText(f"Failed: {message}")

    # ------------------------------------------------------------ drag/drop
    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if dropped_import_path(event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        path = dropped_import_path(event.mimeData().urls())
        if path:
            self._start(lambda: import_path(path, self._settings),
                        f"Importing {Path(path).name}")

    # -------------------------------------------------------------- closing
    def closeEvent(self, event) -> None:  # noqa: N802
        # Detach from an in-flight job: a download that finishes after the
        # dialog closed must not touch widgets that are being destroyed.
        worker = self._worker
        if worker is not None:
            for signal in (worker.done, worker.failed):
                try:
                    signal.disconnect()
                except (RuntimeError, TypeError):
                    pass
        super().closeEvent(event)
