"""Immutable note / score data model shared by every input pipeline.

A :class:`Score` is the single unified representation that both the exact
(MIDI) and approximate (audio) pipelines produce.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

# Hand hints attached to notes.
HAND_LEFT = 0
HAND_RIGHT = 1
HAND_UNKNOWN = 2


@dataclass(frozen=True, slots=True)
class Note:
    """A single sounding note. Times are seconds from ``t=0``.

    ``slots=True`` matters here: a dense score holds tens of thousands of
    ``Note`` instances, and the per-instance ``__dict__`` costs far more than
    the seven fields do (roughly 3x the object size on CPython 3.10).
    """

    pitch: int  # MIDI sounding pitch
    start: float  # seconds from t=0
    duration: float
    velocity: int = 100  # 1..127
    confidence: float = 1.0  # 1.0 for MIDI, <1.0 for audio transcription
    hand: int = HAND_UNKNOWN  # 0=left, 1=right, 2=unknown
    source: str = "midi"  # 'midi' | 'audio'

    @property
    def end(self) -> float:
        return self.start + self.duration

    def overlaps(self, other: "Note") -> bool:
        """True when the two notes share any time span (>0 length)."""
        return self.start < other.end and other.start < self.end

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Note":
        return cls(
            pitch=int(d["pitch"]),
            start=float(d["start"]),
            duration=float(d["duration"]),
            velocity=int(d.get("velocity", 100)),
            confidence=float(d.get("confidence", 1.0)),
            hand=int(d.get("hand", HAND_UNKNOWN)),
            source=str(d.get("source", "midi")),
        )


@dataclass(slots=True)
class Score:
    """A whole piece: notes plus enough metadata to rebuild the timeline."""

    title: str = "Untitled"
    composer: str = ""
    notes: list[Note] = field(default_factory=list)
    tempo_map: list[tuple[float, float]] = field(default_factory=lambda: [(0.0, 120.0)])
    time_signature: tuple[int, int] = (4, 4)
    key_signature: tuple[int, int] = (0, 0)  # (sharps, flats)
    source_kind: str = "midi"  # 'midi' | 'audio'
    source_ref: str = ""
    bars: int = 0

    # ---- derived helpers -------------------------------------------------
    @property
    def duration(self) -> float:
        return max((n.end for n in self.notes), default=0.0)

    @property
    def pitch_range(self) -> tuple[int, int] | None:
        if not self.notes:
            return None
        pitches = [n.pitch for n in self.notes]
        return (min(pitches), max(pitches))

    @property
    def bpm(self) -> float:
        return self.tempo_map[0][1] if self.tempo_map else 120.0

    def copy(self, *, notes: Iterable[Note] | None = None) -> "Score":
        return Score(
            title=self.title,
            composer=self.composer,
            notes=list(self.notes if notes is None else notes),
            tempo_map=list(self.tempo_map),
            time_signature=tuple(self.time_signature),
            key_signature=tuple(self.key_signature),
            source_kind=self.source_kind,
            source_ref=self.source_ref,
            bars=self.bars,
        )

    @property
    def is_transcribed(self) -> bool:
        return self.source_kind == "audio"

    def display_kind(self) -> str:
        return "transcribed (approximate)" if self.is_transcribed else "score (exact)"

    # ---- serialisation ---------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "composer": self.composer,
            "notes": [n.to_dict() for n in self.notes],
            "tempo_map": [list(t) for t in self.tempo_map],
            "time_signature": list(self.time_signature),
            "key_signature": list(self.key_signature),
            "source_kind": self.source_kind,
            "source_ref": self.source_ref,
            "bars": self.bars,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Score":
        sig = d.get("time_signature", (4, 4))
        key = d.get("key_signature", (0, 0))
        tempo = [tuple(t) for t in d.get("tempo_map", [(0.0, 120.0)])]
        return cls(
            title=str(d.get("title", "Untitled")),
            composer=str(d.get("composer", "")),
            notes=[Note.from_dict(n) for n in d.get("notes", [])],
            tempo_map=tempo or [(0.0, 120.0)],
            time_signature=(int(sig[0]), int(sig[1])),
            key_signature=(int(key[0]), int(key[1])),
            source_kind=str(d.get("source_kind", "midi")),
            source_ref=str(d.get("source_ref", "")),
            bars=int(d.get("bars", 0)),
        )
