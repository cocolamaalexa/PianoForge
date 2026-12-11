"""Precision upgrades: HPSS drum removal, chord snapping, sub-bass folding,
strict 4-phase key ordering, and Roblox-safe humanisation defaults."""

from dataclasses import replace

import numpy as np
import pytest

from pianoforge.app.analysis_panel import AnalysisPanel
from pianoforge.app.settings import AppSettings
from pianoforge.app.state import AppState
from pianoforge.core import audio_io, choreography, conflicts, piano_map, range_fit, simplify
from pianoforge.core.choreography import KeyEvent
from pianoforge.core.models import Note, Score


def _note(pitch, start, duration=0.4, velocity=90, confidence=0.9):
    return Note(
        pitch=pitch, start=start, duration=duration,
        velocity=velocity, confidence=confidence, source="audio",
    )


# --------------------------------------------------------------------------
# HPSS percussive pre-filtering
# --------------------------------------------------------------------------
def test_percussive_suppression_is_off_by_default():
    """HPSS strips a piano's hammer attack, so basic-pitch gets the raw audio."""
    settings = audio_io.TranscribeSettings()

    assert settings.suppress_percussion is False
    assert settings.percussive_gain == pytest.approx(0.0)
    assert settings.hpss_margin > 0


def test_default_transcription_feeds_the_full_fidelity_audio(tmp_path):
    # No HPSS intermediary file is produced, so the detector sees the audio as
    # decoded.
    wav = tmp_path / "song.wav"
    wav.write_bytes(b"RIFF")

    assert audio_io._percussive_suppressed_path(wav, audio_io.TranscribeSettings()) is None


