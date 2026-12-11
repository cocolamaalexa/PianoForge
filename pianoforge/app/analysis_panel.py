"""Analysis panel: range, key, tempo and fit/choreography statistics."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ..core import choreography, keymap
from .settings import SONG_STYLES, song_style
from .state import AppState
from .widgets import CollapsibleSection


def _note_name(pitch: int) -> str:
    return keymap.midi_note_name(pitch)


class AnalysisPanel(QWidget):
    """Read-only statistics that refresh with the document."""

    reanalyzeRequested = Signal()
    #: Emitted when the user picks a different Song Style preset. The window
    #: applies + persists it per song and decides whether the audio must be
    #: transcribed again.
    songStyleChanged = Signal(str)
    #: Emitted after a Fine-Tune change was applied, so the window can persist
    #: the new values in settings.json.
    fineTuneChanged = Signal()
    #: The Pitch / Octave Shift slider was moved (debounced like the others).
    pitchShiftChanged = Signal(int)
    #: "Preview 5s" was clicked. The window decides play vs. stop.
    previewRequested = Signal()

    def __init__(self, state: AppState, parent=None) -> None:
        super().__init__(parent)
        self.state = state
        self._syncing_finetune = False

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(10)

        # The Song Style selector is the first thing in the side panel: it is
        # the one choice most users need to make to get a good result.
        root.addWidget(self._song_style_group())
        # Fine-Tune sits directly below it: the four controls that shape the
        # sound, collapsed so the default view stays calm.
        root.addWidget(self._finetune_section())

        self.profile_label = QLabel(state.describe_profile())
        self.profile_label.setWordWrap(True)
        self.profile_label.setProperty("role", "muted")
        root.addWidget(self.profile_label)

        root.addWidget(self._range_group())
        root.addWidget(self._key_group())

        # Raw algorithm telemetry is useful but rarely the focus; tuck it into
        # a collapsed disclosure so the panel reads as music first.
        advanced = QWidget()
        advanced_layout = QVBoxLayout(advanced)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        advanced_layout.setSpacing(10)
        advanced_layout.addWidget(self._fit_group())
        advanced_layout.addWidget(self._valid_group())
        self.advanced = CollapsibleSection(
            "Advanced diagnostics", advanced, expanded=False
        )
        root.addWidget(self.advanced)
        root.addStretch(1)

        state.scoreChanged.connect(self.refresh)
        state.fitChanged.connect(self.refresh)
        state.eventsChanged.connect(self.refresh)
        state.songStyleChanged.connect(self.sync_song_style)
        state.pitchShiftChanged.connect(self.sync_pitch_shift)
        self.sync_song_style(getattr(state, "song_style", SONG_STYLES[0].id))
        self._sync_finetune()
        self.refresh()

    def _song_style_group(self) -> QGroupBox:
        box = QGroupBox("Song Style")
        layout = QVBoxLayout(box)
        layout.setSpacing(6)

        self.song_style = QComboBox()
        for style in SONG_STYLES:
            self.song_style.addItem(style.label, style.id)
        self.song_style.setToolTip(
            "One-click recipe chosen for this song. Piano Cover suits piano "
            "videos, Fast / Virtuoso separates machine-gun repeats, Full Song "
            "cleans up vocals and drums, and Rich keeps nearly every note. "
            "The choice is saved with the song."
        )
        layout.addWidget(self.song_style)

        self.style_hint = QLabel("")
        self.style_hint.setWordWrap(True)
        self.style_hint.setProperty("role", "muted")
        layout.addWidget(self.style_hint)

        self.song_style.currentIndexChanged.connect(self._on_song_style_picked)
        return box

    def _on_song_style_picked(self, _index: int) -> None:
        style_id = self.song_style.currentData()
        if not style_id:
            return
        self.style_hint.setText(song_style(style_id).description)
        self.songStyleChanged.emit(style_id)

    def sync_song_style(self, style_id: str) -> None:
        """Show the loaded song's saved preset without triggering a re-analysis.

        The combo's signals are blocked while the index is set, so a library
        switch (or a state-driven load) updates the dropdown without emitting
        *songStyleChanged* and starting a rebuild loop.
        """
        style = song_style(style_id)
        index = self.song_style.findData(style.id)
        if index >= 0:
            blocked = self.song_style.blockSignals(True)
            self.song_style.setCurrentIndex(index)
            self.song_style.blockSignals(blocked)
        self.style_hint.setText(style.description)
        # A preset writes the same fields the Fine-Tune sliders show.
        self._sync_finetune()

    # ------------------------------------------------------- fine-tune panel
    def _finetune_section(self) -> CollapsibleSection:
        """The four live sound controls, collapsed by default.

        They write the ordinary settings fields and refit the loaded song after
        a short debounce, so dragging a slider reshapes the piano roll in real
        time. Only the drum switch needs the audio read again; that is handed
        to the window through *reanalyzeRequested*.
        """
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(6)

        s = self.state.settings
        self.density_slider, self.density_value = self._slider_row(
            layout,
            "Note Density / Max Notes",
            2, 20, int(s.max_polyphony),
            "Most notes allowed to strike together. Fewer keeps just the "
            "melody and bass (cleanest); more fills out big chords.",
        )
        cleanup = s.transcription.ghost_velocity_ratio if (
            s.remove_ghosts or s.transcription.suppress_harmonics) else 0.0
        self.cleanup_slider, self.cleanup_value = self._slider_row(
            layout,
            "Ghost & Overtones Cleanup",
            0, 80, int(round(cleanup * 100)),
            "Removes quiet background notes and overtones above the real "
            "chords. Higher is cleaner; 0% keeps every detected note.",
        )
        self.repeat_slider, self.repeat_value = self._slider_row(
            layout,
            "Repeat Separation",
            10, 60, int(round(s.restrike_gap_ms)),
            "Silence before the same key is struck again. Roblox samples the "
            "keyboard per frame, so a longer gap keeps fast repeats distinct.",
        )

        self.pitch_slider, self.pitch_value = self._slider_row(
            layout,
            "Pitch / Octave Shift",
            -12, 12, 0,
            "Moves the whole song up or down in semitones before the C2-C7 "
            "octave folding. Saved with the song.",
        )
        self.pitch_slider.setSingleStep(1)
        self.pitch_slider.setPageStep(12)
        octaves = QHBoxLayout()
        octaves.setContentsMargins(0, 0, 0, 0)
        octaves.setSpacing(6)
        self.oct_down_btn = QPushButton("-1 Oct")
        self.oct_down_btn.setToolTip("Shift the whole song down one octave")
        self.oct_down_btn.clicked.connect(lambda: self.pitch_slider.setValue(-12))
        self.oct_reset_btn = QPushButton("Reset")
        self.oct_reset_btn.setToolTip("Return to the song's original pitch")
        self.oct_reset_btn.clicked.connect(lambda: self.pitch_slider.setValue(0))
        self.oct_up_btn = QPushButton("+1 Oct")
        self.oct_up_btn.setToolTip("Shift the whole song up one octave")
        self.oct_up_btn.clicked.connect(lambda: self.pitch_slider.setValue(12))
        for button in (self.oct_down_btn, self.oct_reset_btn, self.oct_up_btn):
            octaves.addWidget(button)
        layout.addLayout(octaves)

        self.drums_check = QCheckBox("Remove Drums (HPSS)")
        self.drums_check.setToolTip(
            "Filters drums and percussion out of the audio before "
            "transcription. Meant for official/lyric tracks; leave it off for "
            "solo piano, where it also softens the hammer attack. Toggling it "
            "re-analyzes the saved audio."
        )
        layout.addWidget(self.drums_check)

        hint = QLabel(
            "Sliders apply instantly to the loaded song. Remove Drums "
            "re-reads the saved audio."
        )
        hint.setWordWrap(True)
        hint.setProperty("role", "muted")
        layout.addWidget(hint)

        # A one-click listen-through of the tweaks, right where they are made:
        # always the internal synth, so Roblox is never started by accident.
        self.preview_btn = QPushButton("Preview 5s")
        self.preview_btn.setCheckable(True)
        self.preview_btn.setToolTip(
            "Play 5 seconds from the playhead through the internal synth "
            "(even when the Target is Roblox). Click again to stop."
        )
        self.preview_btn.clicked.connect(self.previewRequested.emit)
        layout.addWidget(self.preview_btn)

        self.finetune_timer = QTimer(self)
        self.finetune_timer.setSingleShot(True)
        self.finetune_timer.setInterval(120)  # ms: live, but not per-pixel
        self.finetune_timer.timeout.connect(self._apply_finetune)
        # The pitch shift is saved per song, so it gets its own (equally short)
        # debounce instead of riding the global settings timer.
        self.pitch_debounce = QTimer(self)
        self.pitch_debounce.setSingleShot(True)
        self.pitch_debounce.setInterval(120)
        self.pitch_debounce.timeout.connect(self._apply_pitch_shift)
        for slider in (self.density_slider, self.cleanup_slider,
                       self.repeat_slider):
            slider.valueChanged.connect(self._on_finetune_changed)
        self.pitch_slider.valueChanged.connect(self._on_pitch_shift_changed)
        self.drums_check.toggled.connect(self._on_drums_toggled)

        self.finetune_section = CollapsibleSection(
            "Fine-Tune (Advanced)", content, expanded=False
        )
        return self.finetune_section

    def _slider_row(self, layout, title: str, lo: int, hi: int, value: int,
                    tooltip: str):
        """Add one titled slider with a live value label; return both widgets."""
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        label = QLabel(title)
        row.addWidget(label)
        row.addStretch(1)
        value_label = QLabel("")
        value_label.setProperty("role", "muted")
        value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(value_label)
        layout.addLayout(row)

        slider = QSlider(Qt.Horizontal)
        slider.setRange(lo, hi)
        slider.setValue(min(hi, max(lo, int(value))))
        slider.setToolTip(tooltip)
        layout.addWidget(slider)
        return slider, value_label

    def _update_finetune_labels(self) -> None:
        self.density_value.setText(f"{self.density_slider.value()} notes")
        self.cleanup_value.setText(f"{self.cleanup_slider.value()}%")
        self.repeat_value.setText(f"{self.repeat_slider.value()} ms")
        self.pitch_value.setText(f"{self.pitch_slider.value():+d} st")

    def _on_finetune_changed(self, _value: int = 0) -> None:
        if self._syncing_finetune:
            return
        self._update_finetune_labels()
        self.finetune_timer.start()

    def _apply_finetune(self) -> None:
        """Push the slider values into the settings and refit the song."""
        self.state.apply_fine_tune(
            max_polyphony=self.density_slider.value(),
            cleanup_ratio=self.cleanup_slider.value() / 100.0,
            restrike_gap_ms=float(self.repeat_slider.value()),
        )
        self.fineTuneChanged.emit()

    def _on_pitch_shift_changed(self, value: int) -> None:
        if self._syncing_finetune:
            return
        self._update_finetune_labels()
        self.pitch_debounce.start()

    def _apply_pitch_shift(self) -> None:
        """Move the loaded song to the slider's transpose and refit it."""
        self.state.set_pitch_shift(self.pitch_slider.value())

    def sync_pitch_shift(self, semitones: int) -> None:
        """Show a song's saved Pitch / Octave Shift without applying it."""
        value = max(self.pitch_slider.minimum(),
                    min(self.pitch_slider.maximum(), int(semitones or 0)))
        if self.pitch_slider.value() != value:
            self.pitch_slider.setValue(value)
        self.pitch_debounce.stop()
        self._update_finetune_labels()

    def set_preview_active(self, active: bool) -> None:
        """Reflect the window's preview state on the toggle button."""
        blocked = self.preview_btn.blockSignals(True)
        self.preview_btn.setChecked(bool(active))
        self.preview_btn.blockSignals(blocked)

    def _on_drums_toggled(self, checked: bool) -> None:
        if self._syncing_finetune:
            return
        self.state.set_suppress_percussion(checked)
        self.fineTuneChanged.emit()
        if (self.state.original is not None
                and self.state.original.is_transcribed
                and self.state.saved_audio_path() is not None):
            self.reanalyzeRequested.emit()
        else:
            self.state.log(
                "Drum removal applies when the audio is transcribed again."
            )

    def _sync_finetune(self) -> None:
        """Mirror the current settings into the sliders (no refit, no emit)."""
        s = self.state.settings
        t = s.transcription
        cleanup = t.ghost_velocity_ratio if (
            s.remove_ghosts or t.suppress_harmonics) else 0.0
        self._syncing_finetune = True
        self.finetune_timer.stop()  # a pending drag must not undo the sync
        self.pitch_debounce.stop()
        try:
            self.density_slider.setValue(min(20, max(2, int(s.max_polyphony))))
            self.cleanup_slider.setValue(
                min(80, max(0, int(round(cleanup * 100))))
            )
            self.repeat_slider.setValue(
                min(60, max(10, int(round(s.restrike_gap_ms))))
            )
            self.drums_check.setChecked(bool(t.suppress_percussion))
            self.pitch_slider.setValue(
                min(12, max(-12, int(getattr(self.state, "pitch_shift", 0))))
            )
        finally:
            self._syncing_finetune = False
        self._update_finetune_labels()

    def _range_group(self) -> QGroupBox:
        box = QGroupBox("Range & tempo")
        form = QFormLayout(box)
        self.count = QLabel("-")
        form.addRow("Notes", self.count)
        self.duration = QLabel("-")
        form.addRow("Duration", self.duration)
        self.pitch_range = QLabel("-")
        form.addRow("Pitch range", self.pitch_range)
        self.out_of_range = QLabel("-")
        form.addRow("Out of range", self.out_of_range)
        self.bpm = QLabel("-")
        form.addRow("Tempo", self.bpm)
        self.time_sig = QLabel("-")
        form.addRow("Time signature", self.time_sig)
        return box

    def _key_group(self) -> QGroupBox:
        box = QGroupBox("Key")
        form = QFormLayout(box)
        self.key = QLabel("-")
        form.addRow("Detected key", self.key)
        self.key_sig = QLabel("-")
        form.addRow("Meter key sig", self.key_sig)
        self.transpose = QLabel("-")
        self.transpose.setWordWrap(True)
        form.addRow("Transposition", self.transpose)

        actions = QHBoxLayout()
        self.refit_btn = QPushButton("Re-run range fitting")
        self.refit_btn.setToolTip(
            "Re-apply the current range-fitting preferences to the imported "
            "score (never re-transcribes the audio)."
        )
        self.refit_btn.clicked.connect(self.state.refit)
        actions.addWidget(self.refit_btn)
        self.reanalyze_btn = QPushButton("Re-analyze song")
        self.reanalyze_btn.setToolTip(
            "Run the full audio transcription again on the saved source audio "
            "with the current settings, then refit and reload the piano roll."
        )
        self.reanalyze_btn.clicked.connect(self.reanalyzeRequested.emit)
        actions.addWidget(self.reanalyze_btn)
        form.addRow(actions)
        return box

    def _fit_group(self) -> QGroupBox:
        box = QGroupBox("Range fit report")
        form = QFormLayout(box)
        self.folded = QLabel("-")
        form.addRow("Octave folds", self.folded)
        self.revoiced = QLabel("-")
        form.addRow("Re-voiced", self.revoiced)
        self.flagged = QLabel("-")
        form.addRow("Flagged edits", self.flagged)
        self.conflict_count = QLabel("-")
        form.addRow("Collisions", self.conflict_count)
        return box

    def _valid_group(self) -> QGroupBox:
        box = QGroupBox("Choreography")
        layout = QVBoxLayout(box)
        self.valid_label = QLabel("-")
        self.valid_label.setWordWrap(True)
        layout.addWidget(self.valid_label)
        return box

    # ------------------------------------------------------------- refresh
    def refresh(self) -> None:
        self._sync_finetune()
        score = self.state.score
        if score is None:
            for label in (self.count, self.duration, self.pitch_range,
                          self.out_of_range, self.bpm, self.time_sig, self.key,
                          self.key_sig, self.transpose, self.folded, self.revoiced,
                          self.flagged, self.conflict_count, self.valid_label):
                label.setText("-")
            return

        report = self.state.range_report()
        self.count.setText(f"{len(score.notes)}  ({report.white} white / {report.black} black)")
        self.duration.setText(f"{score.duration:.2f} s")
        if report.low is not None:
            self.pitch_range.setText(f"{_note_name(report.low)} -> {_note_name(report.high)}")
        self.out_of_range.setText(
            f"{report.out_of_range} (below {report.below}, above {report.above})"
        )
        self.bpm.setText(f"{score.bpm:.1f} bpm")
        self.time_sig.setText(f"{score.time_signature[0]}/{score.time_signature[1]}")

        key_est = self.state.detect_key()
        self.key.setText(f"{key_est.name}  (r={key_est.correlation:.2f})"
                         if key_est else "-")
        sharps, flats = score.key_signature
        if sharps:
            self.key_sig.setText(f"{sharps} sharp(s)")
        elif flats:
            self.key_sig.setText(f"{flats} flat(s)")
        else:
            self.key_sig.setText("C / none")

        suggestion = self.state.suggest_transposition()
        self.transpose.setText(suggestion.rationale if suggestion else "-")

        fit = self.state.fit_result
        if fit is not None:
            self.folded.setText(str(fit.folded))
            self.revoiced.setText(str(fit.revoiced))
            self.flagged.setText(str(len(fit.flagged)))
        else:
            for label in (self.folded, self.revoiced, self.flagged):
                label.setText("0")
        self.conflict_count.setText(str(len(self.state.conflicts)))

        violations = choreography.validate_macro(self.state.events)
        if violations:
            self.valid_label.setText(
                f"INVALID - {len(violations)} issue(s)\n" + "\n".join(violations[:4])
            )
        else:
            self.valid_label.setText("VALID - ready to export")
