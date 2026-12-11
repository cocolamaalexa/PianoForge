"""Shared application state.

A single :class:`AppState` is created by the main window and passed to every
panel. It owns the current score, the range-fitted working copy, the derived
key-event stream and the collision list, and broadcasts changes through Qt
signals so the panels stay in sync.
"""

from __future__ import annotations

import gc

from PySide6.QtCore import QObject, Signal

from ..core import (
    analysis,
    choreography,
    conflicts,
    library,
    midi_io,
    piano_map,
    range_fit,
    schedule,
    simplify,
    trim,
)
from ..core.models import Note, Score
from .settings import (
    AppSettings,
    apply_arrangement_preset,
    apply_song_style,
    save_settings,
    song_style_label,
)


class AppState(QObject):
    """Holds the document + preferences and notifies observers."""

    scoreChanged = Signal()       # a new score is loaded / notes edited
    fitChanged = Signal()         # range-fit report changed
    eventsChanged = Signal()      # key-event stream rebuilt
    conflictsChanged = Signal()   # collision list rebuilt
    selectionChanged = Signal()   # inspected note index changed
    positionChanged = Signal(float)  # playback cursor (seconds)
    playingChanged = Signal(bool)
    libraryChanged = Signal()
    logMessage = Signal(str)
    songStyleChanged = Signal(str)  # the loaded song's Song Style preset changed
    pitchShiftChanged = Signal(int)  # the loaded song's transpose (semitones)
    songLoaded = Signal()  # a different song was loaded (or the document cleared)

    def __init__(self, settings: AppSettings | None = None, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings or AppSettings()
        self.library_root = library.default_library_root()

        self.original: Score | None = None      # exactly as imported
        self.score: Score | None = None         # working (fitted + edited) copy
        self.fit_result: range_fit.FitResult | None = None
        self.events: list[choreography.KeyEvent] = []
        self.conflicts: list[conflicts.Conflict] = []
        self.conflict_log: list[str] = []
        self.selected: int = -1
        self.source_folder = None               # library folder for this import
        # The Song Style preset this song was last arranged with. It lives in
        # the song's library metadata, so each song remembers its own recipe.
        self.song_style: str = library.DEFAULT_SONG_STYLE
        # Semitones the song was transposed by (Fine-Tune -> Pitch / Octave
        # Shift). Applied to the original before the C2-C7 folding, and saved
        # per song in meta.json.
        self.pitch_shift: int = 0
        # Previous (original, working) pair, so a trim can be undone in-session.
        self._trim_history: tuple[Score, Score, object] | None = None
        # True once ``source_folder`` is known to describe ``self.score``, so a
        # refit may write the fitted-score cache for that folder.
        self._cache_ready = False

    # ------------------------------------------------- memory housekeeping
    def _release_previous_song(self) -> None:
        """Drop the previous song's buffers before another one is loaded.

        Scores are immutable value objects, so nothing may alias them once
        the change signals have been delivered; releasing the references here
        (before the new song allocates, not only after) lets a dense score's
        tens of MB of notes be reclaimed while the new one loads. ``gc.collect``
        only runs when the previous song was large: a full collection is not
        free, and a normal song's objects die by plain refcounting anyway.
        """
        previous = self.original
        self.original = None
        self.score = None
        self.fit_result = None
        self.events = []
        self.conflicts = []
        self.conflict_log = []
        self._trim_history = None
        self.midi_source = None
        self.selected = -1
        if previous is not None and len(previous.notes) > 5_000:
            gc.collect()

    # ------------------------------------------------------------------ log
    def log(self, message: str) -> None:
        self.logMessage.emit(message)

    # ------------------------------------------------------------- loading
    def load_score(self, score: Score, *, raw_bytes: bytes | None = None,
                   raw_name: str | None = None, persist: bool = True) -> None:
        # Until the import folder is settled, a refit must not write its
        # result into whatever folder the previous song used.
        self._cache_ready = False
        self._release_previous_song()
        self.original = score
        self.score = score.copy()
        self.selected = -1
        self.conflict_log = []
        self._trim_history = None
        # MIDI as it was on disk - the "Piano / Lead Only" switch re-derives
        # from this, so unchecking it brings the drums and backing tracks back
        # without re-importing the file.
        self.midi_source: bytes | None = raw_bytes if score.source_kind == "midi" else None
        if persist:
            # A brand-new import starts at concert pitch; only a reopened
            # library song keeps its saved shift (loaded just before this).
            self.pitch_shift = 0
            self.pitchShiftChanged.emit(0)
        self._refit(report=True)
        if persist:
            try:
                self.source_folder = library.create_import(
                    self.library_root, score, raw_bytes=raw_bytes, raw_name=raw_name
                )
                # Remember which recipe produced this transcription, so the
                # side panel can show it again on reopen.
                library.save_song_style(self.source_folder, self.song_style)
                self.libraryChanged.emit()
            except OSError as exc:  # pragma: no cover - disk issues
                self.log(f"could not persist import: {exc}")
        self._cache_ready = self.source_folder is not None
        self._save_fitted()
        self.songLoaded.emit()
        self.log(f"Loaded '{score.title}' ({score.display_kind()}, "
                 f"{len(score.notes)} notes)")

    def load_from_library(self, folder) -> None:
        # Apply this song's saved Song Style before the refit, so reopening a
        # song reproduces the arrangement the user last heard (the preset is
        # per song, not global).
        self._release_previous_song()
        self.song_style = library.load_song_style(folder)
        self.pitch_shift = library.load_pitch_shift(folder)
        apply_song_style(self.settings, self.song_style)
        score = library.load_score(folder)
        self.source_folder = folder
        # Reopening a song must not re-run the fit: the fitted working score
        # is cached beside the import (``library.FITTED_FILE``) together with
        # the key that produced it. A minute-long dense MIDI took over a second
        # to fit, and the whole window froze while it happened; the cache makes
        # a click on the sidebar an ordinary load.
        cached = library.load_fitted(folder, library.fit_key(folder, self._fit_values()))
        if cached is not None and cached.notes:
            self.original = score
            self.score = cached
            self.fit_result = None
            self.selected = -1
            self.conflict_log = []
            self._trim_history = None
            # The raw MIDI is re-read just below, as for any library song.
            self.midi_source = None
            self.rebuild()
            self.scoreChanged.emit()
            self.fitChanged.emit()
        else:
            self.load_score(score, persist=False)
        if score.source_kind == "midi":
            # Keep the raw file around so "Piano / Lead Only" can re-read it
            # after the song was reopened from the library.
            raw_path = library.source_midi_path(folder)
            if raw_path is not None:
                try:
                    self.midi_source = raw_path.read_bytes()
                except OSError as exc:  # pragma: no cover - disk issues
                    self.log(f"could not read the saved MIDI file: {exc}")
        self.songStyleChanged.emit(self.song_style)
        self.pitchShiftChanged.emit(self.pitch_shift)
        self.songLoaded.emit()
        self.log(f"Reopened '{score.title}' from library "
                 f"({song_style_label(self.song_style)})")

    def clear(self) -> None:
        self._release_previous_song()
        self.original = None
        self.score = None
        self.fit_result = None
        self.events = []
        self.conflicts = []
        self.selected = -1
        self._trim_history = None
        self.song_style = library.DEFAULT_SONG_STYLE
        self.pitch_shift = 0
        self.songStyleChanged.emit(self.song_style)
        self.pitchShiftChanged.emit(0)
        self.songLoaded.emit()
        self.scoreChanged.emit()
        self.fitChanged.emit()
        self.eventsChanged.emit()
        self.conflictsChanged.emit()

    # --------------------------------------------------------------- fitting
    def _fit_values(self) -> dict:
        """Every setting the fit depends on, as a plain (hashable) dict."""
        s = self.settings
        t = s.transcription
        return {
            "pitch_shift": self.pitch_shift,
            "fold": s.fit_fold,
            "transpose": s.fit_transpose,
            "white_keys": s.fit_white_keys,
            "revoice": s.fit_revoice,
            "dedupe": s.fit_dedupe,
            "simplify": s.simplify,
            "max_polyphony": s.max_polyphony,
            "trim_sustains": s.fit_trim_sustains,
            "restrike_gap_ms": s.restrike_gap_ms,
            "humanize": s.humanize,
            "target": s.playback_target,
            "auto_resolve": s.auto_resolve,
            "white_strategy": s.white_strategy,
            "black_strategy": s.black_strategy,
            "remove_ghosts": s.remove_ghosts,
            "ghost_ratio": t.ghost_velocity_ratio,
            "ghost_duration": t.ghost_max_duration,
            "harmonics": t.suppress_harmonics,
            "harmonic_ratio": t.harmonic_ratio,
            "harmonic_duration": t.harmonic_max_duration,
            "harmonic_intervals": tuple(t.harmonic_intervals),
            "min_duration": t.min_duration,
        }

    def _save_fitted(self) -> None:
        """Cache the fitted score for this import (best effort)."""
        if not self._cache_ready or self.source_folder is None or self.score is None:
            return
        try:
            key = library.fit_key(self.source_folder, self._fit_values())
            library.save_fitted(self.source_folder, self.score, key)
        except OSError as exc:  # pragma: no cover - disk issues
            self.log(f"could not cache the fitted score: {exc}")

    def _refit(self, *, report: bool = False) -> None:
        if self.original is None:
            self.clear()
            return
        s = self.settings
        result = range_fit.fit_to_profile(
            range_fit.shift_pitch(self.original, self.pitch_shift),
            piano_map.ADVANCED,
            enable_fold=s.fit_fold,
            enable_transpose=s.fit_transpose,
            enable_white_key_transpose=s.fit_white_keys and self.original.is_transcribed,
            enable_revoice=s.fit_revoice,
            dedupe=s.fit_dedupe,
        )
        self.fit_result = result
        self.score = result.score
        self.conflict_log = []
        if s.simplify and self.score is not None:
            # Trim note clutter before collision resolution. Ghosts go first so
            # a quiet harmonic blip cannot occupy a polyphony slot that a real
            # chord tone needs. The safe dedupe runs on every score; the
            # polyphony cap and restrike gap only on transcribed (audio)
            # material, where note clouds are an artefact rather than the music
            # - exact scores keep their note-for-note fidelity.
            t = s.transcription
            notes = self.score.notes
            if self.score.is_transcribed and s.remove_ghosts:
                # Ghost blips and harmonic partials are a transcription
                # artefact, so they are only removed from transcribed material
                # - an exact score keeps every note it came with.
                notes = simplify.remove_ghosts(
                    notes,
                    velocity_ratio=t.ghost_velocity_ratio,
                    max_duration=t.ghost_max_duration,
                    suppress_harmonics=t.suppress_harmonics,
                    harmonic_ratio=t.harmonic_ratio,
                    harmonic_max_duration=t.harmonic_max_duration,
                    harmonic_intervals=tuple(t.harmonic_intervals),
                )
            transcribed = self.score.is_transcribed
            cap = s.max_polyphony if transcribed else 0
            notes = simplify.simplify_notes(
                notes,
                min_duration=t.min_duration if transcribed else 0.0,
                max_polyphony=cap,
                trim_to_onset=transcribed and s.fit_trim_sustains,
                restrike_gap=(s.restrike_gap_ms / 1000.0) if transcribed else 0.0,
            )
            self.score = self.score.copy(notes=notes)
        if s.auto_resolve and self.score is not None:
            self.score, self.conflict_log = conflicts.auto_resolve(
                self.score,
                white_strategy=s.white_strategy,
                black_strategy=s.black_strategy,
            )
        # Humanisation is deliberately off for the Roblox target: random
        # timing jitter blunts the crisp chord attacks the game needs, and the
        # default is 0 ms anyway. The internal synth can still groove.
        if s.humanize and s.playback_target != "roblox" and self.score is not None:
            self.score = self.score.copy(
                notes=schedule.humanize_notes(self.score.notes)
            )
        self.rebuild(report=report)
        if self._cache_ready:
            self._save_fitted()
        self.scoreChanged.emit()
        self.fitChanged.emit()

    def refit(self) -> None:
        """Re-run range fitting with the current preferences."""
        if self.original is None:
            return
        self._refit(report=True)
        self.log("Re-ran range fitting")

    def set_song_style(self, style_id: str, *, persist: bool = True) -> bool:
        """Apply a Song Style preset and refit; True means re-read the audio.

        The preset is written into this song's library metadata, so switching
        back to the song later restores the same arrangement. The returned flag
        tells the window that the transcription knobs changed too, so it can
        re-analyze the saved source audio (the arrangement alone only needs the
        refit this method already performed).
        """
        style_id, needs_retranscribe = apply_song_style(self.settings, style_id)
        self.song_style = style_id
        if persist and self.source_folder is not None:
            try:
                library.save_song_style(self.source_folder, style_id)
            except OSError as exc:  # pragma: no cover - disk issues
                self.log(f"could not save song style: {exc}")
        if self.original is not None:
            self._refit(report=True)
        self.songStyleChanged.emit(style_id)
        self.log(f"Song style: {song_style_label(style_id)}")
        return needs_retranscribe

    # ------------------------------------------------------- live fine-tuning
    def apply_fine_tune(
        self,
        *,
        max_polyphony: int | None = None,
        cleanup_ratio: float | None = None,
        restrike_gap_ms: float | None = None,
    ) -> None:
        """Apply the side-panel Fine-Tune controls and refit immediately.

        These are arrangement-only knobs (thinning + release spacing), so a
        refit is enough - the saved audio is never transcribed again. The
        single cleanup value drives both the ghost and the harmonic thresholds;
        0 turns both passes off, which is what makes one slider sufficient.
        """
        s = self.settings
        if max_polyphony is not None:
            s.max_polyphony = max(0, int(max_polyphony))
        if cleanup_ratio is not None:
            ratio = min(1.0, max(0.0, float(cleanup_ratio)))
            t = s.transcription
            t.ghost_velocity_ratio = ratio
            t.harmonic_ratio = ratio
            s.remove_ghosts = ratio > 0.0
            t.suppress_harmonics = ratio > 0.0
        if restrike_gap_ms is not None:
            s.restrike_gap_ms = min(80.0, max(0.0, float(restrike_gap_ms)))
        if self.original is not None:
            self._refit(report=False)

    def set_suppress_percussion(self, enabled: bool) -> bool:
        """Turn HPSS drum removal on/off; return True when the value changed.

        This is a *transcription* knob: the caller has to re-read the saved
        audio for it to change what is heard. The loaded score is left alone
        here, so a MIDI-only song simply keeps playing as before.
        """
        t = self.settings.transcription
        changed = bool(t.suppress_percussion) != bool(enabled)
        t.suppress_percussion = bool(enabled)
        self.log("Remove drums: " + ("on" if enabled else "off"))
        return changed

    def set_pitch_shift(self, semitones: int, *, persist: bool = True) -> int:
        """Transpose the loaded song by ``semitones`` and refit it at once.

        The shift is applied to the *original* before range fitting, so the
        song is moved first and then folded back into C2-C7 - which is what
        "-1 Oct" should mean even for material that already sits at the edge of
        the keyboard. A refit is enough to hear it (the audio is never
        transcribed again), and the value is saved per song in meta.json.
        """
        limit = range_fit.PITCH_SHIFT_LIMIT
        value = max(-limit, min(limit, int(semitones)))
        self.pitch_shift = value
        if persist and self.source_folder is not None:
            try:
                library.save_pitch_shift(self.source_folder, value)
            except OSError as exc:  # pragma: no cover - disk issues
                self.log(f"could not save pitch shift: {exc}")
        if self.original is not None:
            self._refit(report=False)
        self.pitchShiftChanged.emit(value)
        # A slider drag emits many small changes; only log the stops the user
        # can recognise (a whole octave, or back to the original pitch).
        if value % 12 == 0:
            self.log("Pitch shift: " + (
                "original pitch" if value == 0
                else f"{value // 12:+d} octave(s)"))
        return value

    def transposed_score(self, semitones: int) -> Score:
        """The working score moved by ``semitones`` without re-folding.

        Used by the 5 s preview, which shifts on the fly so the user hears
        exactly the interval they are auditioning without it being saved.
        """
        base = self.score if self.score is not None else Score(title="Preview")
        return range_fit.shift_pitch(base, int(semitones))

    def set_piano_only(self, enabled: bool, *, persist: bool = True) -> bool:
        """Keep only piano/lead material from a MIDI import (drums always go).

        Re-parses the song's raw MIDI bytes rather than filtering the notes,
        because the useful information - each track's General MIDI program and
        the drum channel - lives in the file, not in the merged score.
        """
        enabled = bool(enabled)
        previous = self.settings.midi_piano_only
        self.settings.midi_piano_only = enabled
        is_midi = self.original is not None and self.original.source_kind == "midi"
        if is_midi and self.midi_source is not None:
            if not self.reload_midi(persist=False):
                # Filtering left nothing usable (or the file broke): keep the
                # score and the setting as they were.
                self.settings.midi_piano_only = previous
                return False
        if persist:
            try:
                save_settings(self.settings)
            except OSError as exc:  # pragma: no cover - disk issues
                self.log(f"could not save settings: {exc}")
        self.log(
            "MIDI import: piano / lead instruments only" if enabled
            else "MIDI import: every non-drum track"
        )
        return True

    def reload_midi(self, *, persist: bool = True) -> bool:
        """Re-parse this MIDI import with the current ``midi_piano_only`` flag."""
        raw = self.midi_source
        if raw is None or self.original is None:
            return False
        if self.original.source_kind != "midi":
            return False
        try:
            score = midi_io.parse_midi(
                raw,
                title=self.original.title,
                source_ref=self.original.source_ref,
                piano_only=self.settings.midi_piano_only,
            )
        except Exception as exc:  # noqa: BLE001 - a bad file must not crash
            self.log(f"could not re-read the MIDI file: {exc}")
            return False
        if self.source_folder is not None:
            try:
                library.save_original(self.source_folder, score)
                library.save_score(self.source_folder, score)
            except OSError as exc:  # pragma: no cover - disk issues
                self.log(f"could not save the filtered score: {exc}")
        self.load_score(score, raw_bytes=raw, persist=persist)
        mode = "piano / lead only" if self.settings.midi_piano_only else "all non-drum tracks"
        self.log(f"MIDI re-read: {len(score.notes)} notes ({mode})")
        return True

    def set_arrangement_density(self, preset: str) -> None:
        """Apply a density preset and immediately refit the loaded song.

        A preset only changes how audio material is thinned, so refitting is
        enough to hear the difference - the saved source audio does not need to
        be transcribed again.
        """
        preset = apply_arrangement_preset(self.settings, preset)
        if self.original is not None:
            self._refit(report=True)
        self.log(f"Arrangement density: {simplify.density_profile(preset).label}")

    # ------------------------------------------------------------ re-analysis
    def saved_audio_path(self):
        """Path to this import's saved source audio, or ``None`` if absent.

        New imports always keep the original/decoded audio under the library
        folder's ``source/`` directory, so the full transcription can be run
        again later without re-downloading. Older entries (imported before the
        source was preserved) have no such file.
        """
        if self.source_folder is None:
            return None
        return library.source_audio_path(self.source_folder)

    def apply_reanalysis(self, score: Score) -> None:
        """Replace the imported song with a fresh transcription and refit it.

        Both the in-memory original and the on-disk library copy are updated,
        so the improved transcription survives a restart.
        """
        if self.original is not None:
            # Keep the identity of the library entry rather than the decoded
            # cache path the transcription engine happened to receive.
            if self.original.title:
                score.title = self.original.title
            if self.original.source_ref:
                score.source_ref = self.original.source_ref
        self.original = score
        self.score = score.copy()
        self.selected = -1
        self.conflict_log = []
        self._trim_history = None
        self._refit(report=True)
        self._persist_original()
        self.log(f"Re-analyzed '{score.title}' ({len(score.notes)} notes) "
                 f"from saved audio")

    # --------------------------------------------------------------- rebuild
    def rebuild(self, *, report: bool = False) -> None:
        if self.score is None:
            self.events = []
            self.conflicts = []
        else:
            self.events = choreography.build_events(self.score)
            self.conflicts = conflicts.detect_conflicts(self.score)
        if report:
            violations = choreography.validate_macro(self.events)
            if violations:
                self.log(f"choreography: {len(violations)} issue(s) - "
                         f"{violations[0]}")
            else:
                self.log("choreography: valid")
        self.eventsChanged.emit()
        self.conflictsChanged.emit()

    # ---------------------------------------------------------------- trim
    @property
    def can_undo_trim(self) -> bool:
        return self._trim_history is not None

    def trim_song(self, start: float, end: float, *, persist: bool = True) -> bool:
        """Crop the song to ``[start, end]`` and shift the head to ``t = 0``.

        The trim is applied to both the imported original and the fitted
        working score, so re-running range fitting does not undo it. The
        library copy is rewritten (the trimmed song survives a restart);
        :meth:`undo_trim` restores the in-session pre-trim state.
        """
        if self.original is None or self.score is None:
            return False
        duration = self.score.duration
        if duration <= 0:
            return False
        start, end = trim.normalise_bounds(start, end, duration)
        if start <= 0.0 and end >= duration:
            self.log("Trim: nothing to remove")
            return False

        self._trim_history = (self.original, self.score, self.source_folder)
        self.original = trim.trim_score(self.original, start, end)
        self.score = trim.trim_score(self.score, start, end)
        self.selected = -1
        self.rebuild()
        self.scoreChanged.emit()
        self.fitChanged.emit()
        self.log(
            f"Trimmed {start:.2f}-{end:.2f} s -> "
            f"{self.score.duration:.2f} s ({len(self.score.notes)} notes)"
        )
        if persist:
            self._persist_original()
        self._save_fitted()
        return True

    def undo_trim(self, *, persist: bool = True) -> bool:
        """Restore the song to its state before the last trim."""
        if self._trim_history is None:
            return False
        self.original, self.score, self.source_folder = self._trim_history
        self._trim_history = None
        self.selected = -1
        self.rebuild()
        self.scoreChanged.emit()
        self.fitChanged.emit()
        self.log("Restored the untrimmed song")
        if persist:
            self._persist_original()
        self._save_fitted()
        return True

    def _persist_original(self) -> None:
        if self.source_folder is None or self.original is None:
            return
        try:
            library.save_score(self.source_folder, self.original)
            library.save_original(self.source_folder, self.original)
            self.libraryChanged.emit()
        except OSError as exc:  # pragma: no cover - disk issues
            self.log(f"could not save trimmed song: {exc}")

    # ------------------------------------------------------------- editing
    def replace_notes(self, notes: list[Note]) -> None:
        if self.score is None:
            return
        self.score = self.score.copy(notes=notes)
        self.selected = -1
        self.rebuild()
        self.selectionChanged.emit()
        self.scoreChanged.emit()

    def select(self, index: int) -> None:
        if self.score is None or not (0 <= index < len(self.score.notes)):
            index = -1
        if index != self.selected:
            self.selected = index
            self.selectionChanged.emit()

    def selected_note(self) -> Note | None:
        if self.score and 0 <= self.selected < len(self.score.notes):
            return self.score.notes[self.selected]
        return None

    # ------------------------------------------------------------- analysis
    def range_report(self) -> analysis.RangeReport:
        if self.score is None:
            return analysis.RangeReport(None, None, 0, 0, 0, 0, 0, 0, 0)
        return analysis.range_report(self.score, piano_map.ADVANCED)

    def detect_key(self):
        if self.score is None:
            return None
        return analysis.detect_key(self.score.notes)

    def suggest_transposition(self):
        if self.score is None:
            return None
        return analysis.suggest_transposition(self.score, piano_map.ADVANCED)

    def describe_profile(self) -> str:
        return piano_map.ADVANCED.describe()
