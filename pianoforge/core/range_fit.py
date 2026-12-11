"""Non-destructive range fitting: fold, transpose and re-voice a copy of a
score so it sits inside the JJS Advanced keyboard (C2..C7).
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field

from . import analysis, piano_map
from .models import Note, Score

_EPS = 1e-6

#: Largest whole-song transpose the UI offers (the Pitch / Octave Shift slider).
PITCH_SHIFT_LIMIT = 12

#: First sub-bass note that folds up exactly one octave. F1..B1 (MIDI 29..35)
#: is the range a piano/YouTube bass line most often uses below C2; lifting it
#: a single octave keeps the bass line in its own register instead of chasing
#: the melody two octaves up. Deeper notes still use the neighbour-aware fold.
SUB_BASS_FOLD_FLOOR = 29  # F1


@dataclass(frozen=True)
class FitAction:
    kind: str  # 'fold' | 'octave_down' | 'transpose' | 'revoice'
    index: int  # note index (-1 for whole-score actions)
    pitch_before: int
    pitch_after: int
    flagged: bool  # True when the change is potentially audible
    detail: str


@dataclass
class FitResult:
    score: Score
    actions: list[FitAction] = field(default_factory=list)
    transposition: int = 0

    @property
    def folded(self) -> int:
        return sum(1 for a in self.actions if a.kind == "fold")

    @property
    def revoiced(self) -> int:
        return sum(1 for a in self.actions if a.kind == "revoice")

    @property
    def flagged(self) -> list[FitAction]:
        return [a for a in self.actions if a.flagged]


def _replace(note: Note, **changes) -> Note:
    data = note.to_dict()
    data.update(changes)
    return Note.from_dict(data)


#: Tolerance used when two notes are considered to sound at the same time
#: (positives overlap slightly: a note reaching into the next one still twins).
_TWIN_EPS = 1e-3


def _overlap(a: Note, b: Note, eps: float = _TWIN_EPS) -> bool:
    return a.start < b.end + eps and b.start < a.end + eps


def _octave_up(pitch: int, minimum: int) -> int:
    while pitch < minimum:
        pitch += 12
    return pitch


def _octave_down(pitch: int, maximum: int) -> int:
    while pitch > maximum:
        pitch -= 12
    return pitch


def _pitch_candidates(pitch: int, profile) -> list[int]:
    """Every octave of ``pitch`` that lands inside the playable profile."""
    first = profile.min_pitch + ((pitch - profile.min_pitch) % 12)
    return list(range(first, profile.max_pitch + 1, 12))


def _nearest_in_range(pitch: int, profile, reference: int | None = None) -> int:
    """Fold ``pitch`` into range, preferring the octave nearest ``reference``.

    The old rule always chose the octave closest to the range boundary, which
    can leap a stray high note down to C7 even when the surrounding melody
    lives around C6. Using the neighbouring pitch as a reference keeps the
    line in its own register instead of producing a jarring octave jump.
    """
    if profile.contains(pitch):
        return pitch
    candidates = _pitch_candidates(pitch, profile)
    if not candidates:
        return pitch
    if reference is None:
        return candidates[0] if pitch < profile.min_pitch else candidates[-1]
    return min(candidates, key=lambda p: (abs(p - reference), abs(p - pitch), p))


class _OnsetIndex:
    """Onset-sorted view of a score, for neighbour lookups while fitting.

    ``fit_to_profile`` used to scan every note whenever it re-voiced a stray
    one (and again to look for an octave twin), so a heavy score cost
    O(n^2). The note order is stable across the fit, so one index of the
    onsets serves every lookup afterwards.
    """

    __slots__ = ("notes", "onsets", "order", "_sounding", "_groups",
                 "_snapshot")

    def __init__(self, notes: list[Note]) -> None:
        self.notes = notes
        self.order = sorted(range(len(notes)), key=lambda j: notes[j].start)
        self.onsets = [notes[j].start for j in self.order]
        self._sounding: dict[int, list[int]] = {}
        self._groups: dict[int, list[int]] = {}
        self._snapshot = None

    def _sounding_notes(self, index: int) -> list[int]:
        members = self._sounding.get(index)
        if members is None:
            note = self.notes[index]
            members = []
            t = note.start
            order = self.order
            lo, hi = 0, len(order)  # first note starting within eps of t
            while lo < hi:
                mid = (lo + hi) // 2
                if self.notes[order[mid]].start < t - _TWIN_EPS:
                    lo = mid + 1
                else:
                    hi = mid
            for pos in range(lo, len(order)):
                j = order[pos]
                other = self.notes[j]
                if other.start > note.end + _TWIN_EPS:
                    break
                if j != index and _overlap(note, other):
                    members.append(j)
            self._sounding[index] = members
        return members

    def neighbour_pitch(self, target: int, *, gap: float = 0.02) -> int | None:
        """Pitch of the nearest non-simultaneous note, preferring the previous.

        Chord tones start together and would drag the reference the wrong way,
        so they are skipped: the window is strictly outside the gap on both
        sides, as the old full scan had it. A leading note uses the next note
        instead.
        """
        t = self.notes[target].start
        onsets = self.onsets

        # Newest onset before the gap (its highest index wins on a tie).
        pos = bisect.bisect_left(onsets, t - gap) - 1
        if pos >= 0:
            return self.notes[self._tie_group(pos)[-1]].pitch

        # Earliest onset after the gap (its lowest index wins on a tie).
        pos = bisect.bisect_right(onsets, t + gap)
        if pos < len(onsets):
            return self.notes[self._tie_group(pos)[0]].pitch
        return None

    def _tie_group(self, pos: int) -> list[int]:
        """Note positions sharing the onset at ``pos``, ascending."""
        onset = bisect.bisect_left(self.onsets, self.onsets[pos])
        stop = bisect.bisect_right(self.onsets, self.onsets[pos])
        return list(range(onset, stop))
    def has_twin(self, index: int, pitch: int) -> bool:
        """Whether a note of ``pitch`` sounds at the same time as ``index``."""
        return any(self.notes[j].pitch == pitch
                   for j in self._sounding_notes(index))

def _prominence(note: Note) -> tuple[float, float]:
    return (note.velocity * note.confidence, note.duration)


def _dedupe(notes: list[Note]) -> list[Note]:
    """Collapse exact duplicates, keeping the most prominent performance."""
    index: dict[tuple[int, int], int] = {}
    out: list[Note] = []
    for note in notes:
        key = (note.pitch, round(note.start * 1000))
        if key in index:
            current = out[index[key]]
            if _prominence(note) > _prominence(current):
                out[index[key]] = note
            continue
        index[key] = len(out)
        out.append(note)
    return out


def _body_octave_shift(pitches: list[int], maximum: int) -> int:
    """Octaves to transpose a whole score down so its *body* fits under C7.

    A single stray high note (a run-away harmonic, a cymbal) must not drag the
    entire song down an octave and into a muddy register. So for a score with
    enough notes we look at the ~80th percentile - transpose only when the bulk
    of the material really does sit above the ceiling - and let the individual
    outliers be re-voiced afterwards. Short snippets fall back to the maximum.
    """
    ordered = sorted(pitches)
    if not ordered:
        return 0
    body = ordered[int(len(ordered) * 0.8)] if len(ordered) >= 8 else ordered[-1]
    shift = 0
    while body > maximum:
        body -= 12
        shift -= 12
    return shift


def shift_pitch(score: Score, semitones: int) -> Score:
    """Return ``score`` moved by ``semitones`` (a no-op for 0).

    This is the user's own transpose, not a range fold: it is applied to the
    original *before* :func:`fit_to_profile`, so the song is played in the
    new key as far as the keyboard allows and only the out-of-range notes
    are folded back. Notes are clamped to the MIDI range, so a +12 on a song
    that already reaches C8 cannot produce an unplayable pitch.
    """
    offset = int(semitones)
    if offset == 0 or not score.notes:
        return score
    notes = [
        _replace(n, pitch=max(0, min(127, n.pitch + offset)))
        for n in score.notes
    ]
    return score.copy(notes=notes)

def fit_to_profile(
    score: Score,
    profile=None,
    *,
    enable_fold: bool = True,
    enable_transpose: bool = False,
    transpose: int | None = None,
    enable_white_key_transpose: bool = False,
    enable_revoice: bool = True,
    dedupe: bool = True,
) -> FitResult:
    """Return a new :class:`Score` re-fitted into ``profile``.

    The original score is never mutated. Every change is recorded in the
    returned :class:`FitResult` so the UI can highlight flagged edits.
    """
    profile = profile or piano_map.DEFAULT_PROFILE
    notes = list(score.notes)
    actions: list[FitAction] = []
    total_shift = 0

    # 0) Optional key re-centre onto white keys (opt-in; for audio imports a
    #    black-heavy transcription makes the Shift choreography thrash and the
    #    timing smear, so moving the whole key onto white keys is a big win).
    if enable_white_key_transpose:
        wk = analysis.suggest_white_key_transposition(notes, profile)
        if wk:
            notes = [_replace(n, pitch=n.pitch + wk) for n in notes]
            total_shift += wk
            actions.append(FitAction(
                kind="white_key", index=-1, pitch_before=-1, pitch_after=-1,
                flagged=False,
                detail=f"transposed {wk:+d} semitone(s) onto white keys",
            ))

    # 1) Octave fold: anything below C2 is lifted by octaves. Prefer the fold
    #    that continues the melodic line, but never chase a high chord tone
    #    more than an octave above the range floor (that would turn a bass note
    #    into an accidental melody note).
    if enable_fold:
        source = list(notes)
        index_of = _OnsetIndex(notes)
        for i, n in enumerate(notes):
            if n.pitch < profile.min_pitch:
                if SUB_BASS_FOLD_FLOOR <= n.pitch < profile.min_pitch:
                    # F1..B1: exactly +12 into C2..C7, so the bass keeps its
                    # presence instead of jumping into the melody's octave.
                    target = n.pitch + 12
                else:
                    reference = index_of.neighbour_pitch(i)
                    candidates = _pitch_candidates(n.pitch, profile)
                    target = _nearest_in_range(n.pitch, profile, reference)
                    if candidates:
                        target = min(target, candidates[0] + 12)
                twin = index_of.has_twin(i, target)
                notes[i] = _replace(n, pitch=target)
                actions.append(FitAction(
                    kind="fold", index=i, pitch_before=n.pitch, pitch_after=target,
                    flagged=not twin,
                    detail=("folded octave up (octave twin - lossless)" if twin
                            else "folded octave up (solo note - flagged)"),
                ))

    # 2) Octave transpose down, but only when the score's *body* sits above the
    #    ceiling - a few stray high notes are re-voiced individually in step 4
    #    instead of dragging the whole piece into a low register.
    shift_down = _body_octave_shift([n.pitch for n in notes], profile.max_pitch)
    if shift_down:
        notes = [_replace(n, pitch=n.pitch + shift_down) for n in notes]
        total_shift += shift_down
        actions.append(FitAction(
            kind="octave_down", index=-1, pitch_before=-1, pitch_after=-1,
            flagged=False,
            detail=f"transposed whole score down {-shift_down // 12} octave(s)",
        ))

    # 3) Optional whole-score key transpose.
    shift = 0
    if enable_transpose:
        if transpose is not None:
            shift = transpose
        else:
            shift = analysis.suggest_transposition(score, profile).semitones
    if shift:
        notes = [_replace(n, pitch=n.pitch + shift) for n in notes]
        total_shift += shift
        actions.append(FitAction(
            kind="transpose", index=-1, pitch_before=-1, pitch_after=-1,
            flagged=False, detail=f"transposed {shift:+d} semitone(s)",
        ))

    # 4) Re-voice any stragglers by the octave that best continues the line
    #    (always flagged). This keeps a stray C8 near a C6 melody instead of
    #    snapping it to C7 just because C7 is the ceiling.
    if enable_revoice:
        index_of = _OnsetIndex(notes)
        for i, n in enumerate(notes):
            if not profile.contains(n.pitch):
                reference = index_of.neighbour_pitch(i)
                target = _nearest_in_range(n.pitch, profile, reference)
                notes[i] = _replace(n, pitch=target)
                actions.append(FitAction(
                    kind="revoice", index=i, pitch_before=n.pitch, pitch_after=target,
                    flagged=True, detail="re-voiced into playable range",
                ))

    if dedupe:
        notes = _dedupe(notes)

    out = score.copy(notes=notes)
    return FitResult(out, actions, total_shift)