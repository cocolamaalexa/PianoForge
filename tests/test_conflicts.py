from pianoforge.core import conflicts
from pianoforge.core.models import Note, Score


def _white_black_collision() -> Score:
    # C5 ('s') and C#5 (Shift+'s') overlap -> physical-key collision.
    return Score(notes=[
        Note(pitch=72, start=0.0, duration=1.0),  # C5, white
        Note(pitch=73, start=0.5, duration=1.0),  # C#5, black
    ])


def test_detect_shift_conflict():
    found = conflicts.detect_conflicts(_white_black_collision())
    assert len(found) == 1
    conflict = found[0]
    assert conflict.kind == "shift"
    assert conflict.physical_key == "s"
    assert conflict.overlap_end == 1.0
    assert conflict.overlap == 0.5


def test_no_conflict_when_sequential():
    score = Score(notes=[
        Note(pitch=72, start=0.0, duration=0.5),  # C5 ends at 0.5
        Note(pitch=73, start=0.5, duration=0.5),  # C#5 starts at 0.5
    ])
    assert conflicts.detect_conflicts(score) == []


def test_split_white_resolves():
    score = _white_black_collision()
    conflict = conflicts.detect_conflicts(score)[0]
    fixed, desc = conflicts.apply_fix(score, conflict, "split_white")
    assert "split" in desc
    assert conflicts.detect_conflicts(fixed) == []
    # The white note now ends where the black note begins.
    whites = [n for n in fixed.notes if n.pitch == 72]
    assert max(n.end for n in whites) <= 0.5 + 1e-9


def test_offset_black_resolves():
    score = _white_black_collision()
    conflict = conflicts.detect_conflicts(score)[0]
    fixed, _ = conflicts.apply_fix(score, conflict, "offset_black")
    assert conflicts.detect_conflicts(fixed) == []
    black = [n for n in fixed.notes if n.pitch == 73][0]
    assert black.start >= 1.0


def test_merge_drops_one():
    score = _white_black_collision()
    conflict = conflicts.detect_conflicts(score)[0]
    fixed, _ = conflicts.apply_fix(score, conflict, "merge")
    assert len(fixed.notes) == 1


def test_duplicate_detection():
    score = Score(notes=[
        Note(pitch=72, start=0.0, duration=1.0),
        Note(pitch=72, start=0.2, duration=1.0),
    ])
    found = conflicts.detect_conflicts(score)
    assert len(found) == 1 and found[0].kind == "duplicate"


def test_auto_resolve_clears_all():
    score = _white_black_collision()
    fixed, log = conflicts.auto_resolve(score)
    assert conflicts.detect_conflicts(fixed) == []
    assert log


def test_restruck_note_keeps_both_attacks():
    # A held C4 re-struck while still sounding must not lose the second attack.
    score = Score(notes=[
        Note(pitch=60, start=0.0, duration=1.0),
        Note(pitch=60, start=0.5, duration=0.5),
    ])
    fixed, _ = conflicts.auto_resolve(score)
    assert conflicts.detect_conflicts(fixed) == []
    played = sorted(n.start for n in fixed.notes if n.pitch == 60)
    assert played == [0.0, 0.5]


def test_white_fully_under_its_sharp_keeps_both_notes():
    # C5 (white) sits entirely inside its own sharp C#5; neither may be dropped.
    score = Score(notes=[
        Note(pitch=72, start=0.0, duration=0.5),  # C5 white, key 's'
        Note(pitch=73, start=0.0, duration=0.5),  # C#5 black, Shift+'s'
    ])
    fixed, _ = conflicts.auto_resolve(score)
    assert conflicts.detect_conflicts(fixed) == []
    pitches = sorted(n.pitch for n in fixed.notes)
    assert pitches == [72, 73]
    # The white note keeps its exact timing; the black is moved just after it.
    white = [n for n in fixed.notes if n.pitch == 72][0]
    black = [n for n in fixed.notes if n.pitch == 73][0]
    assert white.start == 0.0 and white.duration == 0.5
    assert black.start >= white.end
