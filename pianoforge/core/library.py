"""Local import library: one folder per import holding ``score.json`` plus the
raw source media, so projects can be reopened without re-fetching.

Each folder also carries a small ``meta.json`` with per-song choices that must
survive a restart but are not part of the score itself: the "Song Style" preset
and the "Pitch / Octave Shift" the user transposed that song by.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from .models import Score
from .range_fit import PITCH_SHIFT_LIMIT

_SLUG = re.compile(r"[^A-Za-z0-9._-]+")
SCORE_FILE = "score.json"
#: Per-song settings that are not note data (currently the Song Style preset).
META_FILE = "meta.json"
#: The Song Style every song uses until the user picks another one.
DEFAULT_SONG_STYLE = "piano_cover"
#: The unfitted source transcription, kept alongside ``score.json`` so a song
#: can be re-analyzed without losing the original the user imported.
ORIGINAL_FILE = "original.json"
#: The fitted working score (range-fitted, thinned and de-conflicted), stored
#: next to the imported ``original.json`` so reopening a song from the sidebar
#: does not have to re-run the whole fit - a minute-long dense MIDI took over a
#: second (and, before the fix, hung the window forever).
FITTED_FILE = "fitted.json"
#: Bump when the fit pipeline changes, so an old cache is never reused.
FIT_VERSION = 2
RAW_DIR = "source"
#: File holding the user's manual sidebar order (a JSON list of folder names).
ORDER_FILE = "order.json"


def default_library_root() -> Path:
    override = os.environ.get("PIANOFORGE_LIBRARY")
    if override:
        return Path(override)
    return Path.home() / "Library" / "Application Support" / "PianoForge" / "Library"


def slugify(text: str) -> str:
    cleaned = _SLUG.sub("-", text.strip()).strip("-")
    return cleaned or "untitled"


@dataclass
class ImportEntry:
    folder: Path
    title: str
    source_kind: str
    source_ref: str
    modified: float

    @property
    def display(self) -> str:
        tag = "" if self.source_kind == "midi" else " (approx)"
        return f"{self.title}{tag}"


def create_import(
    root: str | os.PathLike,
    score: Score,
    *,
    raw_bytes: bytes | None = None,
    raw_name: str | None = None,
) -> Path:
    """Create a new library folder for ``score``; returns the folder path."""
    root = Path(root)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = root / f"{stamp}_{slugify(score.title)}"
    folder.mkdir(parents=True, exist_ok=True)

    if raw_bytes is not None:
        src = folder / RAW_DIR
        src.mkdir(exist_ok=True)
        (src / (raw_name or "source.bin")).write_bytes(raw_bytes)

    save_score(folder, score)
    save_original(folder, score)
    return folder


def save_score(folder: str | os.PathLike, score: Score) -> Path:
    path = Path(folder) / SCORE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(score.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def save_original(folder: str | os.PathLike, score: Score) -> Path:
    """Write the unfitted ``original.json`` next to ``score.json``."""
    path = Path(folder) / ORIGINAL_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(score.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def source_audio_path(folder: str | os.PathLike) -> Path | None:
    """Return the saved source audio in ``folder/source`` (newest first).

    New imports keep the downloaded/decoded audio here so a song can be fully
    re-transcribed later. Returns ``None`` for older entries that do not have a
    saved audio file.
    """
    src = Path(folder) / RAW_DIR
    if not src.is_dir():
        return None
    from .audio_io import SUPPORTED_AUDIO

    audio = [
        p for p in src.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_AUDIO
    ]
    if not audio:
        return None
    return max(audio, key=lambda p: p.stat().st_mtime)


#: Raw MIDI file types kept under ``source/`` by a direct .mid import.
MIDI_EXTENSIONS = (".mid", ".midi")


def source_midi_path(folder: str | os.PathLike) -> Path | None:
    """The saved raw MIDI in ``folder/source`` (newest first), if any."""
    src = Path(folder) / RAW_DIR
    if not src.is_dir():
        return None
    files = [
        p for p in src.iterdir()
        if p.is_file() and p.suffix.lower() in MIDI_EXTENSIONS
    ]
    if not files:
        return None
    return max(files, key=lambda p: p.stat().st_mtime)


def _meta_path(folder: str | os.PathLike) -> Path:
    return Path(folder) / META_FILE


def load_meta(folder: str | os.PathLike) -> dict:
    """Return this import's ``meta.json`` (an empty dict when missing/broken)."""
    path = _meta_path(folder)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_meta(folder: str | os.PathLike, values: dict) -> Path:
    """Merge ``values`` into this import's ``meta.json`` and return its path."""
    path = _meta_path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = load_meta(folder)
    data.update(values)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    return path


