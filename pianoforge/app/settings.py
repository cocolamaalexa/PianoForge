"""Application preferences and the dialog that edits them.

The dialog is deliberately small and non-technical: it only covers *global*
behaviour (where playback starts, the Roblox countdown) and the system-wide
keybinds. Everything that shapes the sound of a song - note density, ghost and
overtone cleanup, repeat spacing, drum removal - lives in the Analysis panel's
**Song Style** and **Fine-Tune (Advanced)** controls, right next to the song it
affects, so tweaking never means opening Settings.

Every field (including the transcription and range-fitting knobs that no longer
have a widget) is still part of :class:`AppSettings` and its JSON, so presets,
per-song styles and older settings files keep working.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QKeySequenceEdit,
    QLabel,
    QMessageBox,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..core import simplify as simplify_core
from ..core.audio_io import TranscribeSettings

#: File written next to the import library in Application Support.
SETTINGS_FILE = "settings.json"

#: Where playback starts when Play (or a Play hotkey) is invoked. The first
#: item of each pair is the value persisted in ``settings.json``. There is
#: deliberately no "playhead" option: resuming from a paused position is the
#: F18 play/stop toggle's own job (Transport.pause/resume), while Play always
#: starts cleanly. A saved "playhead" value migrates to "beginning".
PLAYBACK_START_MODES = (
    ("beginning", "Beginning (0.0s)"),
    ("trim_start", "Trim start"),
)
_PLAYBACK_START_VALUES = {value for value, _label in PLAYBACK_START_MODES}

#: Note-thinning presets shown in Settings and the Analysis panel. The value is
#: persisted in ``settings.json``; the label comes from the core profile.
ARRANGEMENT_PRESETS = tuple(
    (key, simplify_core.DENSITY_PROFILES[key].label)
    for key in simplify_core.DENSITY_PRESET_ORDER
)
_ARRANGEMENT_VALUES = {value for value, _label in ARRANGEMENT_PRESETS}


def _clamp_float(value, lo: float, hi: float, default: float) -> float:
    """Coerce ``value`` to a float inside ``[lo, hi]`` (or ``default``)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, number))


@dataclass
class AppSettings:
    """Mutable bundle of every user-tweakable preference."""

    # --- transcription (Path B) ---
    transcription: TranscribeSettings = field(default_factory=TranscribeSettings)
    # --- range fitting ---
    fit_fold: bool = True
    fit_transpose: bool = False
    #: Opt-in white-key re-centre. **Off by default**: the Advanced keyboard has
    #: all 61 chromatic keys, so moving a song onto white keys only changes its
    #: key (a Bb minor song became C / A minor) and adds chromatic clashes.
    #: Songs now play at their original pitch; this is a manual extra.
    fit_white_keys: bool = False
    fit_trim_sustains: bool = True
    fit_revoice: bool = True
    fit_dedupe: bool = True
    # --- note thinning ---
    simplify: bool = True
    #: Version of the arrangement defaults (never presented in the UI). It
    #: lets an existing ``settings.json` be migrated exactly once when those
    #: defaults change; see :func:`load_settings`.
    defaults_version: int = 3
    #: How aggressively audio material is thinned. One of
    #: :data:`ARRANGEMENT_PRESETS`; ``balanced`` is the natural default.
    arrangement_density: str = simplify_core.DEFAULT_DENSITY
    max_polyphony: int = 12
    #: Remove quiet, short blips from transcribed (audio) material.
    remove_ghosts: bool = True
    #: Silence enforced before a same-pitch re-strike on transcribed material,
    #: so Roblox's per-frame keyboard scan always sees the release. In ms.
    restrike_gap_ms: float = 30.0
    # --- import ---
    #: Keep only piano / lead material when importing a MIDI file. Drum tracks
    #: are always skipped; with this on, backing instruments (bass, strings,
    #: pads, sound effects) are dropped too. Off imports every non-drum track.
    midi_piano_only: bool = True
    # --- collision solver ---
    auto_resolve: bool = True
    #: How a white key and its own sharp that share one physical key are
    #: separated. ``offset_black`` keeps the white note's full length.
    white_strategy: str = "offset_black"
    black_strategy: str = "offset_black"
    # --- grooviness ---
    humanize: bool = False
    # --- export ---
    export_json: bool = False
    export_events_txt: bool = False
    # --- playback ---
    playback_target: str = "internal"  # 'internal' | 'roblox'
    #: 'beginning' | 'playhead' | 'trim_start'
    playback_start: str = "beginning"
    #: Roblox keystroke countdown. The toolbar Play button waits by default so
    #: the user can switch to the game window; a global hotkey is normally
    #: pressed while already in-game, so it starts immediately.
    roblox_start_delay_toolbar: float = 3.0
    roblox_start_delay_hotkey: float = 0.0
    # --- global keybinds (Qt portable text, e.g. "Ctrl+Shift+P") ---
    play_selected_hotkey: str = "Ctrl+Shift+P"
    stop_all_hotkey: str = "Ctrl+Shift+Escape"
    #: One key that starts playback when stopped and stops it when playing.
    play_toggle_hotkey: str = ""

    def clone(self) -> "AppSettings":
        return replace(self, transcription=replace(self.transcription))


