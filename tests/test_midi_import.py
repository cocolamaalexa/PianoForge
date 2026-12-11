"""Direct .mid / .midi import, plus dropping a file on the window."""

import io
import struct

import mido
import pytest
from PySide6.QtCore import QMimeData, QUrl

from pianoforge.app import source_panel
from pianoforge.app.settings import AppSettings
from pianoforge.core import midi_io


def _midi_bytes(notes=((60, 0), (64, 0), (67, 0))):
    """A tiny type-0 MIDI file with quarter-note triads."""
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    for pitch, _start in notes:
        track.append(mido.Message("note_on", note=pitch, velocity=90, time=0))
    for pitch, _start in notes:
        track.append(mido.Message("note_off", note=pitch, velocity=0, time=0))
    track.append(mido.Message("note_on", note=72, velocity=80, time=480))
    track.append(mido.Message("note_off", note=72, velocity=0, time=480))
    buffer = io.BytesIO()
    mid.save(file=buffer)
    return buffer.getvalue()


@pytest.fixture()
def midi_file(tmp_path):
    path = tmp_path / "Song.MID"
    path.write_bytes(_midi_bytes())
    return path


def test_midi_extension_is_recognised_case_insensitively(tmp_path):
    assert source_panel.is_import_path(tmp_path / "a.mid")
    assert source_panel.is_import_path(tmp_path / "a.MIDI")
    assert source_panel.is_import_path(tmp_path / "a.mp3")
    assert not source_panel.is_import_path(tmp_path / "a.txt")


def test_dialog_filter_offers_midi_first(tmp_path):
    assert "*.mid" in source_panel.IMPORT_FILTER
    assert "*.midi" in source_panel.IMPORT_FILTER
    assert "*.mp3" in source_panel.IMPORT_FILTER


def test_import_path_parses_midi_exactly(midi_file):
    score, raw, name = source_panel.import_path(midi_file, AppSettings())

    assert name == "Song.MID"
    assert raw == midi_file.read_bytes()
    assert score.source_kind == "midi"
    assert score.is_transcribed is False
    assert [n.pitch for n in score.notes] == [60, 64, 67, 72]
    assert all(n.confidence == 1.0 for n in score.notes)
    assert all(n.source == "midi" for n in score.notes)


def test_import_path_rejects_unknown_types(tmp_path):
    path = tmp_path / "thing.txt"
    path.write_text("hello")

    with pytest.raises(ValueError, match="unsupported file type"):
        source_panel.import_path(path, AppSettings())


def test_dropped_import_path_picks_the_first_supported_local_file(tmp_path):
    supported = tmp_path / "take.mid"
    supported.write_bytes(_midi_bytes())
    urls = [
        QUrl.fromLocalFile(str(tmp_path / "notes.txt")),
        QUrl("https://example.com/song.mid"),
        QUrl.fromLocalFile(str(supported)),
    ]

    assert source_panel.dropped_import_path(urls) == str(supported)
    assert source_panel.dropped_import_path([]) is None
    assert source_panel.dropped_import_path(
        [QUrl.fromLocalFile(str(tmp_path / "notes.txt"))]
    ) is None


def test_window_accepts_drops_and_routes_the_file(qapp, monkeypatch, midi_file):
    from pianoforge.app.main_window import MainWindow

    window = MainWindow()
    try:
        assert window.acceptDrops() is True
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(midi_file))])
        assert window.drop_event_path(mime) == str(midi_file)

        seen = []
        monkeypatch.setattr(window, "import_file", seen.append)

        class _Event:
            def __init__(self, mime):
                self._mime = mime
                self.accepted = False

            def mimeData(self):
                return self._mime

            def acceptProposedAction(self):
                self.accepted = True

        event = _Event(mime)
        window.dragEnterEvent(event)
        assert event.accepted is True
        window.dropEvent(event)
        assert seen == [str(midi_file)]
    finally:
        window.close()


def test_window_drop_of_unknown_file_is_ignored(qapp, tmp_path):
    from pianoforge.app.main_window import MainWindow

    window = MainWindow()
    try:
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(tmp_path / "readme.txt"))])
        assert window.drop_event_path(mime) is None
    finally:
        window.close()


def test_dropped_midi_lands_in_the_library(qapp, tmp_path, monkeypatch, midi_file):
    """The whole drop path: import worker -> library folder with meta.json."""
    from PySide6.QtTest import QTest

    from pianoforge.app.main_window import MainWindow

    window = MainWindow()
    root = tmp_path / "library"
    monkeypatch.setattr(window.state, "library_root", root)
    try:
        import pianoforge.core.library as library

        monkeypatch.setattr(library, "default_library_root", lambda: root)
        window.import_file(midi_file)
        for _ in range(300):
            qapp.processEvents()
            QTest.qWait(10)
            if window.import_worker is None:
                break

        assert window.state.original is not None
        assert window.state.original.source_kind == "midi"
        assert window.state.score is not None
        folder = window.state.source_folder
        assert folder is not None
        assert (folder / "score.json").exists()
        assert (folder / "original.json").exists()
    finally:
        window.close()

