"""PianoForge pure-Python core.

Nothing in this package may import a GUI toolkit, macOS APIs, or open a
window: the whole package must be importable and unit-testable headless.
"""

from . import (
    analysis,
    audio_io,
    choreography,
    conflicts,
    engine,
    keymap,
    library,
    macro,
    midi_io,
    models,
    musescore,
    piano_map,
    range_fit,
    schedule,
)

__all__ = [
    "models",
    "keymap",
    "piano_map",
    "analysis",
    "midi_io",
    "musescore",
    "audio_io",
    "range_fit",
    "conflicts",
    "choreography",
    "schedule",
    "macro",
    "engine",
    "library",
]
