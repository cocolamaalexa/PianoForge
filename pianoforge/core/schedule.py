"""Time/tempo utilities: tick <-> second, a tempo map, grid quantisation,
humanisation and bar/beat lookup used by the cheat-sheet export.
"""

from __future__ import annotations

import random

from .models import Note, Score


def ticks_to_seconds(ticks: float, bpm: float, ticks_per_beat: int) -> float:
    return ticks / ticks_per_beat * (60.0 / bpm)


def seconds_to_ticks(seconds: float, bpm: float, ticks_per_beat: int) -> int:
    return int(round(seconds / (60.0 / bpm) * ticks_per_beat))


class TempoMap:
    """Piecewise-constant tempo map: ``[(time_seconds, bpm), ...]``."""

    def __init__(self, entries):
        cleaned = sorted((float(t), float(b)) for t, b in entries if b > 0)
        if not cleaned:
            cleaned = [(0.0, 120.0)]
        if cleaned[0][0] > 0:
            cleaned.insert(0, (0.0, cleaned[0][1]))
        deduped: list[tuple[float, float]] = []
        for t, bpm in cleaned:
            if deduped and abs(deduped[-1][0] - t) < 1e-9:
                deduped[-1] = (t, bpm)
            else:
                deduped.append((t, bpm))
        self._entries = deduped

    @property
    def entries(self) -> list[tuple[float, float]]:
        return list(self._entries)

    def bpm_at(self, t: float) -> float:
        bpm = self._entries[0][1]
        for tt, bb in self._entries:
            if t >= tt:
                bpm = bb
            else:
                break
        return bpm

    def seconds_to_beats(self, t: float) -> float:
        if t <= 0:
            return 0.0
        beats = 0.0
        for i, (tt, bpm) in enumerate(self._entries):
            t_next = self._entries[i + 1][0] if i + 1 < len(self._entries) else None
            if tt >= t:
                break
            seg_end = t if t_next is None else min(t, t_next)
            beats += (seg_end - tt) * bpm / 60.0
            if t_next is None or t <= t_next:
                break
        return beats

    def beats_to_seconds(self, beats: float) -> float:
        if beats <= 0:
            return 0.0
        acc = 0.0
        last_tt, last_bpm = self._entries[0]
        for i, (tt, bpm) in enumerate(self._entries):
            t_next = self._entries[i + 1][0] if i + 1 < len(self._entries) else None
            spb = 60.0 / bpm
            if t_next is None:
                return tt + (beats - acc) * spb
            seg_beats = (t_next - tt) / spb
            if acc + seg_beats >= beats:
                return tt + (beats - acc) * spb
            acc += seg_beats
            last_tt, last_bpm = t_next, bpm
        return last_tt + (beats - acc) * (60.0 / last_bpm)


def _snap(t: float, grid: float, strength: float) -> float:
    target = round(t / grid) * grid
    return t + (target - t) * strength


def quantize_notes(notes: list[Note], grid: float, strength: float = 1.0) -> list[Note]:
    """Snap note starts/ends to a time grid. ``strength`` in 0..1."""
    if grid <= 0:
        return list(notes)
    out: list[Note] = []
    for n in notes:
        start = _snap(n.start, grid, strength)
        end = _snap(n.end, grid, strength)
        if end <= start:
            end = start + min(grid, n.duration or grid)
        out.append(Note(pitch=n.pitch, start=max(start, 0.0), duration=end - start,
                        velocity=n.velocity, confidence=n.confidence,
                        hand=n.hand, source=n.source))
    return out


def humanize_notes(notes: list[Note], *, timing: float = 0.012, velocity: int = 6,
                   seed: int | None = None, chord_window: float = 0.035) -> list[Note]:
    """Add small timing/velocity jitter for a less mechanical feel.

    Notes that start together (a chord) share one timing offset, so the whole
    chord is nudged as a unit instead of each voice drifting apart - smearing
    the intonation of a chord is the single most "robotic" artefact there is.
    Velocity is still jittered per note. ``chord_window`` is how close two
    onsets must be to count as the same chord.
    """
    rng = random.Random(seed)
    notes = list(notes)

    # Assign a shared timing offset to each chord cluster.
    offsets = [0.0] * len(notes)
    prev_start: float | None = None
    current = 0.0
    for i in sorted(range(len(notes)), key=lambda k: notes[k].start):
        start = notes[i].start
        if prev_start is None or (start - prev_start) > chord_window:
            current = rng.uniform(-timing, timing)
        offsets[i] = current
        prev_start = start

    out: list[Note] = []
    for i, n in enumerate(notes):
        vel = max(1, min(127, n.velocity + rng.randint(-velocity, velocity)))
        out.append(Note(pitch=n.pitch, start=max(n.start + offsets[i], 0.0),
                        duration=n.duration, velocity=vel,
                        confidence=n.confidence, hand=n.hand, source=n.source))
    return out


def bar_beat(score: Score, t: float) -> tuple[int, float]:
    """Return ``(bar, beat)`` (both 1-based) for a timestamp."""
    tm = TempoMap(score.tempo_map)
    beats = tm.seconds_to_beats(t)
    numerator, denominator = score.time_signature
    beats_per_bar = numerator * (4.0 / denominator) if denominator else 4.0
    bar = int(beats // beats_per_bar) + 1
    beat = beats - (bar - 1) * beats_per_bar
    return bar, beat + 1.0