def _smf(*events: bytes, fmt: int = 0, tpb: int = 480) -> bytes:
    """Wrap raw track events (delta time + message bytes) in a MIDI file."""
    track = b"".join(events)
    return (
        b"MThd" + struct.pack(">IHHH", 6, fmt, 1, tpb)
        + b"MTrk" + struct.pack(">I", len(track)) + track
    )


def _vlq(value: int) -> bytes:
    out = [value & 0x7F]
    value >>= 7
    while value:
        out.insert(0, (value & 0x7F) | 0x80)
        value >>= 7
    return bytes(out)


def test_out_of_range_data_bytes_are_clipped_instead_of_raising():
    """Old web files store a velocity/controller/pitch value above 127."""
    data = _smf(
        _vlq(0) + bytes([0x90, 60, 200]),    # velocity 200
        _vlq(480) + bytes([0x80, 60, 0]),    # note off
        _vlq(0) + bytes([0xB0, 7, 200]),     # controller (volume) 200
        _vlq(0) + bytes([0xE0, 0x00, 200]),  # pitch wheel MSB 200
        _vlq(0) + bytes([0x90, 64, 90]),
        _vlq(480) + bytes([0x80, 64, 0]),
    )

    score = midi_io.parse_midi(data, title="Web MIDI")

    assert [n.pitch for n in score.notes] == [60, 64]
    assert score.notes[0].velocity == 127       # clamped, not rejected
    assert score.notes[1].duration == pytest.approx(0.5)


def test_import_path_accepts_a_clipped_web_file(tmp_path):
    path = tmp_path / "bitmidi.mid"
    path.write_bytes(_smf(
        _vlq(0) + bytes([0x91, 67, 255]),
        _vlq(480) + bytes([0x81, 67, 0]),
    ))

    score, _raw, _name = source_panel.import_path(path, AppSettings())

    assert [n.pitch for n in score.notes] == [67]


def test_track_damaged_after_valid_events_keeps_them():
    """A velocity byte above 127 is clamped; the real notes still import."""
    data = _smf(
        _vlq(0) + bytes([0x90, 60, 90]),
        _vlq(480) + bytes([0x80, 60, 0]),
        _vlq(0) + bytes([0x90, 64, 90]),
        _vlq(480) + bytes([0x80, 64, 200]),    # unchanged velocity byte is ignored
    )

    score = midi_io.parse_midi(data)

    assert [n.pitch for n in score.notes] == [60, 64]
    assert score.notes[1].duration == pytest.approx(0.5)


def test_unreadable_track_is_skipped_but_the_others_import():
    """Running status with no previous status byte: that track is dropped."""
    broken = _vlq(0) + bytes([0x3C, 0x5A])       # data bytes, no status byte
    good = _vlq(0) + bytes([0x90, 62, 90]) + _vlq(480) + bytes([0x80, 62, 0])
    data = (
        b"MThd" + struct.pack(">IHHH", 6, 1, 2, 480)
        + b"MTrk" + struct.pack(">I", len(broken)) + broken
        + b"MTrk" + struct.pack(">I", len(good)) + good
    )

    score = midi_io.parse_midi(data)

    assert [n.pitch for n in score.notes] == [62]


def test_missing_track_header_still_imports_the_header():
    data = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480)

    score = midi_io.parse_midi(data)

    assert score.notes == []
    assert score.source_kind == "midi"


def test_clipping_only_touches_channel_data_bytes():
    data = _smf(
        _vlq(0) + bytes([0xFF, 0x51, 0x03, 0x07, 0xA1, 0x20]),  # tempo 500000
        _vlq(0) + bytes([0x90, 60, 220]),
        _vlq(480) + bytes([0x80, 60, 0]),
    )

    fixed = midi_io._clipped_midi_bytes(data)

    assert fixed != data
    assert fixed.endswith(bytes([0x00, 0x90, 60, 127]) + _vlq(480) + bytes([0x80, 60, 0]))
    assert fixed[:14] == data[:14]                       # the header is untouched
    assert fixed[4 + 8:14].endswith(data[12:14])
    # Files without a damaged byte are returned exactly as they are.
    clean = _smf(_vlq(0) + bytes([0x90, 60, 90]), _vlq(480) + bytes([0x80, 60, 0]))
    assert midi_io._clipped_midi_bytes(clean) == clean
    # Times and the tempo map are untouched by clamping.
    score = midi_io.parse_midi(data)
    assert score.tempo_map[0][1] == pytest.approx(120.0)
    assert score.notes[0].start == pytest.approx(0.0)
    assert score.notes[0].duration == pytest.approx(0.5)