def load_song_style(folder: str | os.PathLike) -> str:
    """The Song Style saved for this song (Piano Cover for older imports)."""
    value = load_meta(folder).get("song_style")
    return value if isinstance(value, str) and value else DEFAULT_SONG_STYLE


def save_song_style(folder: str | os.PathLike, style: str) -> Path:
    """Persist the Song Style preset chosen for this song."""
    return save_meta(folder, {"song_style": str(style)})


def load_pitch_shift(folder: str | os.PathLike) -> int:
    """Whole-song transpose (semitones) saved for this song; 0 when unset."""
    value = load_meta(folder).get("pitch_shift", 0)
    try:
        shift = int(value)
    except (TypeError, ValueError):
        return 0
    limit = PITCH_SHIFT_LIMIT
    return max(-limit, min(limit, shift))


def save_pitch_shift(folder: str | os.PathLike, semitones: int) -> Path:
    """Persist the Pitch / Octave Shift chosen for this song."""
    return save_meta(folder, {"pitch_shift": int(semitones)})


def fit_key(folder: str | os.PathLike, values: dict) -> str:
    """Cache key for a fitted score: the source file plus the fit settings."""
    path = Path(folder) / SCORE_FILE
    try:
        stat = path.stat()
        signature = f"{stat.st_mtime_ns}:{stat.st_size}"
    except OSError:
        signature = "missing"
    payload = json.dumps({"v": FIT_VERSION, "source": signature,
                          "values": values}, sort_keys=True,
                         default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def save_fitted(folder: str | os.PathLike, score: Score, key: str) -> Path:
    """Store the fitted working score and the key that produced it."""
    path = Path(folder) / FITTED_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(score.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    save_meta(folder, {"fit_key": key})
    return path


def load_fitted(folder: str | os.PathLike, key: str) -> Score | None:
    """The cached fitted score for ``key``, or ``None`` when it is stale."""
    if load_meta(folder).get("fit_key") != key:
        return None
    path = Path(folder) / FITTED_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Score.from_dict(data)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def load_score(folder: str | os.PathLike) -> Score:
    path = Path(folder) / SCORE_FILE
    return Score.from_dict(json.loads(path.read_text(encoding="utf-8")))


def delete_import(folder: str | os.PathLike) -> None:
    """Remove a library entry (its whole import folder) from disk."""
    path = Path(folder)
    if path.is_dir():
        shutil.rmtree(path)


def _order_path(root: str | os.PathLike) -> Path:
    return Path(root) / ORDER_FILE


def load_order(root: str | os.PathLike) -> list[str]:
    """Return the saved sidebar order as a list of folder names."""
    path = _order_path(root)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, list):
        return [str(name) for name in data]
    return []


def save_order(root: str | os.PathLike, folders) -> None:
    """Persist a manual sidebar order (folders, in display order)."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    names = [Path(f).name for f in folders]
    _order_path(root).write_text(
        json.dumps(names, ensure_ascii=False, indent=2), encoding="utf-8")


def list_imports(root: str | os.PathLike) -> list[ImportEntry]:
    root = Path(root)
    if not root.exists():
        return []
    entries: list[ImportEntry] = []
    for child in sorted(root.iterdir()):
        score_file = child / SCORE_FILE
        if not score_file.is_file():
            continue
        try:
            data = json.loads(score_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        entries.append(ImportEntry(
            folder=child,
            title=str(data.get("title", child.name)),
            source_kind=str(data.get("source_kind", "midi")),
            source_ref=str(data.get("source_ref", "")),
            modified=score_file.stat().st_mtime,
        ))
    # Honour any saved manual order first (by rank), then newest-first for
    # anything not in it (e.g. a freshly imported song).
    order = load_order(root)
    rank = {name: i for i, name in enumerate(order)}
    entries.sort(key=lambda e: (rank.get(e.folder.name, len(rank)), -e.modified))
    return entries