def apply_arrangement_preset(settings: AppSettings, preset: str) -> str:
    """Apply a density preset to ``settings`` and return its canonical id.

    This is a one-click starting point, not a lock: it writes the preset's
    polyphony cap, ghost thresholds and harmonic cleanup into the normal
    settings fields, which the user can still tweak afterwards. The re-strike
    gap and every playback/export preference are deliberately left alone, so
    Roblox repeats keep their release gap regardless of preset.
    """
    if preset not in simplify_core.DENSITY_PROFILES:
        preset = simplify_core.DEFAULT_DENSITY
    profile = simplify_core.DENSITY_PROFILES[preset]
    settings.arrangement_density = preset
    settings.max_polyphony = profile.max_polyphony
    settings.remove_ghosts = profile.remove_ghosts
    t = settings.transcription
    t.ghost_velocity_ratio = profile.ghost_velocity_ratio
    t.ghost_max_duration = profile.ghost_max_duration
    t.suppress_harmonics = profile.suppress_harmonics
    t.harmonic_ratio = profile.harmonic_ratio
    t.harmonic_max_duration = profile.harmonic_max_duration
    return preset


@dataclass(frozen=True)
class SongStyle:
    """A complete, one-click recipe for turning a song into a playable macro.

    Each preset bundles the transcription, clean-up and polyphony knobs that
    belong together for one kind of source material. They are applied to the
    ordinary settings fields (never to a hidden parallel state), so the user
    can still open Settings and fine-tune anything a preset wrote.
    """

    id: str
    label: str
    description: str
    # --- transcription (needs the source audio to be read again) ---
    merge_gap: float
    min_duration: float
    min_note_length: float
    suppress_percussion: bool
    min_frequency: float
    max_frequency: float
    # --- arrangement clean-up (applies on refit alone) ---
    max_polyphony: int
    remove_ghosts: bool
    ghost_velocity_ratio: float
    ghost_max_duration: float
    suppress_harmonics: bool
    harmonic_ratio: float
    harmonic_max_duration: float
    restrike_gap_ms: float


#: Presets shown in the right-hand "Song Style" selector, best first.
SONG_STYLES: tuple[SongStyle, ...] = (
    SongStyle(
        id="piano_cover",
        label="Piano Cover (Default)",
        description=(
            "Best for real piano covers and tutorials. Keeps the hammer "
            "attack, clears quiet harmonic clutter and plays a natural "
            "two-hand arrangement."
        ),
        merge_gap=0.04,
        min_duration=0.04,
        min_note_length=0.045,
        suppress_percussion=False,
        min_frequency=32.70,
        max_frequency=2093.0,
        max_polyphony=10,
        remove_ghosts=True,
        ghost_velocity_ratio=0.35,
        ghost_max_duration=0.08,
        suppress_harmonics=True,
        harmonic_ratio=0.35,
        harmonic_max_duration=0.09,
        restrike_gap_ms=30.0,
    ),
    SongStyle(
        id="fast",
        label="Fast / Virtuoso",
        description=(
            "For dense, fast playing (Rush E, Billie Jean). Separates "
            "machine-gun repeats, keeps the melody and bass of every chord "
            "and never fuses two strikes into one."
        ),
        merge_gap=0.02,
        min_duration=0.03,
        min_note_length=0.03,
        suppress_percussion=False,
        min_frequency=32.70,
        max_frequency=2093.0,
        max_polyphony=6,
        remove_ghosts=True,
        ghost_velocity_ratio=0.35,
        ghost_max_duration=0.08,
        suppress_harmonics=True,
        harmonic_ratio=0.35,
        harmonic_max_duration=0.09,
        restrike_gap_ms=22.0,
    ),
    SongStyle(
        id="full_song",
        label="Full Song / Vocals & Drums",
        description=(
            "For official tracks with vocals and drums. Removes drums and "
            "low rumble, narrows the focus to the melody register and keeps "
            "the song from sounding like a wall of notes."
        ),
        merge_gap=0.04,
        min_duration=0.04,
        min_note_length=0.045,
        suppress_percussion=True,
        min_frequency=65.0,
        max_frequency=2200.0,
        max_polyphony=6,
        remove_ghosts=True,
        ghost_velocity_ratio=0.45,
        ghost_max_duration=0.10,
        suppress_harmonics=True,
        harmonic_ratio=0.45,
        harmonic_max_duration=0.10,
        restrike_gap_ms=30.0,
    ),
    SongStyle(
        id="rich",
        label="Rich / Unfiltered",
        description=(
            "For complex classical or multi-instrumental pieces. Keeps almost "
            "every detected note and disables the clean-up passes, for the "
            "fullest (and busiest) result."
        ),
        merge_gap=0.035,
        min_duration=0.04,
        min_note_length=0.035,
        suppress_percussion=False,
        min_frequency=32.70,
        max_frequency=2093.0,
        max_polyphony=20,
        remove_ghosts=False,
        ghost_velocity_ratio=0.18,
        ghost_max_duration=0.05,
        suppress_harmonics=False,
        harmonic_ratio=0.25,
        harmonic_max_duration=0.07,
        restrike_gap_ms=30.0,
    ),
)

