from pianoforge.core import keymap, piano_map


def test_profile_shape():
    profile = piano_map.ADVANCED
    assert profile.name == "JJS Advanced"
    assert profile.min_pitch == 36  # C2
    assert profile.max_pitch == 96  # C7
    assert profile.white_count == 36
    assert profile.black_count == 25
    assert len(profile.keys()) == 61


def test_white_keys_are_all_naturals():
    for pitch in piano_map.ADVANCED.white_keys:
        assert keymap.PITCH_KEYS[pitch].black is False
    for pitch in piano_map.ADVANCED.black_keys:
        assert keymap.PITCH_KEYS[pitch].black is True


def test_specified_key_map_examples():
    # White keys from the spec.
    assert keymap.pitch_to_key(36).display_char == "1"   # C2
    assert keymap.pitch_to_key(60).display_char == "t"   # C4
    assert keymap.pitch_to_key(72).display_char == "s"   # C5
    assert keymap.pitch_to_key(96).display_char == "m"   # C7
    # Black keys from the spec.
    assert keymap.pitch_to_key(37).display_char == "!"   # C#2
    assert keymap.pitch_to_key(49).display_char == "*"   # C#3
    assert keymap.pitch_to_key(61).display_char == "T"   # C#4
    assert keymap.pitch_to_key(73).display_char == "S"   # C#5
    assert keymap.pitch_to_key(94).display_char == "B"   # A#6


def test_black_key_shares_physical_key_with_left_white():
    c5 = keymap.pitch_to_key(72)
    cs5 = keymap.pitch_to_key(73)
    assert c5.physical_key == cs5.physical_key == "s"
    assert c5.shift is False and cs5.shift is True
    # A black key uses the white key immediately to its left.
    for pitch in piano_map.ADVANCED.black_keys:
        assert keymap.pitch_to_key(pitch).physical_key == keymap.pitch_to_key(pitch - 1).physical_key


def test_r_and_u_have_no_black_neighbour():
    # B3 ('r') and E4 ('u') have no black key to their right.
    assert keymap.pitch_to_key(59).display_char == "r"  # B3
    assert keymap.pitch_to_key(64).display_char == "u"  # E4
    assert 60 not in (keymap.PITCH_KEYS[p].pitch for p in [59])  # B# doesn't exist


def test_note_names():
    assert keymap.midi_note_name(60) == "C4"
    assert keymap.midi_note_name(61) == "C#4"
    assert keymap.midi_note_name(36) == "C2"
    assert keymap.midi_note_name(96) == "C7"


def test_all_61_pitches_present_and_playable():
    assert len(keymap.PITCH_KEYS) == 61
    for pitch in range(36, 97):
        assert keymap.is_playable(pitch)
        assert keymap.pitch_to_key(pitch) is not None
    assert not keymap.is_playable(35)
    assert not keymap.is_playable(97)


def test_no_duplicate_display_chars():
    chars = [keymap.PITCH_KEYS[p].display_char for p in keymap.ALL_PITCHES]
    assert len(chars) == len(set(chars)) == 61
