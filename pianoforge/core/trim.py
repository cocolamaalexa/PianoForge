"""Trim / crop a song's silent intro and outro.

A transcription often starts a few seconds before the music (room noise,
count-in) and can trail off with quiet detector blips. Trimming removes the
empty head and tail, clips notes that straddle a boundary, and shifts the
remaining notes so the new start is ``t = 0``. The operations are pure: the
input list is never mutated and a fresh list is returned.
"""

from __future__ import annotations

from dataclasses import replace

from .models import Note, Score

#: Notes clipped to less than this are inaudible artefacts; drop them.
MIN_CLIPPED_DURATION = 0.001


def normalise_bounds(
    start: float, end: float, duration: float
) -> tuple[float, float]:
    """Clamp a ``[start, end]`` pair to ``[0, duration]``.

    An ``end`` of ``0`` (or one at/before ``start``) means "through the end of
    the song", which keeps the trivial case of an empty outro working.
    """
    duration = max(0.0, float(duration))
    start = min(max(0.0, float(start)), duration)
    end = float(end)
    if end <= 0 or end <= start:
        end = duration
    else:
        end = min(max(start, end), duration)
    return start, end


def trim_notes(
    notes: list[Note],
    start: float,
    end: float,
    *,
    min_duration: float = MIN_CLIPPED_DURATION,
) -> list[Note]:
    """Keep the part of ``notes`` inside ``[start, end]`` and shift it to 0.

    Notes wholly outside the window are removed; a note that straddles a
    boundary keeps only the overlapping part. Pitch, velocity, confidence,
    hand and source are preserved so the trimmed score is still the same
    performance.
    """
    start = max(0.0, float(start))
    end = max(start, float(end))
    out: list[Note] = []
    for note in notes:
        if note.end <= start or note.start >= end:
            continue
        clipped_start = max(note.start, start)
        clipped_end = min(note.end, end)
        duration = clipped_end - clipped_start
        if duration < min_duration:
            continue
        out.append(replace(
            note,
            start=clipped_start - start,
            duration=duration,
        ))
    out.sort(key=lambda n: (n.start, n.pitch))
    return out


def trim_score(score: Score, start: float, end: float) -> Score:
    """Return a copy of ``score`` cropped to ``[start, end]`` (start -> 0)."""
    start, end = normalise_bounds(start, end, score.duration)
    notes = trim_notes(score.notes, start, end)
    return score.copy(notes=notes)


def auto_trim_bounds(
    notes: list[Note],
    *,
    leading_padding: float = 0.0,
    trailing_padding: float = 0.0,
) -> tuple[float, float]:
    """The first and last sounding instants, optionally padded.

    Notes already define where the music is, so the head before the first
    onset and the tail after the last release are the silent sections worth
    removing. Returns ``(0.0, 0.0)`` for an empty score.
    """
    if not notes:
        return 0.0, 0.0
    start = min(n.start for n in notes)
    end = max(n.end for n in notes)
    return max(0.0, start - max(0.0, leading_padding)), end + max(0.0, trailing_padding)