SONG_STYLE_ORDER: tuple[str, ...] = tuple(style.id for style in SONG_STYLES)
DEFAULT_SONG_STYLE = "piano_cover"


def song_style(style_id: str) -> SongStyle:
    """Return the preset with that id (Piano Cover for unknown ids)."""
    for style in SONG_STYLES:
        if style.id == style_id:
            return style
    return SONG_STYLES[0]


def song_style_label(style_id: str) -> str:
    return song_style(style_id).label


#: Transcription knobs a Song Style owns. Changing one of these means the saved
#: audio has to be read again for the preset to actually take effect.
TRANSCRIPTION_STYLE_FIELDS = (
    "merge_gap",
    "min_duration",
    "min_note_length",
    "suppress_percussion",
    "min_frequency",
    "max_frequency",
)


def apply_song_style(settings: AppSettings, style_id: str) -> tuple[str, bool]:
    """Apply a Song Style preset; return (canonical_id, needs_retranscribe).

    The returned flag is True when a transcription knob actually changed - then
    the saved source audio must be read again for the preset to hear any
    difference. A pure arrangement change only needs a refit.
    """
    style = song_style(style_id)
    t = settings.transcription
    before = tuple(getattr(t, name) for name in TRANSCRIPTION_STYLE_FIELDS)

    t.merge_gap = style.merge_gap
    t.min_duration = style.min_duration
    t.min_note_length = style.min_note_length
    t.suppress_percussion = style.suppress_percussion
    t.min_frequency = style.min_frequency
    t.max_frequency = style.max_frequency
    settings.max_polyphony = style.max_polyphony
    settings.remove_ghosts = style.remove_ghosts
    settings.restrike_gap_ms = style.restrike_gap_ms
    t.ghost_velocity_ratio = style.ghost_velocity_ratio
    t.ghost_max_duration = style.ghost_max_duration
    t.suppress_harmonics = style.suppress_harmonics
    t.harmonic_ratio = style.harmonic_ratio
    t.harmonic_max_duration = style.harmonic_max_duration

    after = tuple(getattr(t, name) for name in TRANSCRIPTION_STYLE_FIELDS)
    return style.id, before != after


def _settings_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    from ..platform import macos

    return macos.app_support_dir() / SETTINGS_FILE


