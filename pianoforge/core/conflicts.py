"""Physical-key collision detection and resolution.

A white key and the black key immediately to its right share one physical
keyboard key (``s`` = C5, ``Shift+s`` = C#5). When their time spans overlap
the macro cannot play both, so each collision offers a per-note fix.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass

from . import keymap
from .models import Note, Score

#: Sentinel so ``settings``/UI can list the available strategies.
STRATEGIES = (
    "offset_black",  # let the shared key finish the black note, then the white
    "split_white",   # alone: play the whole white note, then the black
    "merge",         # drop one overlapping note (flagged)
    "revoice_white", # octave-shift the white note away from the collision
    "revoice_black", # octave-shift the black note away from the collision
    "manual",        # leave it for the user to drag on the piano roll
)

_GAP = 0.005
_EPS = 1e-4

#: A note is never cut shorter than this when it has to make room for its sharp.
_MIN_PIECE = 0.02



@dataclass(frozen=True, slots=True)
class Conflict:
    physical_key: str
    kind: str  # 'shift' (white vs its sharp) | 'duplicate'
    first_index: int
    second_index: int
    first_pitch: int
    second_pitch: int
    overlap_start: float
    overlap_end: float
    white_index: int | None = None
    black_index: int | None = None

    @property
    def overlap(self) -> float:
        return max(0.0, self.overlap_end - self.overlap_start)

    def describe(self) -> str:
        a = keymap.midi_note_name(self.first_pitch)
        b = keymap.midi_note_name(self.second_pitch)
        if self.kind == "shift":
            return (f"'{self.physical_key}' stores {a} and Shift+'{self.physical_key}' "
                    f"stores {b}; they overlap by {self.overlap * 1000:.0f} ms")
        return f"duplicate {a} on '{self.physical_key}'"


def _overlaps(a: Note, b: Note) -> bool:
    return a.start < b.end - _EPS and b.start < a.end - _EPS


def _overlap_pairs(notes: list[Note], indices: list[int]) -> list[tuple[int, int]]:
    """Every ``(a, b)`` positional pair whose spans overlap, in one sweep.

    Notes of one pitch are bucketed by onset (Black-MIDI files stack tens of
    identical attacks on one millisecond), so notes sharing an onset never
    compare against each other: any two of them would collide. Each bucket
    then walks back over the single notes still sounding. A full arrangement
    costs O(n log n + overlapping pairs) instead of the O(n^2) all-pairs scan
    that froze the UI once a score was a heavy MIDI.
    """
    if len(indices) < 2:
        return []
    buckets: dict[float, list[int]] = {}
    for i in indices:
        buckets.setdefault(notes[i].start, []).append(i)
    if len(buckets) == 1:
        first = buckets[next(iter(buckets))]
        return [(first[a], first[b]) for a in range(len(first))
                for b in range(a + 1, len(first))]

    onsets = sorted(buckets)
    pairs: list[tuple[int, int]] = []
    sounding: list[int] = []  # notes of earlier onsets still sounding
    for onset in onsets:
        group = buckets[onset]
        for back in sounding:
            end = notes[back].end
            if onset < end - _EPS:
                pairs.extend((back, member) for member in group)
        if len(group) > 1:
            pairs.extend((group[a], group[b]) for a in range(len(group))
                          for b in range(a + 1, len(group)))
        sounding.append(group[0])
        sounding = [i for i in sounding if notes[i].end - _EPS > onset]
    return pairs


def _shift_pairs(notes: list[Note], whites: list[int], blacks: list[int],
                 *, origin: float | None = None,
                 padding: float | None = 0.0) -> list[tuple[int, int]]:
    """``(white, black)`` positional pairs whose spans overlap (a sweep).

    ``padding`` widens each white note on both sides; ``origin`` leaves out
    the whites that end more than ``padding`` before it. ``auto_resolve`` uses
    both to re-sweep the vicinity of a fix that could nudge two notes together.

    Every pair kept satisfies ``black.start < white.end + padding`` and
    ``white.start < black.end + padding``, i.e. ``overlap_start > origin - 2 *
    padding``, so a fix's window really is small. (The old filter compared
    only against the white onset, so one long white note pulled in every sharp
    struck under it - ``4 * padding`` seconds of the score - and a re-sweep on
    a dense two-hand file returned thousands of unrelated conflicts.)

    Whites are bucketed by onset, and any two whites starting together are
    followed by the same blacks, so each bucket reads the black list once.

    ``padding=None`` means "no importance limit": a white note may be lifted
    an octave by a re-voice, so a *correct* re-sweep after one has to look at
    least that far ahead (a whole re-voice pass is the shorter way).
    """
    if not whites or not blacks:
        return []
    order = sorted(range(len(blacks)), key=lambda k: notes[blacks[k]].start)
    black_starts = [notes[blacks[k]].start for k in order]
    black_ends = [notes[blacks[k]].end for k in order]
    pad = 0.0 if padding is None else max(padding, 0.0)
    lo_eps = _EPS + pad

    buckets: dict[float, list[int]] = {}
    for wi in whites:
        onset = notes[wi].start
        if origin is not None and onset < origin - pad:
            continue
        buckets.setdefault(onset, []).append(wi)

    pairs: list[tuple[int, int]] = []
    for onset, group in buckets.items():
        reach_start = onset - pad
        lo, hi = 0, len(order)
        while lo < hi:
            mid = (lo + hi) // 2
            if black_ends[mid] > reach_start + _EPS:
                hi = mid
            else:
                lo = mid + 1
        # Blacks are sorted by onset, which is not sorted by end.
        reach_end = max(notes[wi].end for wi in group) + pad
        ahead = []  # blacks starting after the whole group's onsets
        for pos in range(lo, len(order)):
            if black_starts[pos] >= reach_end - lo_eps:
                break
            bi = blacks[order[pos]]
            if onset == black_starts[pos]:
                # Equal onsets share every black (the detect order exactly).
                ahead.append(bi)
                pairs.extend((wi, bi) for wi in group)
            elif notes[bi].end > reach_start:
                ahead.append(bi)
                for wi in group:
                    # Every white of this group ends at/after the far one's
                    # onset; only the ones still sounding when the black
                    # begins can reach it.
                    if notes[wi].start < notes[bi].end:
                        pairs.append((wi, bi))
    pairs.sort(key=lambda pair: (min(notes[pair[0]].start, notes[pair[1]].start),
                                 pair))
    return pairs


def _analyse(score: Score) -> dict[str, tuple[list[int], list[int]]]:
    """``{physical_key: (whites, blacks)}`` - the per-key buckets, in note order.

    One scan of the score. :func:`detect_conflicts` and the re-sweep of
    :func:`auto_resolve` both start here, and re-bucketing every note on every
    fix is what made resolving a heavy file quadratic.
    """
    notes = score.notes
    groups: dict[str, list[int]] = {}
    for i, n in enumerate(notes):
        pk = keymap.PITCH_KEYS.get(n.pitch)
        if pk is not None:
            groups.setdefault(pk.physical_key, []).append(i)
    keys = keymap.PITCH_KEYS
    return {
        physical: ([i for i in idxs if not keys[notes[i].pitch].black],
                   [i for i in idxs if keys[notes[i].pitch].black])
        for physical, idxs in groups.items()
    }


def _pairs(score: Score, indices: list[int], kind: str,
           physical_key: str) -> list[Conflict]:
    notes = score.notes
    out: list[Conflict] = []
    for i, j in _overlap_pairs(notes, indices):
        a, b = notes[i], notes[j]
        out.append(Conflict(
            physical_key=physical_key, kind=kind,
            first_index=i, second_index=j,
            first_pitch=a.pitch, second_pitch=b.pitch,
            overlap_start=max(a.start, b.start),
            overlap_end=min(a.end, b.end),
        ))
    return out


def detect_conflicts(score: Score) -> list[Conflict]:
    """Return every physical-key collision in ``score``.

    Notes are bucketed by physical key (61 of them), so the score is scanned
    once; inside a bucket only the white-vs-sharp overlaps and the duplicates
    of one pitch each are swept in time order.
    """
    notes = score.notes
    conflicts: list[Conflict] = []
    for physical, (whites, blacks) in _analyse(score).items():
        # White note overlapping its own sharp -> shift conflict.
        for wi, bi in _shift_pairs(notes, whites, blacks):
            w, b = notes[wi], notes[bi]
            conflicts.append(Conflict(
                physical_key=physical, kind="shift",
                first_index=wi, second_index=bi,
                first_pitch=w.pitch, second_pitch=b.pitch,
                overlap_start=max(w.start, b.start),
                overlap_end=min(w.end, b.end),
                white_index=wi, black_index=bi,
            ))
        # Same-pitch duplicates (no sharp involved, so no white/black pair).
        conflicts.extend(_pairs(score, whites, "duplicate", physical))
        conflicts.extend(_pairs(score, blacks, "duplicate", physical))

    conflicts.sort(key=lambda c: (c.overlap_start, c.physical_key))
    return conflicts


def _replace(note: Note, **changes) -> Note:
    data = note.to_dict()
    data.update(changes)
    return Note.from_dict(data)


def apply_fix(score: Score, conflict: Conflict, strategy: str) -> tuple[Score, str]:
    """Return (new_score, description) after applying strategy."""
    notes = list(score.notes)

    if conflict.kind == "duplicate":
        i, j = conflict.first_index, conflict.second_index
        early_i, late_i = (i, j) if notes[i].start <= notes[j].start else (j, i)
        early, late = notes[early_i], notes[late_i]
        # A same-pitch note that starts later while the earlier one still
        # sounds is a re-struck note (a legato repeat). Dropping one would
        # lose an attack, so trim only the overhang: the earlier note releases
        # just before the later one begins and both attacks play.
        if late.start > early.start + _EPS:
            trimmed = late.start - early.start - _GAP
            if _EPS < trimmed < early.duration:
                notes[early_i] = _replace(early, duration=trimmed)
                return score.copy(notes=notes), (
                    "re-struck " + keymap.midi_note_name(early.pitch) + " - trimmed to keep both attacks")
        drop = max(i, j)
        dropped = notes[drop]
        notes.pop(drop)
        return score.copy(notes=notes), (
            "merged duplicate " + keymap.midi_note_name(dropped.pitch))

    wi, bi = conflict.white_index, conflict.black_index
    if wi is None or bi is None:
        return score.copy(notes=notes), "manual (nothing to change)"

    white, black = notes[wi], notes[bi]

    if strategy == "split_white":
        # A held white key can only be shared with its own sharp when the
        # collision is at one of its edges. Any real overlap hands the
        # physical key over: the white note plays first without overlapping,
        # then the black note plays its full length. The white note is cut
        # only at the black note's attack (never chopped into fragments around
        # it), and when that would not leave it a usable length the black note
        # waits until it is released.
        head_dur = black.start - white.start
        if head_dur >= _MIN_PIECE:
            notes[wi] = _replace(white, duration=head_dur - _GAP / 2)
            return score.copy(notes=notes), "split white: white plays first, then its sharp"
        delta = max(white.end - black.start, 0.0) + _GAP
        notes[bi] = _replace(black, start=black.start + delta)
        return score.copy(notes=notes), (
            "split white: sharp overlaps the whole white note - offset it to keep both")

    if strategy == "offset_black":
        # The shared key plays the black note first (Shift down), then the
        # white note in full. Only whatever overhang the white note has past
        # the black one is shortened - a note that already ends first is never
        # touched, so an unrelated sharp no longer clips a sustained note.
        inner_end = min(white.end, black.end)
        inner_len = max(inner_end, black.start) - black.start
        black_start = min(black.start, white.start - _GAP)
        if black_start < 0.0 or black_start + inner_len > white.start - _EPS:
            # No room ahead of the white note: play the whole white note, then
            # the black one after it (same instrument, same result).
            notes[bi] = _replace(black, start=white.end + _GAP)
            return score.copy(notes=notes), (
                "offset black: white plays first, then the whole black note")
        notes[bi] = _replace(black, start=black_start, duration=inner_len)
        if white.end > inner_end + _EPS:
            notes[wi] = _replace(white, start=inner_end + _GAP,
                                 duration=white.end - inner_end - _GAP)
        return score.copy(notes=notes), (
            "offset black: black plays first, then the white key in full")

    if strategy == "merge":
        drop = bi if black.velocity <= white.velocity else wi
        dropped = notes[drop]
        notes.pop(drop)
        return score.copy(notes=notes), (
            "merged - dropped " + keymap.midi_note_name(dropped.pitch))

    if strategy == "revoice_black":
        target = black.pitch - 12 if black.pitch - 12 >= keymap.MIN_PITCH else black.pitch + 12
        notes[bi] = _replace(black, pitch=target)
        return score.copy(notes=notes), (
            "re-voiced black " + keymap.midi_note_name(black.pitch) + " -> "
            + keymap.midi_note_name(target))

    if strategy == "revoice_white":
        target = white.pitch + 12 if white.pitch + 12 <= keymap.MAX_PITCH else white.pitch - 12
        notes[wi] = _replace(white, pitch=target)
        return score.copy(notes=notes), (
            "re-voiced white " + keymap.midi_note_name(white.pitch) + " -> "
            + keymap.midi_note_name(target))

    return score.copy(notes=notes), "manual (unchanged)"


def auto_resolve(
    score: Score,
    *,
    white_strategy: str = "offset_black",
    black_strategy: str = "offset_black",
    max_passes: int = 64,
) -> tuple[Score, list[str]]:
    """Iteratively resolve collisions until none remain (or the pass budget).

    The white strategy is used when the white note starts at/after the black
    note (its onset is the one to adjust); the black strategy is used when the
    black note starts after the white note.

    Conflicts that share no note are independent, so one pass resolves a whole
    batch of them and re-detects once. The old loop queued every fix and
    re-swept the neighbourhood of each one, re-testing thousands of queued
    conflicts per fix; on a dense file that dominated everything and ``Rush E``
    froze the window for good. A fix only moves the two notes it names, so
    nothing else in the batch can observe its effect and the batch is exact.

    Duplicates are settled in the same spirit: a merge only shortens or removes
    a note, which cannot create a collision, so the whole duplicate list of a
    detection is resolved in one pass (and the far more common case - a
    Black-MIDI file holding several takes of one key - is cancelled before the
    first pass by :func:`_merge_redundant_duplicates`).
    """
    log: list[str] = []
    current = score
    previous = None
    for _ in range(max_passes):
        found = detect_conflicts(current)
        if not found:
            return current, log
        if previous is not None and len(found) >= previous:
            # A pass that settles nothing new is a tug of war between two
            # notes that really cannot share one key; more passes only churn.
            break
        previous = len(found)
        if any(c.kind == "duplicate" for c in found):
            notes = _separate_key_strikes(current.notes)
            if log.count("separated key strikes") == 0:
                log.append("separated key strikes")
            current = current.copy(notes=notes)
            continue
        batch: list[Conflict] = []
        used: set[int] = set()
        for conflict in found:
            if conflict.kind != "shift":
                continue
            w, b = conflict.white_index, conflict.black_index
            if w is None or b is None or w in used or b in used:
                continue
            used.add(w)
            used.add(b)
            batch.append(conflict)
        if not batch:
            break
        notes = list(current.notes)
        applied = False
        for conflict in batch:
            white = notes[conflict.white_index]
            black = notes[conflict.black_index]
            strategy = (white_strategy if black.start <= white.start
                        else black_strategy)
            before = (white.start, black.start)
            notes, desc = _fix_in_place(notes, conflict, strategy)
            if before != (notes[conflict.white_index].start,
                          notes[conflict.black_index].start):
                applied = True
            log.append(desc)
        if not applied:
            break  # only 'manual' (no-op) conflicts are left
        if len(log) > 200:
            log = log[:200]  # the list is a summary, not a transcript
        # A fix pulls a note in time, which can land it on the previous strike
        # of its own key; separate them here so a pass never introduces a
        # duplicate (that used to bounce back into a shift conflict forever).
        current = current.copy(notes=_separate_key_strikes(notes))
    remaining = detect_conflicts(current)
    if remaining:
        log.append(str(len(remaining)) + " conflict(s) remain (some notes "
                   "cannot share a key; resolve them on the piano roll)")
    return current, log


def _separate_key_strikes(notes: list[Note]) -> list[Note]:
    """Make every pitch's attacks strictly sequential, keeping all of them.

    Two notes of one pitch that sound together are one physical key, so they
    cannot be pressed at the same moment. Neither is thrown away: the earlier
    note is released a hair before the later attack (a legato re-strike keeps
    both attacks), and when it is too short to give up that gap the later
    attack is nudged past it. Walking each pitch once, left to right, settles
    the whole file in a single pass - iterating conflict by conflict instead
    let two shifted takes push each other back and forth and never converge.
    """
    by_pitch: dict[int, list[int]] = {}
    for i, note in enumerate(notes):
        by_pitch.setdefault(note.pitch, []).append(i)
    out = list(notes)
    changed = False
    for indices in by_pitch.values():
        if len(indices) < 2:
            continue
        indices.sort(key=lambda i: out[i].start)
        previous_i: int | None = None
        for index in indices:
            if previous_i is not None:
                previous = out[previous_i]
                note = out[index]
                if note.start < previous.end + _GAP:
                    trimmed = note.start - previous.start - _GAP
                    if trimmed >= _MIN_PIECE:
                        out[previous_i] = _replace(previous, duration=trimmed)
                    else:
                        out[index] = _replace(
                            note, start=previous.end + _GAP,
                            duration=max(note.duration, _MIN_PIECE))
                    changed = True
            previous_i = index
    return out if changed else notes


def _fix_in_place(notes: list[Note], conflict: Conflict,
                  strategy: str) -> tuple[list[Note], str]:
    """:func:`apply_fix` on a shared note list (shift conflicts only)."""
    wi, bi = conflict.white_index, conflict.black_index
    if wi is None or bi is None:
        return notes, "manual (nothing to change)"
    white, black = notes[wi], notes[bi]

    if strategy == "split_white":
        head_dur = black.start - white.start
        if head_dur >= _MIN_PIECE:
            notes[wi] = _replace(white, duration=head_dur - _GAP / 2)
            return notes, "split white: white plays first, then its sharp"
        delta = max(white.end - black.start, 0.0) + _GAP
        notes[bi] = _replace(black, start=black.start + delta)
        return notes, ("split white: sharp overlaps the whole white note - "
                       "offset it to keep both")

    if strategy == "offset_black":
        inner_end = min(white.end, black.end)
        inner_len = max(inner_end, black.start) - black.start
        black_start = min(black.start, white.start - _GAP)
        if black_start < 0.0 or black_start + inner_len > white.start - _EPS:
            # No room ahead of the white note. When the sharp has already been
            # sounding for a usable while, letting it release just before the
            # white attack keeps both notes without moving anything (a move can
            # land on the next strike of that key and cascade); otherwise the
            # whole white note plays first and the sharp waits its turn.
            lead = white.start - _GAP - black.start
            if lead >= _MIN_PIECE:
                notes[bi] = _replace(black, duration=lead)
                return notes, ("offset black: sharp releases for the white "
                               "note, both attacks kept")
            notes[bi] = _replace(black, start=white.end + _GAP)
            return notes, "offset black: white plays first, then the whole black note"
        notes[bi] = _replace(black, start=black_start, duration=inner_len)
        if white.end > inner_end + _EPS:
            notes[wi] = _replace(white, start=inner_end + _GAP,
                                 duration=white.end - inner_end - _GAP)
        return notes, "offset black: black plays first, then the white key in full"

    if strategy == "revoice_black":
        target = black.pitch - 12 if black.pitch - 12 >= keymap.MIN_PITCH else black.pitch + 12
        notes[bi] = _replace(black, pitch=target)
        return notes, ("re-voiced black " + keymap.midi_note_name(black.pitch)
                       + " -> " + keymap.midi_note_name(target))

    if strategy == "revoice_white":
        target = white.pitch + 12 if white.pitch + 12 <= keymap.MAX_PITCH else white.pitch - 12
        notes[wi] = _replace(white, pitch=target)
        return notes, ("re-voiced white " + keymap.midi_note_name(white.pitch)
                       + " -> " + keymap.midi_note_name(target))

    return notes, "manual (unchanged)"
