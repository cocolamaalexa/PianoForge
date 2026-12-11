"""Hotkey validation: modifier-free function/Esc/navigation keys, and blanks."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence

from pianoforge.platform.hotkeys import binding_from_sequence

#: (Qt key, macOS virtual key code)
_MODIFIER_FREE = [
    (Qt.Key_F1, 122),
    (Qt.Key_F12, 111),
    (Qt.Key_F13, 105),
    (Qt.Key_F19, 80),
    (Qt.Key_F20, 90),
    (Qt.Key_Escape, 53),
    (Qt.Key_Delete, 117),
    (Qt.Key_Home, 115),
    (Qt.Key_End, 119),
    (Qt.Key_PageUp, 116),
    (Qt.Key_PageDown, 121),
]


def _portable(key) -> str:
    return QKeySequence(key).toString(QKeySequence.PortableText)


@pytest.mark.parametrize("key,keycode", _MODIFIER_FREE)
def test_function_escape_and_navigation_keys_need_no_modifier(key, keycode):
    binding = binding_from_sequence("toggle", _portable(key))

    assert binding is not None
    assert binding.keycode == keycode
    assert binding.flags == 0


@pytest.mark.parametrize(
    "text",
    ["F1", "F13", "F19", "F20", "Esc", "Del", "Home", "End", "PgUp", "PgDown"],
)
def test_portable_text_for_allowed_single_keys(text):
    # The same strings round-trip through the settings file.
    assert binding_from_sequence("x", text) is not None


def test_blank_hotkey_is_disabled_without_an_error():
    assert binding_from_sequence("play", "") is None


@pytest.mark.parametrize("text", ["P", "Shift+P", "A", "1", "Semicolon"])
def test_plain_letter_number_and_punctuation_still_need_a_modifier(text):
    with pytest.raises(ValueError):
        binding_from_sequence("play", text)


@pytest.mark.parametrize("text", ["Ctrl+P", "Ctrl+Shift+P", "Alt+F1", "Ctrl+Escape"])
def test_modified_shortcuts_are_accepted(text):
    binding = binding_from_sequence("play", text)
    assert binding is not None
    assert binding.flags != 0
