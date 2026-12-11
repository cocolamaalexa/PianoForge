"""Target piano profiles. Only the JJS *Advanced* profile (C2->C7) is locked
in, but the object model keeps room for other layouts.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import keymap


@dataclass(frozen=True)
class PianoProfile:
    name: str
    min_pitch: int
    max_pitch: int

    def contains(self, pitch: int) -> bool:
        return self.min_pitch <= pitch <= self.max_pitch

    # ``is_playable`` is the name used by the rest of the app.
    is_playable = contains

    @property
    def white_keys(self) -> list[int]:
        return [p for p in range(self.min_pitch, self.max_pitch + 1)
                if p % 12 not in (1, 3, 6, 8, 10)]

    @property
    def black_keys(self) -> list[int]:
        return [p for p in range(self.min_pitch, self.max_pitch + 1)
                if p % 12 in (1, 3, 6, 8, 10)]

    @property
    def white_count(self) -> int:
        return len(self.white_keys)

    @property
    def black_count(self) -> int:
        return len(self.black_keys)

    def keys(self) -> list[keymap.PitchKey]:
        return [keymap.PITCH_KEYS[p] for p in range(self.min_pitch, self.max_pitch + 1)
                if p in keymap.PITCH_KEYS]

    def describe(self) -> str:
        return (
            f"{self.name}: {keymap.midi_note_name(self.min_pitch)} -> "
            f"{keymap.midi_note_name(self.max_pitch)} "
            f"({self.white_count} white + {self.black_count} black)"
        )


#: Locked target profile from the spec.
ADVANCED = PianoProfile("JJS Advanced", keymap.MIN_PITCH, keymap.MAX_PITCH)
DEFAULT_PROFILE = ADVANCED
