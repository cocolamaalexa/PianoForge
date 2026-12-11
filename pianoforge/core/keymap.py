"""JJS Advanced piano key map: pitch <-> on-screen char / physical key.

The Advanced layout spans ``C2 -> C7`` (MIDI 36..96): 36 white keys typed
directly, 25 black keys typed as ``Shift`` + the physical key of the white
note immediately to their left.
"""

from __future__ import annotations

from dataclasses import dataclass

_PITCH_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
_WHITE_PCS = {0, 2, 4, 5, 7, 9, 11}
_BLACK_PCS = {1, 3, 6, 8, 10}

# Range of the Advanced profile.
MIN_PITCH = 36  # C2
MAX_PITCH = 96  # C7

# 36 white keys in ascending pitch order.
WHITE_KEY_CHARS = "1234567890qwertyuiopasdfghjklzxcvbnm"

# 25 black keys -> the character produced by Shift + the base physical key.
BLACK_KEY_DISPLAY: dict[int, str] = {
    37: "!", 39: "@", 42: "$", 44: "%", 46: "^",
    49: "*", 51: "(",
    54: "Q", 56: "W", 58: "E",
    61: "T", 63: "Y",
    66: "I", 68: "O", 70: "P",
    73: "S", 75: "D",
    78: "G", 80: "H", 82: "J",
    85: "L", 87: "Z",
    90: "C", 92: "V", 94: "B",
}

#: US ANSI virtual key codes (macOS ``kVK_ANSI_*``) for every character the
#: Advanced layout can type. macOS derives a character from a bare virtual key
#: code *without* consulting Carbon, so these can be posted directly through
#: Quartz. Looking them up through Carbon's ``TISCopyCurrentKeyboardInputSource``
#: instead is what makes ``pynput`` crash the process: that call trips a Carbon
#: assertion (``EXC_BREAKPOINT`` in ``islGetInputSourceListWithAdditions``)
#: whenever the current input source cannot be validated, and a SIGTRAP cannot
#: be caught from Python. The values below were read back from macOS itself
#: rather than transcribed by hand.
CHAR_TO_VKCODE: dict[str, int] = {
    "1": 18, "2": 19, "3": 20, "4": 21, "5": 23, "6": 22,
    "7": 26, "8": 28, "9": 25, "0": 29,
    "q": 12, "w": 13, "e": 14, "r": 15, "t": 17, "y": 16, "u": 32,
    "i": 34, "o": 31, "p": 35,
    "a": 0, "s": 1, "d": 2, "f": 3, "g": 5, "h": 4, "j": 38, "k": 40, "l": 37,
    "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "n": 45, "m": 46,
}

#: Virtual key code of the left shift key.
SHIFT_VKCODE = 56


def vkcode_for_char(char: str) -> int | None:
    """US ANSI virtual key code for ``char``, or ``None`` if it has none."""
    return CHAR_TO_VKCODE.get(char)


@dataclass(frozen=True)
class PitchKey:
    """Everything needed to turn a MIDI pitch into keyboard input."""

    pitch: int
    name: str  # e.g. "C#5"
    black: bool  # True for sharps
    display_char: str  # what the on-screen key shows, e.g. "S" for C#5
    physical_key: str  # base key without shift, e.g. "s"
    shift: bool  # Shift must be held for this key

    @property
    def key_char(self) -> str:
        """Convenience alias used by exports/tests."""
        return self.display_char


def midi_note_name(pitch: int) -> str:
    """``61 -> 'C#4'`` using scientific pitch notation (middle C = C4 = 60)."""
    return f"{_PITCH_NAMES[pitch % 12]}{pitch // 12 - 1}"


def _white_pitches() -> list[int]:
    return [p for p in range(MIN_PITCH, MAX_PITCH + 1) if p % 12 in _WHITE_PCS]


def _build_tables() -> tuple[dict[int, PitchKey], dict[str, list[int]]]:
    white_pitches = _white_pitches()
    if len(white_pitches) != len(WHITE_KEY_CHARS):
        raise RuntimeError(
            f"keymap mismatch: {len(white_pitches)} white pitches vs "
            f"{len(WHITE_KEY_CHARS)} chars"
        )
    white_char_of = dict(zip(white_pitches, WHITE_KEY_CHARS))

    entries: dict[int, PitchKey] = {}
    physical_index: dict[str, list[int]] = {}

    for pitch in white_pitches:
        char = white_char_of[pitch]
        entries[pitch] = PitchKey(
            pitch=pitch,
            name=midi_note_name(pitch),
            black=False,
            display_char=char,
            physical_key=char,
            shift=False,
        )
        physical_index.setdefault(char, []).append(pitch)

    for pitch, display in BLACK_KEY_DISPLAY.items():
        base = white_char_of[pitch - 1]  # white key immediately to the left
        entries[pitch] = PitchKey(
            pitch=pitch,
            name=midi_note_name(pitch),
            black=True,
            display_char=display,
            physical_key=base,
            shift=True,
        )
        physical_index.setdefault(base, []).append(pitch)

    return entries, physical_index


PITCH_KEYS, PHYSICAL_KEY_INDEX = _build_tables()

# Sorted pitch list of the profile.
ALL_PITCHES: list[int] = sorted(PITCH_KEYS)
WHITE_PITCHES: list[int] = [p for p in ALL_PITCHES if not PITCH_KEYS[p].black]
BLACK_PITCHES: list[int] = [p for p in ALL_PITCHES if PITCH_KEYS[p].black]


def is_playable(pitch: int) -> bool:
    return MIN_PITCH <= pitch <= MAX_PITCH


def pitch_to_key(pitch: int) -> PitchKey | None:
    return PITCH_KEYS.get(pitch)


def key_for_pitch(pitch: int) -> PitchKey | None:
    """Alias kept for readability at call sites."""
    return PITCH_KEYS.get(pitch)


def physical_keys_for(char: str) -> list[PitchKey]:
    """All keys (white + shift variant) that share a physical base key."""
    return [PITCH_KEYS[p] for p in PHYSICAL_KEY_INDEX.get(char, [])]


def display_char_to_pitch(char: str) -> int | None:
    for pitch in ALL_PITCHES:
        if PITCH_KEYS[pitch].display_char == char:
            return pitch
    return None
