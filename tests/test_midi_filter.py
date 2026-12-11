"""MIDI import: drums are always skipped, backing instruments optionally."""

import io

import mido
import pytest

from pianoforge.app import source_panel
from pianoforge.app.settings import AppSettings
from pianoforge.core import midi_io


TICKS = 480


def _track(name, program=None, channel=0, pitches=(), is_drum=False):
    track = mido.MidiTrack()
    track.name = name
    track.is_drum = bool(is_drum)
    if program is not None:
        track.append(mido.Message(
            "program_change", program=program, channel=channel, time=0
        ))
    tick = 0
    for index, pitch in enumerate(pitches):
        start = index * TICKS
        track.append(mido.Message(
            "note_on", note=pitch, velocity=90, channel=channel,
            time=start - tick,
        ))
        track.append(mido.Message(
            "note_off", note=pitch, velocity=0, channel=channel, time=TICKS // 2,
        ))
        tick = start + TICKS // 2
    return track


def _midi(tracks) -> bytes:
    mid = mido.MidiFile(ticks_per_beat=TICKS, type=1)
    conductor = mido.MidiTrack()
    conductor.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
    conductor.append(mido.MetaMessage("time_signature", numerator=4, denominator=4))
    mid.tracks.append(conductor)
    for track in tracks:
        mid.tracks.append(track)
    buffer = io.BytesIO()
    mid.save(file=buffer)
    return buffer.getvalue()


def _band_midi() -> bytes:
    """Piano + bass + strings + drums + synth lead, all on their own tracks."""
    return _midi([
        _track("Piano", program=0, channel=0, pitches=(60, 64)),
        _track("Bass", program=33, channel=1, pitches=(36,)),
        _track("Strings", program=48, channel=2, pitches=(55,)),
        _track("Drums", channel=9, pitches=(38,), is_drum=True),
        _track("Lead", program=80, channel=3, pitches=(72,)),
    ])


def _pitches(score):
    return sorted(n.pitch for n in score.notes)


def test_drums_are_always_skipped():
    data = _band_midi()
    for piano_only in (False, True):
        score = midi_io.parse_midi(data, piano_only=piano_only)
        assert 38 not in _pitches(score)


def test_piano_only_keeps_the_piano_track_and_drops_backing():
    score = midi_io.parse_midi(_band_midi(), piano_only=True)
    assert _pitches(score) == [60, 64]


def test_unchecked_import_keeps_every_non_drum_track():
    score = midi_io.parse_midi(_band_midi(), piano_only=False)
    assert _pitches(score) == [36, 55, 60, 64, 72]


def test_drum_track_is_detected_by_channel():
    data = _midi([
        _track("Piano", program=0, channel=0, pitches=(60,)),
        # Channel 10 but is_drum left unset (some exporters forget).
        _track("Drums10", channel=9, pitches=(38,)),
    ])
    assert _pitches(midi_io.parse_midi(data, piano_only=False)) == [60]


def test_track_is_drum_flag_is_honoured_in_memory():
    # is_drum is not stored in a Standard MIDI File, so it only matters for an
    # in-memory MidiFile (e.g. built by a plugin) - but it must win then.
    piano = _track("Piano", program=0, channel=0, pitches=(60,))
    flagged = _track("Flagged", channel=2, pitches=(40,), is_drum=True)
    assert midi_io.select_tracks([piano, flagged], piano_only=False) == [piano]


def test_no_piano_falls_back_to_a_lead_instrument():
    data = _midi([
        _track("Organ", program=16, channel=0, pitches=(64, 67)),
        _track("Bass", program=33, channel=1, pitches=(36,)),
        _track("Strings", program=48, channel=2, pitches=(50,)),
        _track("Pad", program=89, channel=3, pitches=(74,)),
        _track("Drums", channel=9, pitches=(38,), is_drum=True),
    ])
    assert _pitches(midi_io.parse_midi(data, piano_only=True)) == [64, 67]


