import pytest

from pianoforge.core import choreography, macro
from pianoforge.core.models import Note, Score


def _valid_score() -> Score:
    return Score(
        title="Test Song",
        tempo_map=[(0.0, 120.0)],
        notes=[
            Note(pitch=60, start=0.0, duration=0.5),   # C4
            Note(pitch=61, start=0.5, duration=0.5),   # C#4
            Note(pitch=64, start=1.0, duration=0.5),   # E4
        ],
    )


def test_write_exports_creates_bundle(tmp_path):
    score = _valid_score()
    events = choreography.build_events(score)
    written = macro.write_exports(score, events, tmp_path, name="Test Song",
                                  write_json=True, write_events_txt=True)
    names = {p.name for p in written}
    assert names == {
        "Test_Song.py", "Test_Song.sh", "Test_Song_CHEATSHEET.txt",
        "Test_Song.json", "Test_Song_events.txt",
    }
    for path in written:
        assert path.is_file()


def test_generated_python_is_syntactically_valid(tmp_path):
    score = _valid_score()
    events = choreography.build_events(score)
    written = macro.write_exports(score, events, tmp_path, name="song")
    py = next(p for p in written if p.suffix == ".py")
    source = py.read_text(encoding="utf-8")
    compile(source, str(py), "exec")  # raises SyntaxError if invalid
    assert "SPANS" in source and "EVENTS" in source
    assert "'shift_down'" in source  # black key -> shift handling present


def test_cheatsheet_contains_note_names(tmp_path):
    score = _valid_score()
    events = choreography.build_events(score)
    text = macro.render_cheatsheet(score, events)
    assert "C4" in text and "C#4" in text and "E4" in text
    assert "Test Song" in text


def test_export_refused_when_invalid(tmp_path):
    bad = Score(title="Bad", notes=[
        Note(pitch=72, start=0.0, duration=1.0),  # C5
        Note(pitch=73, start=0.0, duration=1.0),  # C#5 -> same physical key
    ])
    events = choreography.build_events(bad)
    with pytest.raises(ValueError):
        macro.write_exports(bad, events, tmp_path, name="bad")
    # force=True bypasses the validator.
    written = macro.write_exports(bad, events, tmp_path, name="bad", force=True)
    assert any(p.suffix == ".py" for p in written)


def test_export_from_score_range_fits(tmp_path):
    # A score entirely below the keyboard still exports (folded up first).
    score = Score(title="Low", notes=[Note(pitch=24, start=0.0, duration=0.5)])
    written = macro.export_from_score(score, tmp_path, name="low")
    assert any(p.suffix == ".py" for p in written)
