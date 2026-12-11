from pianoforge.core import choreography, conflicts
from pianoforge.core.choreography import KeyEvent
from pianoforge.core.models import Note, Score


def _actions(events):
    return [(round(e.time, 4), e.action, e.physical_key) for e in events]


def test_white_note_has_no_shift():
    score = Score(notes=[Note(pitch=60, start=0.0, duration=0.5)])
    events = choreography.build_events(score)
    assert [e.action for e in events] == ["down", "up"]
    assert all(e.physical_key == "t" for e in events)
    assert choreography.validate_macro(events) == []


def test_black_note_wraps_in_shift():
    score = Score(notes=[Note(pitch=61, start=0.0, duration=0.5)])  # C#4
    events = choreography.build_events(score)
    assert [e.action for e in events] == ["shift_down", "down", "up", "shift_up"]
    assert choreography.validate_macro(events) == []
    # Shift is pressed before the black key and released after.
    assert events[0].action == "shift_down"
    assert events[-1].action == "shift_up"


def test_chord_window_ordering():
    # A black key and a white key in the SAME window must be ordered
    # black-press before white-press, white-release before black-release.
    events = [
        KeyEvent(1.0, "up", "t", "t", 60, False),
        KeyEvent(1.0, "up", "s", "S", 73, True),
        KeyEvent(1.0, "down", "s", "S", 73, True),
        KeyEvent(1.0, "down", "t", "t", 60, False),
    ]
    ordered = choreography.sort_events(events)
    assert [e.action for e in ordered] == ["up", "up", "down", "down"]
    assert ordered[0].shift is False   # white release first
    assert ordered[1].shift is True    # black release second
    assert ordered[2].shift is True    # black press third
    assert ordered[3].shift is False   # white press last


def test_validator_catches_white_while_shift_down():
    events = [
        KeyEvent(0.0, "shift_down", "shift", "", -1, True),
        KeyEvent(0.0, "down", "t", "t", 60, False),  # white press with shift held
    ]
    violations = choreography.validate_macro(events)
    assert any("Shift is down" in v for v in violations)


def test_validator_catches_black_while_shift_up():
    events = [KeyEvent(0.0, "down", "s", "S", 73, True)]
    violations = choreography.validate_macro(events)
    assert any("Shift is up" in v for v in violations)


def test_overlapping_white_and_its_sharp_is_invalid():
    score = Score(notes=[
        Note(pitch=72, start=0.0, duration=1.0),  # C5
        Note(pitch=73, start=0.0, duration=1.0),  # C#5 shares physical key 's'
    ])
    events = choreography.build_events(score)
    assert choreography.validate_macro(events) != []


def test_span_map_groups_holds():
    score = Score(notes=[
        Note(pitch=60, start=0.0, duration=0.5),
        Note(pitch=60, start=1.0, duration=0.5),
        Note(pitch=61, start=2.0, duration=0.25),
    ])
    spans = choreography.span_map(choreography.build_events(score))
    assert spans["t"] == [[0.0, 0.5], [1.0, 1.5]]
    assert spans["T"] == [[2.0, 2.25]]


def test_legato_repeat_gets_a_release_gap():
    # A legato repeat (release and re-press at the same instant) would collapse
    # into one held note, so the earlier note must be released a touch sooner.
    score = Score(notes=[
        Note(pitch=60, start=0.0, duration=0.10),
        Note(pitch=60, start=0.10, duration=0.10),
    ])
    events = choreography.build_events(score)
    (_, a1), (b0, _) = choreography.span_map(events)["t"]
    assert b0 - a1 >= choreography._RETRIGGER - 1e-6
    assert choreography.validate_macro(events) == []


def test_repeat_with_room_keeps_original_timing():
    score = Score(notes=[
        Note(pitch=60, start=0.0, duration=0.10),
        Note(pitch=60, start=0.50, duration=0.10),
    ])
    spans = choreography.span_map(choreography.build_events(score))
    assert spans["t"] == [[0.0, 0.10], [0.50, 0.60]]


def test_every_note_becomes_one_key_press():
    # Note-for-note fidelity: after collisions are resolved, the choreography
    # must play every remaining note - exactly one key-press per note, no drops,
    # even for a dense, black-heavy arrangement.
    notes = []
    t = 0.0
    for i in range(40):
        notes.append(Note(pitch=60 + (i % 13), start=t, duration=0.22))     # melody
        notes.append(Note(pitch=36 + (i % 7), start=t, duration=0.40))      # bass
        if i % 2 == 0:
            notes.append(Note(pitch=61 + (i % 5), start=t, duration=0.20))  # black
        t += 0.25
    playable, _ = conflicts.auto_resolve(Score(notes=notes))
    events = choreography.build_events(playable)
    downs = [e for e in events if e.action == "down"]
    assert len(downs) == len(playable.notes)
    assert choreography.validate_macro(events) == []