def test_backing_only_file_reports_why_it_is_empty():
    data = _midi([
        _track("Bass", program=33, channel=0, pitches=(36,)),
        _track("Strings", program=48, channel=1, pitches=(50,)),
        _track("SFX", program=120, channel=2, pitches=(80,)),
    ])
    with pytest.raises(ValueError, match="Piano / Lead Only"):
        midi_io.parse_midi(data, piano_only=True)
    # Unchecked, the same file still imports (drums aside).
    assert _pitches(midi_io.parse_midi(data, piano_only=False)) == [36, 50, 80]


def test_select_tracks_keeps_meta_tracks_for_tempo():
    tracks = [_track("Piano", program=0, channel=0, pitches=(60,))]
    mid = mido.MidiFile(ticks_per_beat=TICKS, type=1)
    conductor = mido.MidiTrack()
    conductor.append(mido.MetaMessage("set_tempo", tempo=400000, time=0))
    mid.tracks.extend([conductor, *tracks])
    kept = midi_io.select_tracks(mid.tracks, piano_only=True)
    assert conductor in kept
    assert tracks[0] in kept


def test_import_path_uses_the_settings_switch(tmp_path):
    path = tmp_path / "Band.mid"
    path.write_bytes(_band_midi())

    settings = AppSettings()
    assert settings.midi_piano_only is True  # on by default
    score, _raw, _name = source_panel.import_path(path, settings)
    assert _pitches(score) == [60, 64]

    settings.midi_piano_only = False
    score, _raw, _name = source_panel.import_path(path, settings)
    assert _pitches(score) == [36, 55, 60, 64, 72]


def test_state_toggles_and_reloads_the_loaded_midi(qapp, tmp_path):
    from pianoforge.app.state import AppState

    path = tmp_path / "Band.mid"
    path.write_bytes(_band_midi())
    state = AppState(AppSettings())
    score, raw, name = source_panel.import_path(path, state.settings)
    state.load_score(score, raw_bytes=raw, raw_name=name, persist=False)
    assert _pitches(state.score) == [60, 64]

    assert state.set_piano_only(False, persist=False) is True
    assert state.settings.midi_piano_only is False
    assert _pitches(state.score) == [36, 55, 60, 64, 72]

    assert state.set_piano_only(True, persist=False) is True
    assert _pitches(state.score) == [60, 64]


def test_window_checkbox_reflects_the_setting(qapp, monkeypatch):
    from pianoforge.app import main_window
    from pianoforge.app.settings import AppSettings

    monkeypatch.setattr(main_window, "load_settings", lambda: AppSettings())
    window = main_window.MainWindow()
    try:
        assert window.piano_only_check.isChecked() is True
        assert "Piano / Lead" in window.piano_only_check.text()
        assert "Drums" in window.piano_only_check.toolTip()
    finally:
        window.close()

def test_dialog_checkbox_defaults_on_and_persists(qapp, monkeypatch, tmp_path):
    from pathlib import Path

    saved = []
    monkeypatch.setattr(
        source_panel, "save_settings", lambda settings: saved.append(settings.midi_piano_only)
    )
    settings = AppSettings()
    panel = source_panel.SourcePanel(settings, Path(tmp_path))
    try:
        assert panel.piano_only.isChecked() is True
        assert "Drums" in panel.piano_only.text()
        panel.piano_only.setChecked(False)
        assert settings.midi_piano_only is False
        assert saved == [False]
    finally:
        panel.close()


def test_filter_toggle_rewrites_the_library_score(qapp, tmp_path):
    from pianoforge.app.state import AppState
    from pianoforge.core import library

    settings = AppSettings()
    path = tmp_path / "Band.mid"
    path.write_bytes(_band_midi())
    score, raw, name = source_panel.import_path(path, settings)
    folder = library.create_import(tmp_path / "lib", score, raw_bytes=raw, raw_name=name)

    state = AppState(settings)
    state.load_from_library(folder)
    assert _pitches(state.score) == [60, 64]

    assert state.set_piano_only(False, persist=False) is True
    assert _pitches(library.load_score(folder)) == [36, 55, 60, 64, 72]
