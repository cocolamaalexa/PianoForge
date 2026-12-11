"""Audio pipeline (Path B, approximate): YouTube download, decode to mono
44.1 kHz, transcription and tempo estimation.

Heavy dependencies (``librosa``, ``basic_pitch``, ``torch``, ``soundfile``)
and the ``yt-dlp``/``ffmpeg`` binaries are all imported/launched lazily so the
module stays importable in a minimal environment.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from . import schedule
from .models import Note, Score

SUPPORTED_AUDIO = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".aac", ".opus"}

TRANSCRIPTION_ENGINES = ("basic-pitch", "pyin", "crepe")


@dataclass
class TranscribeSettings:
    engine: str = "basic-pitch"
    #: The largest fraction of notes the confidence cut may remove. The cut is
    #: placed at the knee of the confidence distribution, so a clean
    #: transcription keeps its quiet-but-real notes.
    confidence_floor: float = 0.5
    #: Bridge detector frame gaps up to this long. Basic Pitch's confidence can
    #: dip for a few frames inside one sustained note; 40 ms joins those
    #: fragments while keeping a real fast repeat apart (16ths at 180 BPM are
    #: ~83 ms, and a machine-gun re-strike can be as little as 45 ms). The old
    #: 60 ms default welded two deliberate strikes into one long note.
    merge_gap: float = 0.04
    quantize_grid: float = 0.0  # seconds; 0 disables quantisation
    quantize_strength: float = 1.0
    #: Post-merge floor: notes shorter than this are detector blips, not music.
    #: At 44.1 kHz a single analysis frame is ~12 ms, so 40 ms also filters the
    #: one-frame sparkle that a drum transient leaves behind.
    min_duration: float = 0.04
    #: Place the confidence cut at the knee of the distribution instead of at
    #: a fixed percentile.
    adaptive_confidence: bool = True
    #: Stretch the transcribed velocity range onto a musical one, so the piece
    #: does not play flat.
    normalise_velocity: bool = True
    # --- percussive / drum pre-filtering (before basic-pitch) ---
    #: Separate the audio into harmonic and percussive components with
    #: ``librosa.effects.hpss`` before transcription. Drum hits, snare
    #: transients and hi-hats then stop turning into random piano notes. The
    #: harmonic component is kept and the percussive one is attenuated by
    #: :attr:`percussive_gain`.
    #:
    #: **Off by default.** A piano note's hammer strike is itself a percussive
    #: transient, so HPSS strips the attack of every real piano note on a cover
    #: or acoustic recording - Basic Pitch then misses notes and the timing
    #: drifts. basic-pitch now receives the full-fidelity audio. Switch it on
    #: only for heavy drum/EDM tracks.
    suppress_percussion: bool = False
    #: How much of the percussive component to keep (0 = remove drums entirely,
    #: 1 = leave the audio untouched). A little (0.05–0.15) can help a song whose
    #: piano itself has a percussive attack.
    percussive_gain: float = 0.0
    #: HPSS separation margin. Higher values suppress more percussive material
    #: but can soften a very percussive piano; 1.0 is librosa's default.
    hpss_margin: float = 1.0
    # --- chord-onset alignment ---
    #: Snap near-simultaneous AI-detected onsets into one crisp chord attack.
    #: A 25–35 ms window removes the sloppy flam/arpeggio smear of a
    #: transcription without touching a deliberate fast run (40 ms+ apart).
    #: 0 disables snapping.
    chord_snap_ms: float = 30.0
    # --- harmonic / ghost suppression (arrangement stage) ---
    #: Remove very quiet, ultra-short octave/12th/15th partials that a loud
    #: fundamental (especially bass) excites. This is a gentle cleanup, not a
    #: blanket "drop every octave" rule: real melody notes and intentional
    #: octave doublings are louder or longer and survive.
    suppress_harmonics: bool = True
    #: A partial is only treated as a harmonic ghost when it is quieter than
    #: this fraction of its fundamental and no longer than the duration below.
    #: Conservative by design: 0.35x / 90 ms. The old 0.5x / 120 ms made full
    #: arrangements sound thin by stripping real voices.
    harmonic_ratio: float = 0.35
    harmonic_max_duration: float = 0.09
    #: Semitone intervals above a fundamental that a loud note commonly excites
    #: (octave, 12th, two octaves, plus the rarer high partials).
    harmonic_intervals: tuple[int, ...] = (12, 19, 24, 28, 31, 36)
    #: Detector events that overlap the same pitch are bridged or kept apart
    #: with :func:`_resolve_same_pitch`.
    resolve_same_pitch: bool = True
    #: Generic ghost blips: quieter than this fraction of the onset cluster's
    #: loudest note *and* no longer than ``ghost_max_duration``.
    ghost_velocity_ratio: float = 0.35
    ghost_max_duration: float = 0.08
    # --- basic-pitch detector knobs ---
    # The library default for ``minimum_note_length`` is 127.7 ms, which silently
    # swallows fast runs (16th notes at 180 BPM are ~83 ms). We ask for short
    # notes directly so quick passages survive to be played.
    #: The detector cuts are slightly below basic-pitch's defaults (0.5 / 0.3)
    #: so soft expressive notes are not dropped during transcription.
    onset_threshold: float = 0.45
    frame_threshold: float = 0.25
    min_note_length: float = 0.045  # seconds (detector minimum)
    # Frequency window around the playable keyboard. Capped at C7 so bright
    # harmonics and cymbals are not transcribed as high notes (which would drag
    # the whole song out of register); floored at C1 so the bass line is kept,
    # then folded up. ``0`` means "no limit".
    min_frequency: float = 32.70  # Hz (C1)
    max_frequency: float = 2093.0  # Hz (C7)


def _require(module: str, hint: str):
    try:
        return __import__(module)
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise RuntimeError(f"{module} is required: {hint}") from exc


def is_youtube_url(url: str) -> bool:
    lowered = url.lower()
    return "youtube.com/" in lowered or "youtu.be/" in lowered


def _resolve_tool(name: str) -> str | None:
    """Locate an external executable such as ``yt-dlp`` or ``ffmpeg``.

    Console scripts installed into the project venv are not on ``PATH`` unless
    the venv has been activated, and a packaged ``.app`` launched from Finder
    inherits a minimal ``PATH``. So in addition to ``PATH`` we look next to the
    running interpreter and in the usual Homebrew prefixes.
    """
    found = shutil.which(name)
    if found:
        return found
    for directory in (Path(sys.executable).parent, Path("/opt/homebrew/bin"),
                      Path("/usr/local/bin")):
        candidate = directory / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _run(cmd: list[str], *, what: str) -> None:
    """Run a subprocess, raising a readable error that includes its stderr."""
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        lines = [ln for ln in (result.stderr or result.stdout or "").splitlines() if ln.strip()]
        detail = lines[-1] if lines else f"exit code {result.returncode}"
        raise RuntimeError(f"{what} failed: {detail}")


# --------------------------------------------------------------------------
# Download / decode
# --------------------------------------------------------------------------
def download_youtube(url: str, out_dir: str | os.PathLike, *, ytdlp: str = "yt-dlp") -> Path:
    """Extract audio-only WAV via ``yt-dlp -x --audio-format wav`` (never video)."""
    exe = _resolve_tool(ytdlp)
    if exe is None:
        raise RuntimeError(
            "yt-dlp is required to fetch YouTube audio: pip install yt-dlp "
            "(or run with the project venv activated)"
        )
    if _resolve_tool("ffmpeg") is None:
        raise RuntimeError(
            "ffmpeg is required to extract YouTube audio: brew install ffmpeg"
        )
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    template = str(out_dir / "%(title)s.%(ext)s")
    cmd = [
        exe, "--no-playlist", "-x", "--audio-format", "wav",
        "--audio-quality", "0", "--force-overwrites", "-o", template, url,
    ]
    # yt-dlp reuses a persistent work dir, so a *previous* song's WAV may still
    # be sitting there. Record what exists now and only ever return the file
    # this run produced - never a stale one from an earlier import.
    before = {p.resolve() for p in out_dir.glob("*.wav")}
    try:
        _run(cmd, what="yt-dlp")
    except RuntimeError as exc:
        detail = str(exc).lower()
        if "not a bot" in detail or "sign in" in detail or "confirm you" in detail:
            raise RuntimeError(
                "YouTube asked this machine to prove it isn't a bot (this is a "
                "temporary, IP-level check). Wait a few minutes and retry — or, if "
                "it persists, pass browser cookies to yt-dlp."
            ) from exc
        raise
    wavs = list(out_dir.glob("*.wav"))
    if not wavs:
        raise RuntimeError("yt-dlp produced no WAV output")
    fresh = [p for p in wavs if p.resolve() not in before]
    # Prefer the file created by this run; if every path already existed (the
    # same title was re-extracted in place) fall back to the newest by mtime.
    return max(fresh or wavs, key=lambda p: p.stat().st_mtime)


def decode_to_wav(path: str | os.PathLike, out_path: str | os.PathLike | None = None,
                  *, sample_rate: int = 44100) -> Path:
    """Decode any supported audio file to mono 44.1 kHz WAV.

    Prefers ``ffmpeg`` (handles every format); falls back to ``soundfile`` +
    ``scipy`` resampling for formats soundfile understands natively.
    """
    path = Path(path)
    if path.suffix.lower() not in SUPPORTED_AUDIO and not is_youtube_url(str(path)):
        raise ValueError(f"unsupported audio extension: {path.suffix}")

    if out_path is not None:
        out_path = Path(out_path)
        # Never decode a file onto itself (ffmpeg refuses to read and write the
        # same path); this happens when a downloaded WAV is re-decoded in place.
        if out_path.resolve() == path.resolve():
            out_path = out_path.with_name(f"{out_path.stem}.decoded{out_path.suffix}")
    else:
        out_path = Path(tempfile.mkdtemp()) / f"{path.stem}.wav"

    ffmpeg = _resolve_tool("ffmpeg")
    if ffmpeg:
        cmd = [
            ffmpeg, "-y", "-i", str(path),
            "-ac", "1", "-ar", str(sample_rate), str(out_path),
        ]
        _run(cmd, what="ffmpeg")
        return out_path

    # soundfile fallback
    import numpy as np  # noqa: WPS433 (lazy)
    import soundfile as sf

    data, sr = sf.read(str(path), always_2d=True)
    mono = data.mean(axis=1)
    if sr != sample_rate:
        try:
            from scipy.signal import resample_poly

            mono = resample_poly(mono, sample_rate, sr)
        except ImportError:  # pragma: no cover
            raise RuntimeError("ffmpeg or scipy is required for resampling")
    sf.write(str(out_path), mono, sample_rate, subtype="PCM_16")
    return out_path


# --------------------------------------------------------------------------
# Tempo
# --------------------------------------------------------------------------
def estimate_tempo(path: str | os.PathLike) -> float:
    """Estimate tempo (BPM) with ``librosa.beat``; 120.0 on failure."""
    try:
        import librosa

        y, sr = librosa.load(str(path), sr=22050, mono=True)
        tempo, _ = librosa.beat.beat_track(y=y, sr=sr)
        value = float(tempo if not hasattr(tempo, "__len__") else tempo[0])
        return value if value > 0 else 120.0
    except Exception:
        return 120.0


# --------------------------------------------------------------------------
# Percussive pre-filtering
# --------------------------------------------------------------------------
#: basic-pitch resamples internally to this rate, so separating at the same rate
#: avoids a second resample and keeps the filtered file small.
HPSS_SAMPLE_RATE = 22050


def _hpss_separate(y, sr: int, *, margin: float = 1.0):
    """Split ``y`` into ``(harmonic, percussive)`` with librosa HPSS.

    Kept as a separate function so tests can inject a deterministic split
    without paying for the (slow) first librosa/numba call.
    """
    import librosa

    return librosa.effects.hpss(y, margin=margin)


def _hpss_filter(y, sr: int, settings: TranscribeSettings):
    """Return ``y`` with percussive transients attenuated (or unchanged).

    ``harmonic + percussive_gain * percussive`` is the classic HPSS weighting.
    The result is loudness-matched back to the input so removing a drum track
    does not make the remaining piano notes too quiet for the detector, and it
    is clipped to a valid WAV range.
    """
    try:
        import numpy as np
    except Exception:  # pragma: no cover - numpy is a hard dependency
        return y
    if not settings.suppress_percussion:
        return y
    try:
        harmonic, percussive = _hpss_separate(
            y, sr, margin=max(0.0, settings.hpss_margin)
        )
    except Exception:  # pragma: no cover - librosa/numba can fail on odd input
        return y

    gain = min(1.0, max(0.0, settings.percussive_gain))
    filtered = harmonic + percussive * gain

    # Loudness match: HPSS splits the signal, so the harmonic part alone is
    # quieter than the mix. Without this, basic-pitch's confidence thresholds
    # can drop real notes that are merely quieter after filtering.
    in_rms = float(np.sqrt(np.mean(np.square(y, dtype=np.float64))))
    out_rms = float(np.sqrt(np.mean(np.square(filtered, dtype=np.float64))))
    if out_rms > 1e-9 and in_rms > 1e-9:
        filtered = filtered * min(4.0, in_rms / out_rms)
    return np.clip(filtered, -1.0, 1.0)


def _percussive_suppressed_path(
    path: Path, settings: TranscribeSettings
) -> Path | None:
    """Write a temporary harmonic-only WAV and return its path, or ``None``.

    The caller is responsible for deleting the file. Any failure (missing
    librosa/soundfile, unreadable audio) falls back to ``None`` so the normal
    decoder path still works.
    """
    if not settings.suppress_percussion:
        return None
    try:
        import librosa
        import numpy as np  # noqa: F401 - used through _hpss_filter
        import soundfile as sf
    except Exception:  # pragma: no cover - optional dependency guard
        return None
    try:
        y, sr = librosa.load(str(path), sr=HPSS_SAMPLE_RATE, mono=True)
        filtered = _hpss_filter(y, sr, settings)
        handle = tempfile.NamedTemporaryFile(
            prefix="pianoforge-harmonic-", suffix=".wav", delete=False
        )
        handle.close()
        sf.write(handle.name, filtered, sr, subtype="PCM_16")
        return Path(handle.name)
    except Exception:  # pragma: no cover - keep the original audio on failure
        return None


# --------------------------------------------------------------------------
# Transcription
# --------------------------------------------------------------------------
def _transcribe_basic_pitch(path: Path, settings: TranscribeSettings) -> list[Note]:
    try:
        from basic_pitch.inference import predict
    except ImportError as exc:  # pragma: no cover - dependency guard
        if exc.name and exc.name.split(".")[0] == "basic_pitch":
            raise RuntimeError(
                "the 'basic-pitch' engine is not installed: pip install basic-pitch"
            ) from exc
        raise

    kwargs: dict[str, float] = {
        "onset_threshold": settings.onset_threshold,
        "frame_threshold": settings.frame_threshold,
        "minimum_note_length": settings.min_note_length * 1000.0,  # ms
    }
    if settings.min_frequency > 0:
        kwargs["minimum_frequency"] = settings.min_frequency
    if settings.max_frequency > 0:
        kwargs["maximum_frequency"] = settings.max_frequency

    # Remove drum/snare/hat transients before the detector sees them. The
    # filtered file is temporary; the original audio is never modified.
    filtered = _percussive_suppressed_path(path, settings)
    source = filtered or path
    try:
        _model_output, _midi_data, note_events = predict(str(source), **kwargs)
    finally:
        if filtered is not None:
            try:
                filtered.unlink()
            except OSError:  # pragma: no cover - best-effort cleanup
                pass
    notes: list[Note] = []
    for start, end, pitch, amplitude, _bend in note_events:
        notes.append(Note(
            pitch=int(round(pitch)),
            start=float(start),
            duration=max(float(end) - float(start), 0.0),
            velocity=max(1, min(127, int(round(float(amplitude) * 127)))),
            confidence=float(min(max(amplitude, 0.0), 1.0)),
            source="audio",
        ))
    return notes


def _transcribe_pyin(path: Path, settings: TranscribeSettings) -> list[Note]:
    import librosa
    import numpy as np

    y, sr = librosa.load(str(path), sr=22050, mono=True)
    fmin = librosa.note_to_hz("C2")
    fmax = librosa.note_to_hz("C8")
    f0, voiced, _voiced_prob = librosa.pyin(y, fmin=fmin, fmax=fmax, sr=sr)
    times = librosa.times_like(f0, sr=sr)

    notes: list[Note] = []
    current_pitch = None
    start = 0.0
    for t, freq, is_voiced in zip(times, f0, voiced):
        if is_voiced and freq and freq > 0 and np.isfinite(freq):
            pitch = int(round(librosa.hz_to_midi(freq)))
            if pitch == current_pitch:
                continue
            if current_pitch is not None:
                notes.append(Note(pitch=current_pitch, start=start,
                                  duration=float(t) - start, velocity=90,
                                  confidence=0.6, source="audio"))
            current_pitch = pitch
            start = float(t)
        elif current_pitch is not None:
            notes.append(Note(pitch=current_pitch, start=start,
                              duration=float(t) - start, velocity=90,
                              confidence=0.6, source="audio"))
            current_pitch = None
    if current_pitch is not None:
        notes.append(Note(pitch=current_pitch, start=start,
                          duration=float(times[-1]) - start, velocity=90,
                          confidence=0.6, source="audio"))
    return notes


def _transcribe_crepe(path: Path, settings: TranscribeSettings) -> list[Note]:
    try:
        import crepe  # type: ignore
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise RuntimeError("the 'crepe' engine is not installed: pip install crepe") from exc
    import librosa
    import numpy as np

    y, sr = librosa.load(str(path), sr=16000, mono=True)
    times, freqs, confidence, _activation = crepe.predict(y, sr, viterbi=True)
    notes: list[Note] = []
    current_pitch = None
    start = 0.0
    for t, freq, conf in zip(times, freqs, confidence):
        pitch = int(round(librosa.hz_to_midi(freq))) if freq > 0 else None
        if pitch is not None and conf >= 0.5:
            if pitch == current_pitch:
                continue
            if current_pitch is not None:
                notes.append(Note(pitch=current_pitch, start=start,
                                  duration=float(t) - start, velocity=90,
                                  confidence=float(conf), source="audio"))
            current_pitch = pitch
            start = float(t)
        elif current_pitch is not None:
            notes.append(Note(pitch=current_pitch, start=start,
                              duration=float(t) - start, velocity=90,
                              confidence=0.5, source="audio"))
            current_pitch = None
    return notes


def _resolve_same_pitch(notes: list[Note]) -> list[Note]:
    """Separate same-pitch events that overlap in time.

    Basic Pitch over-extends durations, so a repeated note often arrives as a
    first event whose end runs past the second attack. Two events of one pitch
    cannot both sound on one physical key, and a later trimming stage would
    have to cut the earlier one back - sometimes all the way down to a
    staccato blip. Resolving it here keeps the repeats (both attacks are kept)
    while the *earlier* note is released just before the re-strike. A genuine
    legato sustain is bridged by :func:`_merge_frames` before this runs, so
    only real repeats are shortened.
    """
    order = {id(note): index for index, note in enumerate(notes)}
    by_pitch: dict[int, list[Note]] = {}
    for note in notes:
        by_pitch.setdefault(note.pitch, []).append(note)
    for group in by_pitch.values():
        group.sort(key=lambda n: n.start)
        for earlier, later in zip(group, group[1:]):
            latest_end = later.start - SAME_PITCH_GAP
            if earlier.end <= latest_end:
                continue
            trimmed = latest_end - earlier.start
            if trimmed < MIN_DETECTED_HOLD:   # note only just began; keep as is
                continue
            notes[order[id(earlier)]] = replace(earlier, duration=trimmed)
    return notes


def _apply_confidence_floor(
    notes: list[Note], floor: float, *, adaptive: bool = True
) -> list[Note]:
    """Drop the least confident notes.

    ``floor`` is the *budget*: the largest fraction of notes that may be
    dropped. The cut itself is placed at the **knee** of the confidence
    distribution - the widest gap between adjacent sorted confidences.

    A fixed percentile is the wrong tool here. A transcription's confidences
    are strongly bimodal: a cluster of real notes and a tail of noise.
    Cutting a fixed 10% off the bottom therefore throws away real notes on a
    clean transcription (the quietest real note is not the noisiest note),
    while leaving most of the junk in place on a noisy one. Cutting at the
    knee removes exactly the tail instead, so both cases improve.

    Falls back to the old behaviour - drop the lowest ``floor`` fraction -
    when the curve has no clear knee, or when the knee lies outside the
    budget.
    """
    if floor <= 0 or len(notes) <= 1:
        return notes

    ordered = sorted(notes, key=lambda n: n.confidence)
    n = len(ordered)
    budget = int(n * min(max(floor, 0.0), 0.95))
    if budget <= 0:
        return notes

    cut = budget  # the old behaviour, and the fallback
    if adaptive and n >= 8:
        confidences = [note.confidence for note in ordered]
        # The widest gap in the sorted curve, searched only inside the budget
        # so the cut can never exceed it.
        gaps = [
            (confidences[i] - confidences[i - 1], i) for i in range(1, budget + 1)
        ]
        width, index = max(gaps)
        typical = sorted(g for g, _ in gaps)[len(gaps) // 2]
        # A knee has to stand out from the rest of the curve; on a smooth
        # distribution the percentile cut is as good as any.
        if width >= max(3.0 * typical, 0.02):
            cut = index

    if cut <= 0:
        return notes
    kept_ids = {id(note) for note in ordered[cut:]}
    return [n for n in notes if id(n) in kept_ids]


def _normalise_velocities(notes: list[Note], *, low: int = 45, high: int = 127) -> list[Note]:
    """Stretch the observed velocity range onto a musical one.

    A transcription's raw amplitudes are not loudness. They cluster in a
    narrow band, so every note arrives at nearly the same volume and the
    piece plays flat - the internal synth's brightness follows velocity, so a
    uniform score sounds like a flat drone. Stretching the observed range
    (5th..95th percentile) onto a musical 45..127 restores the dynamics
    while preserving the relative order of every note.

    Scores that are already loud-and-quiet, or too short to judge, are left
    alone.
    """
    if len(notes) < 4:
        return notes
    values = sorted(n.velocity for n in notes)
    lo = values[max(0, int(len(values) * 0.05))]
    hi = values[min(len(values) - 1, int(len(values) * 0.95))]
    if hi - lo < 1:
        return notes
    span = high - low
    out: list[Note] = []
    for n in notes:
        value = low + round((n.velocity - lo) * span / (hi - lo))
        out.append(replace(n, velocity=max(1, min(127, value))))
    return out


#: A same-pitch event this long after the previous attack is a genuine
#: re-strike, not a detector fragment - keep both notes (an over-extended
#: first duration must not swallow a fast repeat).
REARTICULATION_MIN_START = 0.06

#: Silence left before a same-pitch re-strike when the earlier note is cut.
SAME_PITCH_GAP = 0.020

#: A same-pitch note is never cut shorter than this (the detector's own floor).
MIN_DETECTED_HOLD = 0.045


def _merge_frames(notes: list[Note], gap: float, min_duration: float) -> list[Note]:
    """Merge adjacent same-pitch notes and drop micro-fragments.

    Fragments of one sustained note arrive as events with small gaps (or even
    overlapping, because Basic Pitch over-extends durations). Those are joined
    so the note rings continuously. A clearly later, comparably loud attack is
    preserved as a repeat instead of being folded into the previous note.
    """
    notes = sorted(notes, key=lambda n: (n.pitch, n.start))
    merged: list[Note] = []
    for n in notes:
        if merged and merged[-1].pitch == n.pitch and n.start - merged[-1].end <= gap:
            last = merged[-1]
            start_delta = n.start - last.start
            # A positive gap means the detector simply lost a few frames inside
            # one held note, so join it. Overlap is ambiguous (an over-extended
            # duration hides the previous release): keep it separate only when
            # a clearly later, comparably loud attack shows it is a re-strike.
            rearticulated = (
                n.start < last.end
                and start_delta >= REARTICULATION_MIN_START
                and n.velocity >= max(1.0, last.velocity * 0.7)
            )
            if rearticulated:
                merged.append(n)
                continue
            # A re-strike made *inside* the note's 60 ms onset smear (one rapid
            # repeated key) must not be bridged: welding it into a single
            # over-extended note is what left a later stage with nothing but a
            # staccato blip to keep. Overlapping events of one pitch are two
            # attacks (an over-extended duration, not a dropped frame), so only
            # a *gap* after the note has already ended is joined.
            if n.start < last.end or n.start - last.start <= REARTICULATION_MIN_START:
                merged.append(n)
                continue
            merged[-1] = Note(
                pitch=last.pitch, start=last.start,
                duration=max(n.end, last.end) - last.start,
                velocity=max(last.velocity, n.velocity),
                confidence=max(last.confidence, n.confidence),
                hand=last.hand, source=last.source,
            )
        else:
            merged.append(n)
    return [n for n in merged if n.duration >= min_duration]


def snap_chord_onsets(
    notes: list[Note], window: float = 0.030
) -> list[Note]:
    """Pull near-simultaneous onsets into one crisp chord attack.

    Basic Pitch reports each voice of a chord a few milliseconds apart, so a
    chord arrives as a sloppy flam or a tiny arpeggio. Every note whose start is
    within ``window`` of the cluster's first onset is moved onto that onset and
    its duration is extended so its release is unchanged.

    A deliberate fast run is preserved: the default 30 ms window is below the
    ~40 ms gap of a quick passage. A same-pitch repeat is also never snapped
    onto itself, because a 20 ms re-strike is real music (and Roblox needs the
    release gap), not detector smear.
    """
    if window <= 0 or len(notes) < 2:
        return list(notes)

    ordered = sorted(notes, key=lambda n: (n.start, n.pitch))
    out: list[Note] = []
    cluster: list[Note] = []
    anchor = 0.0
    for note in ordered:
        if not cluster or note.start - anchor <= window:
            if not cluster:
                anchor = note.start
            cluster.append(note)
        else:
            out.extend(_snap_cluster(cluster))
            cluster = [note]
            anchor = note.start
    out.extend(_snap_cluster(cluster))
    return out


def _snap_cluster(cluster: list[Note]) -> list[Note]:
    """Snap one onset cluster to its earliest attack (preserve releases)."""
    if len(cluster) <= 1:
        return list(cluster)
    target = min(n.start for n in cluster)
    seen: set[int] = set()
    snapped: list[Note] = []
    for note in cluster:
        if note.start == target:
            snapped.append(note)
            seen.add(note.pitch)
        elif note.pitch in seen:
            # Same-pitch repeat inside the window: keep it as a real re-strike.
            snapped.append(note)
        else:
            snapped.append(replace(
                note, start=target,
                duration=max(0.0, note.end - target),
            ))
            seen.add(note.pitch)
    return snapped


def transcribe(path: str | os.PathLike, settings: TranscribeSettings | None = None) -> list[Note]:
    """Run the configured transcription engine over a mono file."""
    settings = settings or TranscribeSettings()
    path = Path(path)
    if settings.engine == "basic-pitch":
        notes = _transcribe_basic_pitch(path, settings)
    elif settings.engine == "pyin":
        notes = _transcribe_pyin(path, settings)
    elif settings.engine == "crepe":
        notes = _transcribe_crepe(path, settings)
    else:
        raise ValueError(f"unknown transcription engine: {settings.engine}")

    # Merge fragments before cutting confidences: a held note's later frames
    # may be weaker than its attack, and cutting first would truncate the note.
    notes = _merge_frames(notes, settings.merge_gap, settings.min_duration)
    if settings.resolve_same_pitch:
        notes = _resolve_same_pitch(notes)
    notes = _apply_confidence_floor(
        notes, settings.confidence_floor, adaptive=settings.adaptive_confidence
    )
    if settings.normalise_velocity:
        notes = _normalise_velocities(notes)
    # Crisp chord attacks: pull AI-timed voices onto one onset. This runs after
    # merging (which decides what is a sustain vs a repeat) and before the
    # optional musical grid quantiser.
    if settings.chord_snap_ms > 0:
        notes = snap_chord_onsets(notes, settings.chord_snap_ms / 1000.0)
    if settings.quantize_grid > 0:
        notes = schedule.quantize_notes(notes, settings.quantize_grid, settings.quantize_strength)
    notes.sort(key=lambda n: (n.start, n.pitch))
    return notes


def audio_to_score(
    path: str | os.PathLike,
    *,
    title: str | None = None,
    settings: TranscribeSettings | None = None,
    work_dir: str | os.PathLike | None = None,
) -> Score:
    """Full Path B: decode -> transcribe -> tempo -> :class:`Score`."""
    path = Path(path)
    wav = decode_to_wav(path, work_dir and (Path(work_dir) / f"{path.stem}.wav"))
    notes = transcribe(wav, settings)
    bpm = estimate_tempo(wav)
    return Score(
        title=title or path.stem,
        notes=notes,
        tempo_map=[(0.0, bpm)],
        source_kind="audio",
        source_ref=str(path),
    )


def youtube_to_score(
    url: str,
    *,
    work_dir: str | os.PathLike,
    title: str | None = None,
    settings: TranscribeSettings | None = None,
) -> tuple[Score, Path]:
    """Download YouTube audio (audio-only), then run the audio pipeline."""
    wav = download_youtube(url, work_dir)
    score = audio_to_score(wav, title=title or wav.stem, settings=settings, work_dir=work_dir)
    score.source_kind = "audio"
    score.source_ref = url
    return score, wav
