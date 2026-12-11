"""Pitch-class analysis: range stats, histograms and Krumhansl-Schmuckler
key detection, plus a range-aware transposition suggestion.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import Note, Score

_PITCH_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Krumhansl-Schmuckler key profiles.
MAJOR_PROFILE = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
MINOR_PROFILE = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]


@dataclass(frozen=True)
class KeyEstimate:
    tonic: int  # pitch class 0..11
    mode: str  # 'major' | 'minor'
    correlation: float

    @property
    def name(self) -> str:
        return f"{_PITCH_NAMES[self.tonic]} {self.mode}"


@dataclass(frozen=True)
class RangeReport:
    low: int | None
    high: int | None
    span: int
    total: int
    out_of_range: int
    below: int
    above: int
    white: int
    black: int

    @property
    def fits(self) -> bool:
        return self.out_of_range == 0


def pitch_class_histogram(notes, *, weighted: bool = True) -> list[float]:
    """12-bin histogram. Weighted (default) by duration * velocity."""
    hist = [0.0] * 12
    for n in notes:
        weight = 1.0
        if weighted:
            weight = max(n.duration, 1e-6) * (max(n.velocity, 1) / 127.0)
        hist[n.pitch % 12] += weight
    return hist


def _pearson(x: list[float], y: list[float]) -> float:
    n = len(x)
    mx = sum(x) / n
    my = sum(y) / n
    dx = [xi - mx for xi in x]
    dy = [yi - my for yi in y]
    num = sum(a * b for a, b in zip(dx, dy))
    den = (sum(a * a for a in dx) ** 0.5) * (sum(b * b for b in dy) ** 0.5)
    if den == 0:
        return 0.0
    return num / den


def detect_key(notes) -> KeyEstimate:
    """Krumhansl-Schmuckler key estimation over all 24 major/minor keys."""
    hist = pitch_class_histogram(notes)
    best = KeyEstimate(0, "major", -2.0)
    for mode, profile in (("major", MAJOR_PROFILE), ("minor", MINOR_PROFILE)):
        for tonic in range(12):
            # Rotate the profile so its tonic aligns with the candidate tonic.
            rotated = [profile[(pc - tonic) % 12] for pc in range(12)]
            corr = _pearson(hist, rotated)
            if corr > best.correlation:
                best = KeyEstimate(tonic, mode, corr)
    return best


def range_report(score: Score, profile=None) -> RangeReport:
    from . import piano_map

    profile = profile or piano_map.DEFAULT_PROFILE
    if not score.notes:
        return RangeReport(None, None, 0, 0, 0, 0, 0, 0, 0)
    pitches = [n.pitch for n in score.notes]
    below = sum(1 for p in pitches if p < profile.min_pitch)
    above = sum(1 for p in pitches if p > profile.max_pitch)
    white = sum(1 for p in pitches if p % 12 not in (1, 3, 6, 8, 10))
    return RangeReport(
        low=min(pitches),
        high=max(pitches),
        span=max(pitches) - min(pitches),
        total=len(pitches),
        out_of_range=below + above,
        below=below,
        above=above,
        white=white,
        black=len(pitches) - white,
    )


@dataclass(frozen=True)
class TranspositionSuggestion:
    semitones: int
    out_of_range_before: int
    out_of_range_after: int
    key: KeyEstimate

    @property
    def rationale(self) -> str:
        if self.semitones == 0:
            return "no transposition needed"
        direction = "up" if self.semitones > 0 else "down"
        return (
            f"transpose {direction} {abs(self.semitones)} semitone(s) "
            f"(key {self.key.name}): {self.out_of_range_before} -> "
            f"{self.out_of_range_after} out-of-range notes"
        )


def _count_out_of_range(pitches, profile) -> int:
    return sum(1 for p in pitches if not profile.contains(p))


def _fold_pitch_into_range(pitch: int, profile) -> int:
    """Fold ``pitch`` into ``profile`` by octaves (nearest boundary)."""
    lo, hi = profile.min_pitch, profile.max_pitch
    for _ in range(12):
        if pitch < lo:
            pitch += 12
        elif pitch > hi:
            pitch -= 12
        else:
            return pitch
    return max(lo, min(hi, pitch))


def _onset_voice_lines(notes, *, window: float = 0.020) -> tuple[list[int], list[int]]:
    """Return the (melody, bass) pitch contour, one value per onset slice.

    A chord attack is far more useful than its individual notes: the highest
    note is the melody and the lowest is the bass, and those are the lines a
    transposition must keep intact. Notes whose onsets are within ``window``
    of each other form one slice.
    """
    ordered = sorted(notes, key=lambda n: (n.start, n.pitch))
    melody: list[int] = []
    bass: list[int] = []
    i = 0
    while i < len(ordered):
        anchor = ordered[i].start
        j = i
        while j < len(ordered) and ordered[j].start - anchor <= window:
            j += 1
        cluster = ordered[i:j]
        melody.append(max(cluster, key=lambda n: n.pitch).pitch)
        bass.append(min(cluster, key=lambda n: n.pitch).pitch)
        i = j
    return melody, bass


def _line_fold_metrics(line: list[int], shift: int, profile) -> tuple[int, int]:
    """Return ``(out_of_range, octave_splits)`` for a shifted voice line.

    ``octave_splits`` counts adjacent notes whose interval changes when one of
    them has to be folded by an octave - the awkward octave jump that makes a
    phrase sound broken. A transposition that keeps a line in range throughout
    scores zero here.
    """
    if not line:
        return 0, 0
    shifted = [p + shift for p in line]
    folded = [_fold_pitch_into_range(p, profile) for p in shifted]
    out = sum(1 for p in shifted if not profile.contains(p))
    splits = 0
    for i in range(1, len(line)):
        if (folded[i] - folded[i - 1]) != (line[i] - line[i - 1]):
            splits += 1
    return out, splits


def _transposition_cost(
    notes, shift: int, profile, melody: list[int], bass: list[int]
) -> float:
    """Lower is better: white keys first, then range/voice/interval integrity."""
    pitches = [n.pitch for n in notes]
    total = max(1, len(pitches))
    black = _black_fraction(pitches, shift)
    folds = _count_out_of_range([p + shift for p in pitches], profile) / total
    mel_out, mel_splits = _line_fold_metrics(melody, shift, profile)
    bass_out, bass_splits = _line_fold_metrics(bass, shift, profile)
    voices = max(1, len(melody) + len(bass))
    voice_out = (mel_out + bass_out) / voices
    pairs = max(1, len(melody) + len(bass) - 2)
    splits = (mel_splits + bass_splits) / pairs
    return (4.0 * black + 2.0 * folds + 2.0 * voice_out
            + 1.5 * splits + 0.02 * abs(shift))


#: Pitch classes played by a black key in JJS Advanced (Shift + letter).
_BLACK_PCS = {1, 3, 6, 8, 10}


def _black_fraction(pitches: list[int], shift: int = 0) -> float:
    if not pitches:
        return 0.0
    return sum(1 for p in pitches if (p + shift) % 12 in _BLACK_PCS) / len(pitches)


def suggest_white_key_transposition(
    notes, profile=None, *, max_shift: int = 6, min_improvement: float = 0.15
) -> int:
    """Semitone shift (in ``[-max_shift, max_shift]``) that puts the most notes
    on white keys while keeping the music playable and intact.

    A black key is Shift + letter in JJS, so a black-heavy transcription makes
    the Shift choreography thrash and smears the timing. Whole-key transposing
    preserves every interval (the melody is unchanged, only its key moves), and
    can lift a black-key key such as G#/Ab onto a white-key one such as G.

    The candidate shift is no longer chosen by white-key ratio alone. Each of
    the ``-6..+6`` semitone shifts is scored on a weighted combination of:

    * the fraction of notes on black keys (the main cost),
    * how many notes fall outside C2..C7 and must be octave-folded,
    * whether the **melody** and **bass** voice lines stay in range, and
    * whether folding introduces awkward octave splits *inside a phrase*.

    A shift is only returned when it clearly helps (``min_improvement`` of the
    notes become white); ties break toward the smaller move. Returns ``0`` when
    no worthwhile shift exists.
    """
    from . import piano_map

    profile = profile or piano_map.DEFAULT_PROFILE
    pitches = [n.pitch for n in notes]
    if not pitches:
        return 0

    melody, bass = _onset_voice_lines(notes)
    best_shift = 0
    best_cost: float | None = None
    for magnitude in range(0, max_shift + 1):
        options = (0,) if magnitude == 0 else (magnitude, -magnitude)
        for shift in options:
            cost = _transposition_cost(notes, shift, profile, melody, bass)
            if best_cost is None or cost < best_cost - 1e-12:
                best_cost = cost
                best_shift = shift

    base_black = _black_fraction(pitches, 0)
    best_black = _black_fraction(pitches, best_shift)
    if base_black - best_black >= min_improvement:
        return best_shift
    return 0


def _register_centre(notes) -> float:
    """Duration-weighted median pitch.

    The mean of ``min`` and ``max`` is easily dragged by one stray high note,
    which made the transposition scorer prefer a shift that fixed the outlier
    while pushing the actual melody off-centre. Weighting by duration tracks
    where the *music* lives, so the chosen shift keeps the body of the piece
    in a natural register.
    """
    if not notes:
        return 0.0
    ordered = sorted(notes, key=lambda n: n.pitch)
    total = sum(max(n.duration, 0.01) for n in ordered)
    half = total / 2.0
    accumulated = 0.0
    for note in ordered:
        accumulated += max(note.duration, 0.01)
        if accumulated >= half:
            return float(note.pitch)
    return float(ordered[-1].pitch)


def suggest_transposition(score: Score, profile=None, *, max_shift: int = 12) -> TranspositionSuggestion:
    """Pick the semitone shift that brings the most notes into range.

    Within the shifts that fix (or equally improve) the out-of-range notes,
    the scorer now prefers the one that keeps the duration-weighted body of the
    piece nearest the middle of the keyboard, then the smallest move, then the
    whiter key. This avoids pulling a whole song down an octave to rescue one
    stray note - and avoids suggesting a shift that leaves the melody at the
    very top or bottom of the playable range.
    """
    from . import piano_map

    profile = profile or piano_map.DEFAULT_PROFILE
    pitches = [n.pitch for n in score.notes]
    key = detect_key(score.notes)
    before = _count_out_of_range(pitches, profile)
    if not pitches:
        return TranspositionSuggestion(0, 0, 0, key)

    target_centre = (profile.min_pitch + profile.max_pitch) / 2
    body_centre = _register_centre(score.notes)
    melody, bass = _onset_voice_lines(score.notes)
    best_shift = 0
    best_score = None
    for shift in range(-max_shift, max_shift + 1):
        shifted = [p + shift for p in pitches]
        remaining = _count_out_of_range(shifted, profile)
        centre = body_centre + shift
        black = _black_fraction(shifted)
        mel_out, mel_splits = _line_fold_metrics(melody, shift, profile)
        bass_out, bass_splits = _line_fold_metrics(bass, shift, profile)
        # Range/register dominate; voice integrity is a tie-breaker so a shift
        # that leaves a melody phrase intact wins over one that octave-splits it.
        score_tuple = (
            remaining,
            abs(centre - target_centre),
            abs(shift),
            black,
            mel_out + bass_out,
            mel_splits + bass_splits,
        )
        if best_score is None or score_tuple < best_score:
            best_score = score_tuple
            best_shift = shift
    after = _count_out_of_range([p + best_shift for p in pitches], profile)
    return TranspositionSuggestion(best_shift, before, after, key)
