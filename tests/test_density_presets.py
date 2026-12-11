"""Tests for the relaxed Balanced defaults and the density presets.

The presets trade clutter for richness:

* ``sparse`` keeps only melody + bass for noisy YouTube captures,
* ``balanced`` (default) is a natural two-hand arrangement,
* ``full`` keeps almost every transcribed note for dense piano solos.

These tests pin the numeric defaults, the preset plumbing through
``AppSettings``, and the end-to-end ``AppState.set_arrangement_density`` refit.
The presets no longer have a widget: the side panel exposes Song Style plus the
Fine-Tune sliders (see ``test_finetune.py``).
"""

import json

import pytest

from pianoforge.app.settings import (
    ARRANGEMENT_PRESETS,
    AppSettings,
    apply_arrangement_preset,
    load_settings,
    save_settings,
)
from pianoforge.app.state import AppState
from pianoforge.core import audio_io, simplify
from pianoforge.core.models import Note, Score


def _note(pitch, start=0.0, duration=0.4, velocity=100, confidence=0.9):
    return Note(
        pitch=pitch, start=start, duration=duration,
        velocity=velocity, confidence=confidence, source="audio",
    )


def _dense_audio_score():
    """Eight simultaneous, equal notes inside C2..C7 - a full two-hand chord."""
    pitches = [48, 52, 55, 59, 62, 65, 69, 72]
    return Score(
        title="Dense",
        notes=[_note(p) for p in pitches],
        source_kind="audio",
    )


# --------------------------------------------------------------------------
# Relaxed Balanced defaults
# --------------------------------------------------------------------------
def test_balanced_defaults_are_relaxed():
    settings = AppSettings()
    t = settings.transcription

    assert settings.arrangement_density == "balanced"
    # A full two-hand part fits within the new default cap (was 8).
    assert settings.max_polyphony == 12
    # Harmonic cleanup only removes very quiet (< 0.35x) and ultra-short
    # (< 90 ms) partials, so real melody notes / octave doublings survive.
    assert t.harmonic_ratio == pytest.approx(0.35)
    assert t.harmonic_max_duration == pytest.approx(0.09)
    assert t.suppress_harmonics is True
    assert t.ghost_velocity_ratio == pytest.approx(0.35)
    # Detector cuts sit a little below basic-pitch's 0.5 / 0.3.
    assert t.onset_threshold == pytest.approx(0.45)
    assert t.frame_threshold == pytest.approx(0.25)
    # Roblox repeated notes still get their release gap.
    assert 25.0 <= settings.restrike_gap_ms <= 30.0


def test_balanced_profile_matches_module_defaults():
    profile = simplify.DENSITY_PROFILES["balanced"]

    assert profile.max_polyphony == AppSettings().max_polyphony
    assert profile.harmonic_ratio == simplify.HARMONIC_RATIO
    assert profile.harmonic_max_duration == simplify.HARMONIC_MAX_DURATION


# --------------------------------------------------------------------------
# Preset bundles
# --------------------------------------------------------------------------
def test_every_preset_is_exposed_with_a_label():
    keys = [value for value, _label in ARRANGEMENT_PRESETS]
    assert keys == ["sparse", "balanced", "full"]
    assert all(label for _value, label in ARRANGEMENT_PRESETS)


def test_sparse_is_tighter_than_balanced_than_full():
    s, b, f = AppSettings(), AppSettings(), AppSettings()
    apply_arrangement_preset(s, "sparse")
    apply_arrangement_preset(b, "balanced")
    apply_arrangement_preset(f, "full")

    assert s.max_polyphony < b.max_polyphony < f.max_polyphony
    # Sparse removes more quiet blips than Balanced.
    assert s.transcription.ghost_velocity_ratio > b.transcription.ghost_velocity_ratio
    assert s.transcription.ghost_max_duration >= b.transcription.ghost_max_duration