def test_hpss_filter_removes_the_percussive_component(monkeypatch):
    sr = 22050
    t = np.arange(sr, dtype=np.float32) / sr
    harmonic = (0.2 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
    percussive = np.zeros_like(harmonic)
    percussive[0] = 0.9  # a single drum transient

    monkeypatch.setattr(
        audio_io, "_hpss_separate",
        lambda y, sr, margin=1.0: (harmonic, percussive),
    )

    settings = audio_io.TranscribeSettings(suppress_percussion=True, percussive_gain=0.0)
    cleaned = audio_io._hpss_filter(harmonic, sr, settings)
    kept = audio_io._hpss_filter(
        harmonic, sr, replace(settings, percussive_gain=1.0)
    )

    # The drum spike is gone, but the harmonic body is still there.
    assert abs(float(cleaned[0])) < 0.05
    assert abs(float(kept[0])) > 0.5
    assert np.max(np.abs(cleaned)) >= 0.15


def test_hpss_filter_is_a_noop_when_disabled():
    y = np.linspace(-0.5, 0.5, 128, dtype=np.float32)
    settings = audio_io.TranscribeSettings(suppress_percussion=False)

    assert np.array_equal(audio_io._hpss_filter(y, 22050, settings), y)


# --------------------------------------------------------------------------
# Chord-onset snapping
# --------------------------------------------------------------------------
def test_near_simultaneous_onsets_snap_to_one_crisp_attack():
    notes = [
        _note(60, 1.000, duration=0.50),
        _note(64, 1.012, duration=0.20),
        _note(67, 1.028, duration=0.10),
    ]

    out = audio_io.snap_chord_onsets(notes, window=0.030)

    assert [n.start for n in out] == pytest.approx([1.000, 1.000, 1.000])
    # Releases are untouched: only the attack is pulled together.
    assert out[1].end == pytest.approx(1.212)
    assert out[2].end == pytest.approx(1.128)


def test_a_fast_run_40ms_apart_is_not_snapped():
    notes = [_note(60, 1.0), _note(62, 1.040)]

    out = audio_io.snap_chord_onsets(notes, window=0.030)

    assert [n.start for n in out] == pytest.approx([1.0, 1.040])


def test_a_same_pitch_repeat_inside_the_window_is_preserved():
    # A 20 ms re-strike is real music (and needs a release gap for Roblox),
    # never detector smear, so it must not be pulled onto the first attack.
    notes = [
        _note(60, 1.000, duration=0.10),
        _note(60, 1.020, duration=0.10),
        _note(64, 1.025, duration=0.10),
    ]

    out = audio_io.snap_chord_onsets(notes, window=0.030)

    pitch_60 = sorted(n.start for n in out if n.pitch == 60)
    assert pitch_60 == pytest.approx([1.000, 1.020])
    assert [n.start for n in out if n.pitch == 64] == pytest.approx([1.000])


def test_chord_snapping_can_be_disabled():
    notes = [_note(60, 1.0), _note(64, 1.010)]

    assert audio_io.snap_chord_onsets(notes, window=0) == notes


def test_chord_snap_default_is_a_25_to_35ms_window():
    settings = audio_io.TranscribeSettings()
    assert 25.0 <= settings.chord_snap_ms <= 35.0


# --------------------------------------------------------------------------
# Ultra-short blips
# --------------------------------------------------------------------------
def test_a_single_frame_blip_is_filtered_out():
    notes = [_note(60, 0.0, duration=0.012), _note(64, 0.20, duration=0.40)]

    out = audio_io._merge_frames(notes, gap=0.06, min_duration=0.04)

    assert [n.pitch for n in out] == [64]


# --------------------------------------------------------------------------
# Sub-bass octave folding (F1..B1 -> +12)
# --------------------------------------------------------------------------
def test_f1_to_b1_folds_exactly_one_octave():
    # A high melody note sits next to the bass; the sub-bass must not chase it
    # into a higher register.
    notes = [
        _note(29, 0.0, duration=1.0),   # F1
        _note(33, 0.0, duration=1.0),   # A1
        _note(35, 0.0, duration=1.0),   # B1
        _note(72, 0.5, duration=0.5),   # C5
    ]

    result = range_fit.fit_to_profile(Score(notes=notes), enable_revoice=False)

    folded = {29: 41, 33: 45, 35: 47}
    by_pitch = {n.pitch for n in result.score.notes}
    assert set(folded.values()) <= by_pitch
    assert all(36 <= p <= 96 for p in by_pitch)
    assert sum(1 for a in result.actions if a.kind == "fold") == 3


def test_a_deeper_bass_note_still_uses_the_neighbour_aware_fold():
    # C1 stays below the F1..B1 special case and keeps the older behaviour.
    score = Score(notes=[
        Note(pitch=24, start=0.0, duration=1.0),
        Note(pitch=72, start=0.5, duration=0.5),
    ])
    result = range_fit.fit_to_profile(score, enable_revoice=False)
    assert result.score.notes[0].pitch == 48


# --------------------------------------------------------------------------
# Strict 4-phase key ordering
# --------------------------------------------------------------------------
def test_close_key_events_are_reordered_into_four_phases():
    events = [
        KeyEvent(1.000, "down", "t", "t", 60, False),   # white press
        KeyEvent(1.001, "down", "s", "S", 73, True),    # black press
        KeyEvent(1.002, "up", "s", "S", 73, True),      # black release
        KeyEvent(1.003, "up", "t", "t", 60, False),     # white release
    ]

    ordered = choreography.order_key_events(events, window=choreography.CHORD_EVENT_WINDOW)

    assert [e.action for e in ordered] == ["up", "up", "down", "down"]
    assert [bool(e.shift) for e in ordered] == [False, True, True, False]
    assert all(e.time == pytest.approx(1.000) for e in ordered)


def test_a_release_precedes_a_re_press_in_the_same_cluster():
    events = [
        KeyEvent(1.002, "down", "t", "t", 60, False),
        KeyEvent(1.000, "up", "t", "t", 60, False),
    ]

    ordered = choreography.order_key_events(events, window=0.004)

    assert [e.action for e in ordered] == ["up", "down"]


def test_chord_event_window_is_2_to_5ms():
    assert 0.002 <= choreography.CHORD_EVENT_WINDOW <= 0.005


def test_build_events_keeps_4_phase_order_and_validates():
    score = Score(notes=[
        Note(pitch=60, start=0.0, duration=0.5),    # white C4 (key 't')
        Note(pitch=63, start=0.002, duration=0.5),  # black D#4 (key 'r')
    ])

    events = choreography.build_events(score)
    key_events = [e for e in events if not e.is_shift]

    assert choreography.validate_macro(events) == []
    # Both chord voices share the earliest attack, black pressed before white.
    downs = [e for e in key_events if e.action == "down"]
    assert {round(e.time, 4) for e in downs} == {0.0}
    assert [bool(e.shift) for e in downs] == [True, False]


# --------------------------------------------------------------------------
# Roblox humanisation
# --------------------------------------------------------------------------
def _base_settings(**changes):
    defaults = dict(
        playback_target="internal",
        humanize=True,
        simplify=False,
        auto_resolve=False,
    )
    defaults.update(changes)
    return AppSettings(**defaults)


def test_roblox_target_skips_timing_humanisation(qapp, monkeypatch):
    calls = []

    def fake_humanise(notes):
        calls.append(True)
        return [replace(n, start=n.start + 0.012) for n in notes]

    monkeypatch.setattr(
        "pianoforge.app.state.schedule.humanize_notes", fake_humanise
    )
    state = AppState(_base_settings(playback_target="roblox"))
    state.load_score(
        Score(notes=[Note(pitch=60, start=1.0, duration=0.5)]), persist=False
    )

    assert calls == []
    assert state.score.notes[0].start == pytest.approx(1.0)


def test_internal_target_can_still_humanise(qapp, monkeypatch):
    calls = []

    def fake_humanise(notes):
        calls.append(True)
        return [replace(n, start=n.start + 0.012) for n in notes]

    monkeypatch.setattr(
        "pianoforge.app.state.schedule.humanize_notes", fake_humanise
    )
    state = AppState(_base_settings(playback_target="internal"))
    state.load_score(
        Score(notes=[Note(pitch=60, start=1.0, duration=0.5)]), persist=False
    )

    assert calls == [True]
    assert state.score.notes[0].start == pytest.approx(1.012)


def test_humanisation_is_off_by_default():
    assert AppSettings().humanize is False


# --------------------------------------------------------------------------
# The drum switch lives in the side panel (chord snap stays a settings field)
# --------------------------------------------------------------------------
def test_finetune_drums_switch_roundtrips_hpss(qapp):
    settings = AppSettings()
    panel = AnalysisPanel(AppState(settings))

    assert panel.drums_check.isChecked() is False
    panel.drums_check.setChecked(True)

    assert settings.transcription.suppress_percussion is True

def test_chord_snap_stays_a_settings_field_without_a_widget():
    settings = AppSettings()
    settings.transcription.chord_snap_ms = 0.0

    assert settings.transcription.chord_snap_ms == pytest.approx(0.0)


# --------------------------------------------------------------------------
# Sustained notes survive the whole pipeline (no 46-50 ms staccato blips)
# --------------------------------------------------------------------------
def _busy_audio_score():
    """A held melody note over a moving left hand, a chord and black keys."""
    notes = [_note(63, 0.0, duration=1.2)]                    # held Eb4 (black)
    for i in range(6):
        t = i * 0.2
        notes.append(_note(48 + (i % 3), t, duration=0.18))   # bass
        notes.append(_note(67, t + 0.01, duration=0.18))      # chord tone
    notes.append(_note(61, 0.5, duration=0.1))                # C#4 (black)
    return Score(notes=notes, source_kind="audio")


def test_build_events_keeps_a_sustained_note_full_length():
    # A 1.2 s hold next to notes that start 40 ms later used to be chopped to
    # 0.05 s by trim_sustains; the key event stream must hold it for 1.2 s.
    thinned = simplify.simplify_notes(
        _busy_audio_score().notes, trim_to_onset=True, restrike_gap=0.03
    )
    playable, _ = conflicts.auto_resolve(Score(notes=thinned))
    events = choreography.build_events(playable)
    holds = [b - a for spans in choreography.span_map(events).values() for a, b in spans]
    assert max(holds) == pytest.approx(1.2, abs=1e-6)


def test_app_state_keeps_sustained_notes_and_original_pitch(qapp):
    state = AppState(AppSettings())
    source = _busy_audio_score()

    state.load_score(source, persist=False)

    played = [n for n in state.score.notes if n.duration > 1.0]
    assert len(played) == 1
    # The held note keeps its full musical length and its true pitch: the note
    # below Bb minor's third (Eb) must not be transposed to E for white keys.
    assert played[0].duration == pytest.approx(1.2, abs=1e-6)
    assert {n.pitch for n in state.score.notes} == {n.pitch for n in source.notes}


def test_a_black_key_does_not_clip_a_held_white_key():
    # F5 (white) is held for a second while its sharp F#5 plays a short
    # staccato in the middle of it - unrelated notes elsewhere on the keyboard
    # must never shorten the sustain.
    score = Score(notes=[
        Note(pitch=77, start=0.0, duration=1.0),   # F5, white, key 'g'
        Note(pitch=78, start=0.40, duration=0.08), # F#5, black, Shift+'g'
    ])

    fixed, _ = conflicts.auto_resolve(score)

    assert conflicts.detect_conflicts(fixed) == []
    assert choreography.validate_macro(choreography.build_events(fixed)) == []
    held = max((n for n in fixed.notes if n.pitch == 77),
               key=lambda n: n.duration)
    assert held.duration >= 0.9


# --------------------------------------------------------------------------
# Songs play in their original key (no forced white-key transposition)
# --------------------------------------------------------------------------
def test_default_transposition_is_zero(qapp):
    settings = AppSettings()

    assert settings.fit_white_keys is False
    assert settings.fit_transpose is False

    state = AppState(settings)
    # Bb minor: every chord tone is a black or flat key, so the white-key
    # re-centre would have moved the whole song (e.g. into C / A minor).
    notes = []
    for i, pcs in enumerate(((58, 61, 65), (58, 63, 65), (56, 60, 63), (56, 58, 62))):
        notes.extend(
            Note(pitch=pc + 12, start=i * 0.5, duration=0.4, velocity=90)
            for pc in pcs
        )
    state.load_score(Score(notes=notes), persist=False)

    assert state.fit_result.transposition == 0
    assert all(a.kind != "white_key" for a in state.fit_result.actions)
    assert [n.pitch for n in state.score.notes] == [n.pitch for n in notes]


def test_white_key_transposition_is_still_available_manually(qapp):
    settings = AppSettings(fit_white_keys=True)
    state = AppState(settings)
    notes = [Note(pitch=61 + 12 * i, start=i * 0.1, duration=0.1) for i in range(3)]

    state.load_score(Score(notes=notes, source_kind="audio"), persist=False)

    assert any(a.kind == "white_key" for a in state.fit_result.actions)


# --------------------------------------------------------------------------
# HPSS is opt-in: a piano's hammer attack is a percussive transient
# --------------------------------------------------------------------------
def test_hpss_is_off_by_default_in_app_settings():
    settings = AppSettings()

    assert settings.transcription.suppress_percussion is False


def test_upgrading_resets_the_old_white_key_and_hpss_defaults_once(tmp_path):
    from pianoforge.app.settings import load_settings

    path = tmp_path / "settings.json"
    # Written by a build that baked the old defaults in.
    path.write_text(
        '{"fit_white_keys": true, "white_strategy": "split_white",'
        ' "transcription": {"suppress_percussion": true},'
        ' "max_polyphony": 12, "humanize": true}',
        encoding="utf-8",
    )

    upgraded = load_settings(path)
    assert upgraded.fit_white_keys is False
    assert upgraded.white_strategy == "offset_black"
    assert upgraded.transcription.suppress_percussion is False
    assert upgraded.humanize is True  # unrelated choices are preserved

    # Once migrated, a later explicit choice sticks.
    upgraded.fit_white_keys = True
    from pianoforge.app.settings import save_settings

    save_settings(upgraded, path)
    assert load_settings(path).fit_white_keys is True


# --------------------------------------------------------------------------
# Piano profile stays C2..C7
# --------------------------------------------------------------------------
def test_folded_bass_lands_inside_the_advanced_profile():
    notes = [_note(p, 0.0, duration=1.0) for p in (29, 30, 31, 32, 33, 34, 35)]
    result = range_fit.fit_to_profile(Score(notes=notes), enable_revoice=False)

    assert all(piano_map.ADVANCED.contains(n.pitch) for n in result.score.notes)
    assert {n.pitch for n in result.score.notes} == {41, 42, 43, 44, 45, 46, 47}
