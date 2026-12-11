from pianoforge.core import range_fit
from pianoforge.core.models import Note, Score


def test_fold_with_octave_twin_is_lossless():
    score = Score(notes=[
        Note(pitch=30, start=0.0, duration=1.0),  # below C2
        Note(pitch=42, start=0.0, duration=1.0),  # its octave twin
    ])
    result = range_fit.fit_to_profile(score)
    folds = [a for a in result.actions if a.kind == "fold"]
    assert len(folds) == 1
    assert folds[0].flagged is False  # twin -> lossless
    assert all(36 <= n.pitch <= 96 for n in result.score.notes)


def test_solo_fold_is_flagged():
    score = Score(notes=[Note(pitch=24, start=0.0, duration=1.0)])
    result = range_fit.fit_to_profile(score)
    assert result.score.notes[0].pitch == 36  # C1 -> C2
    assert result.flagged and result.flagged[0].kind == "fold"


def test_octave_transpose_down_when_too_high():
    score = Score(notes=[Note(pitch=100, start=0.0, duration=1.0)])
    result = range_fit.fit_to_profile(score)
    assert result.score.notes[0].pitch == 88
    assert result.transposition == -12
    assert any(a.kind == "octave_down" for a in result.actions)


def test_stray_high_note_does_not_transpose_whole_score():
    # One runaway high note among many in-range notes is re-voiced on its own,
    # leaving the rest of the piece in its original register.
    notes = [Note(pitch=60 + i, start=i * 0.1, duration=0.1) for i in range(20)]
    notes.append(Note(pitch=108, start=5.0, duration=0.5))  # C8 stray
    result = range_fit.fit_to_profile(Score(notes=notes))
    assert result.transposition == 0
    assert all(36 <= n.pitch <= 96 for n in result.score.notes)
    assert result.score.notes[0].pitch == 60  # in-range notes untouched


def test_stray_high_note_revoices_to_the_local_register():
    # The stray C8 follows a C5-B5 line, so it should land on C6 next to the
    # melody - not snap to C7 just because C7 is the ceiling.
    notes = [Note(pitch=p, start=i * 0.1, duration=0.1)
             for i, p in enumerate(range(72, 80))]
    notes.append(Note(pitch=108, start=2.0, duration=0.5))
    result = range_fit.fit_to_profile(Score(notes=notes))
    assert result.score.notes[-1].pitch == 84  # C6


def test_low_note_never_leaps_more_than_an_octave_above_the_floor():
    # A bass note below C2 folds near C2/C3 even when the next note is high;
    # chasing the melody would put a deep bass note in the middle of the tune.
    score = Score(notes=[
        Note(pitch=24, start=0.0, duration=1.0),  # C1
        Note(pitch=72, start=0.5, duration=0.5),  # C5
    ])
    result = range_fit.fit_to_profile(score, enable_revoice=False)
    assert result.score.notes[0].pitch == 48  # C3, one octave above the floor
    assert result.score.notes[1].pitch == 72


def test_revoice_when_fold_disabled():
    score = Score(notes=[Note(pitch=30, start=0.0, duration=1.0)])
    result = range_fit.fit_to_profile(score, enable_fold=False)
    revoiced = [a for a in result.actions if a.kind == "revoice"]
    assert len(revoiced) == 1 and revoiced[0].flagged is True
    assert result.score.notes[0].pitch == 42


def test_transpose_option_applies_global_shift():
    score = Score(notes=[Note(pitch=60, start=0.0, duration=1.0)])
    result = range_fit.fit_to_profile(score, enable_transpose=True, transpose=-2)
    assert result.score.notes[0].pitch == 58
    assert result.transposition == -2


def test_fit_is_non_destructive():
    original = Score(notes=[Note(pitch=30, start=0.0, duration=1.0)])
    range_fit.fit_to_profile(original)
    assert original.notes[0].pitch == 30  # untouched


def test_white_key_transpose_option_recentres_black_score():
    # Every note is C# (a black key); the option should shift the whole score
    # onto white keys and record the change.
    notes = [Note(pitch=61 + 12 * i, start=i * 0.1, duration=0.1) for i in range(3)]
    result = range_fit.fit_to_profile(Score(notes=notes), enable_white_key_transpose=True)
    assert any(a.kind == "white_key" for a in result.actions)
    assert all(n.pitch % 12 not in (1, 3, 6, 8, 10) for n in result.score.notes)


def test_white_key_transpose_off_by_default():
    # Without the option the score's key is left exactly as it was.
    notes = [Note(pitch=61 + 12 * i, start=i * 0.1, duration=0.1) for i in range(3)]
    result = range_fit.fit_to_profile(Score(notes=notes))
    assert not any(a.kind == "white_key" for a in result.actions)
    assert [n.pitch for n in result.score.notes] == [61, 73, 85]