def test_full_preset_minimal_pruning_keeps_harmonic_suppression_off():
    settings = AppSettings()
    apply_arrangement_preset(settings, "full")

    assert settings.max_polyphony == 24
    assert settings.transcription.suppress_harmonics is False
    # Even in Full, ultra-quiet micro-blips are still cut, just very weakly.
    assert settings.transcription.ghost_velocity_ratio < 0.35


def test_preset_leaves_restrike_gap_and_playback_alone():
    settings = AppSettings(
        restrike_gap_ms=28.0,
        roblox_start_delay_toolbar=2.0,
        roblox_start_delay_hotkey=0.5,
    )
    apply_arrangement_preset(settings, "sparse")

    assert settings.restrike_gap_ms == pytest.approx(28.0)
    assert settings.roblox_start_delay_toolbar == pytest.approx(2.0)
    assert settings.roblox_start_delay_hotkey == pytest.approx(0.5)


def test_unknown_preset_falls_back_to_balanced():
    settings = AppSettings()
    canonical = apply_arrangement_preset(settings, "not-a-preset")

    assert canonical == "balanced"
    assert settings.arrangement_density == "balanced"


# --------------------------------------------------------------------------
# Persistence + migration
# --------------------------------------------------------------------------
def test_density_preset_persists_and_reloads(tmp_path):
    path = tmp_path / "settings.json"
    settings = AppSettings()
    apply_arrangement_preset(settings, "sparse")
    save_settings(settings, path)

    loaded = load_settings(path)

    assert loaded.arrangement_density == "sparse"
    assert loaded.max_polyphony == 4
    assert loaded.transcription.harmonic_ratio == pytest.approx(0.50)


def test_old_settings_without_a_preset_migrate_to_balanced(tmp_path):
    # A file from the previous release: 8-note cap and the aggressive harmonic
    # cut that made full arrangements sound thin.
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "max_polyphony": 8,
        "transcription": {
            "harmonic_ratio": 0.5,
            "harmonic_max_duration": 0.12,
        },
    }), encoding="utf-8")

    loaded = load_settings(path)

    assert loaded.arrangement_density == "balanced"
    assert loaded.max_polyphony == 12
    assert loaded.transcription.harmonic_ratio == pytest.approx(0.35)
    assert loaded.transcription.harmonic_max_duration == pytest.approx(0.09)


def test_known_density_is_not_overwritten_by_migration(tmp_path):
    path = tmp_path / "settings.json"
    settings = AppSettings()
    apply_arrangement_preset(settings, "full")
    save_settings(settings, path)

    loaded = load_settings(path)

    assert loaded.arrangement_density == "full"
    assert loaded.max_polyphony == 24


def test_state_density_preset_changes_note_count_without_reanalysis(qapp):
    state = AppState(AppSettings())
    state.load_score(_dense_audio_score(), persist=False)

    state.set_arrangement_density("sparse")
    sparse = len(state.score.notes)

    state.set_arrangement_density("full")
    full = len(state.score.notes)

    assert sparse == 4
    assert full == 8
    assert sparse < full


def test_full_preset_keeps_almost_every_note():
    notes = [_note(pitch, start=0.0) for pitch in range(48, 73, 3)]
    profile = simplify.DENSITY_PROFILES["full"]

    out = simplify.simplify_notes(notes, max_polyphony=profile.max_polyphony)

    assert len(out) == len(notes)


def test_sparse_preset_focuses_on_melody_and_bass():
    notes = [_note(pitch, start=0.0, velocity=90 + pitch) for pitch in range(48, 73, 3)]
    profile = simplify.DENSITY_PROFILES["sparse"]

    out = simplify.simplify_notes(notes, max_polyphony=profile.max_polyphony)
    pitches = {n.pitch for n in out}

    assert len(out) == profile.max_polyphony
    assert min(n.pitch for n in notes) in pitches  # bass protected
    assert max(n.pitch for n in notes) in pitches  # melody protected