def load_settings(path: str | Path | None = None) -> AppSettings:
    """Load preferences from the app-support ``settings.json``.

    A missing or malformed file simply yields the defaults, and unknown keys
    are ignored so an older build can always open a newer settings file.
    """
    settings = AppSettings()
    source = _settings_path(path)
    if not source.is_file():
        return settings
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return settings
    if not isinstance(data, dict):
        return settings

    trans_data = data.get("transcription")
    if isinstance(trans_data, dict):
        valid = {f.name for f in fields(TranscribeSettings)}
        for name in valid:
            if name in trans_data:
                try:
                    setattr(settings.transcription, name, trans_data[name])
                except (TypeError, ValueError):
                    pass

    for spec in fields(AppSettings):
        name = spec.name
        if name == "transcription" or name not in data:
            continue
        try:
            setattr(settings, name, data[name])
        except (TypeError, ValueError):
            pass
    if settings.playback_start == "playhead":
        # Migration: resuming from the playhead is now the F18 toggle's own
        # pause/resume job, so the Play-from setting loses "playhead" and
        # Play always starts cleanly ("trim_start" is a deliberate choice
        # and is kept).
        settings.playback_start = "beginning"
    if settings.playback_start not in _PLAYBACK_START_VALUES:
        settings.playback_start = "beginning"
    # One-time migration to the "original pitch" defaults (v2): a file written
    # by an older build has the former defaults baked in - audio pushed onto
    # white keys (which transposed whole songs out of their real key), a
    # split-white collision fix that chopped sustained white notes, and HPSS
    # drum removal, which stripped real piano hammer attacks. Those three are
    # only reset on the first load after upgrading; every later choice the
    # user makes is preserved.
    if int(_clamp_float(data.get("defaults_version", 1), 0, 99, 1)) < 2:
        settings.fit_white_keys = False
        settings.white_strategy = "offset_black"
        settings.transcription.suppress_percussion = False
        settings.defaults_version = 2
    # v3: a 60 ms frame-merge gap welded two deliberate fast strikes into one
    # long note. Tighten it once on upgrade (the new Song Style presets write
    # it explicitly afterwards, so only a legacy file needs the reset).
    if int(_clamp_float(data.get("defaults_version", 1), 0, 99, 1)) < 3:
        settings.transcription.merge_gap = 0.04
        settings.defaults_version = 3
    stored_density = data.get("arrangement_density")
    if stored_density not in _ARRANGEMENT_VALUES:
        settings.arrangement_density = simplify_core.DEFAULT_DENSITY
        if data:
            # Settings written before the density presets existed (or with an
            # unknown preset) carry the old, over-aggressive thinning values
            # (8-note cap, 0.5x/120 ms harmonic cut). Reset just the thinning
            # controls to the new Balanced defaults so the relaxed behaviour
            # takes effect after the upgrade; every other preference the user
            # chose is preserved.
            apply_arrangement_preset(settings, simplify_core.DEFAULT_DENSITY)
    # Keep the numeric delays inside the range the UI can represent, even when
    # an older/newer settings file carries something unexpected.
    settings.roblox_start_delay_toolbar = _clamp_float(
        settings.roblox_start_delay_toolbar, 0.0, 10.0, 3.0
    )
    settings.roblox_start_delay_hotkey = _clamp_float(
        settings.roblox_start_delay_hotkey, 0.0, 10.0, 0.0
    )
    settings.restrike_gap_ms = _clamp_float(
        settings.restrike_gap_ms, 0.0, 80.0, 30.0
    )
    return settings


def save_settings(settings: AppSettings, path: str | Path | None = None) -> None:
    """Persist preferences so the keybinds survive a restart."""
    destination = _settings_path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(asdict(settings), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _spin(value: float, lo: float, hi: float, step: float, suffix: str = "") -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(lo, hi)
    box.setSingleStep(step)
    if suffix:
        box.setSuffix(suffix)
    box.setValue(value)
    return box


class SettingsDialog(QDialog):
    """Edit an :class:`AppSettings` in place (cancelled edits are discarded).

    Only global preferences live here - playback behaviour and the system-wide
    keybinds. Everything that shapes the sound of a song is in the Analysis
    panel (Song Style and Fine-Tune), where changes can be heard live, so this
    dialog stays short and free of audio jargon.
    """

    def __init__(self, settings: AppSettings, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("PianoForge Settings")
        self._settings = settings
        self._draft = settings.clone()
        # Compact by design; the scroll area only matters on a tiny screen.
        self.resize(560, 460)
        self.setMinimumSize(420, 320)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(2, 2, 8, 2)
        content_layout.setSpacing(10)
        content_layout.addWidget(self._intro_label())
        content_layout.addWidget(self._playback_group())
        content_layout.addWidget(self._hotkeys_group())
        content_layout.addStretch(1)
        self.scroll.setWidget(content)
        root.addWidget(self.scroll, 1)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel
        )
        self.buttons.accepted.connect(self._commit)
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)

    # ---- sections --------------------------------------------------------
    def _intro_label(self) -> QLabel:
        label = QLabel(
            "Playback behaviour and global shortcuts. The sound of a song is "
            "shaped in the Analysis panel - Song Style and Fine-Tune - so you "
            "can hear each change immediately."
        )
        label.setWordWrap(True)
        label.setProperty("role", "muted")
        return label

    def _playback_group(self) -> QGroupBox:
        box = QGroupBox("Playback")
        form = QFormLayout(box)

        self.playback_start = QComboBox()
        for value, label in PLAYBACK_START_MODES:
            self.playback_start.addItem(label, value)
        index = self.playback_start.findData(self._draft.playback_start)
        self.playback_start.setCurrentIndex(index if index >= 0 else 0)
        self.playback_start.setToolTip(
            "Where Play starts: the beginning, or the Trim start value from "
            "the Inspector's Trim / crop song section. (The F18 play/stop "
            "toggle always pauses and resumes from the paused position.)"
        )
        form.addRow("When starting playback, begin from", self.playback_start)

        self.roblox_toolbar_delay = _spin(
            self._draft.roblox_start_delay_toolbar, 0.0, 10.0, 0.1, " s"
        )
        self.roblox_toolbar_delay.setToolTip(
            "Delay before Roblox keystrokes begin when you click Play in the "
            "PianoForge window - time to switch to the game. 0 starts instantly."
        )
        form.addRow("Roblox start delay (toolbar Play)", self.roblox_toolbar_delay)

        self.roblox_hotkey_delay = _spin(
            self._draft.roblox_start_delay_hotkey, 0.0, 10.0, 0.1, " s"
        )
        self.roblox_hotkey_delay.setToolTip(
            "Delay before Roblox keystrokes begin when triggered by a global "
            "hotkey. You are normally already in the game, so 0 (default) "
            "starts playback immediately."
        )
        form.addRow("Roblox start delay (global hotkey)", self.roblox_hotkey_delay)
        return box

    def _hotkeys_group(self) -> QGroupBox:
        box = QGroupBox("Keybinds / Hotkeys")
        form = QFormLayout(box)

        self.play_selected = QKeySequenceEdit(
            QKeySequence(self._draft.play_selected_hotkey)
        )
        self.play_selected.setMaximumSequenceLength(1)
        self.play_selected.setToolTip(
            "Starts playback of the song currently selected in the Library."
        )
        form.addRow("Play selected song", self.play_selected)

        self.stop_all = QKeySequenceEdit(
            QKeySequence(self._draft.stop_all_hotkey)
        )
        self.stop_all.setMaximumSequenceLength(1)
        self.stop_all.setToolTip(
            "Immediately stops every active playback and releases all keys."
        )
        form.addRow("Stop all playback", self.stop_all)

        self.play_toggle = QKeySequenceEdit(
            QKeySequence(self._draft.play_toggle_hotkey)
        )
        self.play_toggle.setMaximumSequenceLength(1)
        self.play_toggle.setToolTip(
            "One key that toggles playback: starts the selected song when "
            "stopped, stops everything when playing. Leave the two fields "
            "above empty to use just this key."
        )
        form.addRow("Play / Stop toggle", self.play_toggle)

        hint = QLabel(
            "These shortcuts work system-wide, even while Roblox is focused. "
            "Letters, numbers and punctuation need Command, Control or "
            "Option so they cannot be mistaken for piano keystrokes. "
            "Function keys, Escape and the navigation keys (Delete, Home, "
            "End, Page Up, Page Down) work on their own. Clear a field to "
            "disable it."
        )
        hint.setWordWrap(True)
        hint.setProperty("role", "muted")
        form.addRow(hint)
        return box

    # ---- commit ----------------------------------------------------------
    def _commit(self) -> None:
        from ..platform.hotkeys import binding_from_sequence

        play_seq = self.play_selected.keySequence()
        stop_seq = self.stop_all.keySequence()
        toggle_seq = self.play_toggle.keySequence()
        for label, seq in (
            ("Play selected song", play_seq),
            ("Stop all playback", stop_seq),
            ("Play / Stop toggle", toggle_seq),
        ):
            if seq.isEmpty():
                continue
            text = seq.toString(QKeySequence.PortableText)
            try:
                binding_from_sequence("validate", text)
            except ValueError as exc:
                QMessageBox.warning(
                    self, "Invalid hotkey", f"{label}: {exc}",
                )
                return

        self._draft.play_selected_hotkey = play_seq.toString(QKeySequence.PortableText)
        self._draft.stop_all_hotkey = stop_seq.toString(QKeySequence.PortableText)
        self._draft.play_toggle_hotkey = toggle_seq.toString(QKeySequence.PortableText)
        self._draft.playback_start = self.playback_start.currentData()
        self._draft.roblox_start_delay_toolbar = self.roblox_toolbar_delay.value()
        self._draft.roblox_start_delay_hotkey = self.roblox_hotkey_delay.value()

        # Copy the accepted values back onto the live settings object.
        for f in self._draft.__dataclass_fields__:
            setattr(self._settings, f, getattr(self._draft, f))
        self.accept()
