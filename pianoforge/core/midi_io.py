"""Parse a MIDI file (bytes or path) into a unified :class:`Score`.

Handles the tempo map, time/key signatures, note on/off pairing (including
``note_on`` with velocity 0) and multi-track merging. ``mido`` is imported
lazily so the rest of ``core`` stays importable without it.

Real files from the free-MIDI sites are often sloppy: data bytes above 127,
a track that cannot be read to its end. Those are repaired instead of
rejected - see :func:`_open_midi_file`.
"""

from __future__ import annotations

from io import BytesIO

from .models import Note, Score

# mido key name -> signed accidental count (positive = sharps, negative = flats)
_MAJOR_KEYS = {
    "C": 0, "G": 1, "D": 2, "A": 3, "E": 4, "B": 5, "F#": 6, "C#": 7,
    "F": -1, "Bb": -2, "Eb": -3, "Ab": -4, "Db": -5, "Gb": -6, "Cb": -7,
}
_MINOR_KEYS = {
    "A": 0, "E": 1, "B": 2, "F#": 3, "C#": 4, "G#": 5, "D#": 6, "A#": 7,
    "D": -1, "G": -2, "C": -3, "F": -4, "Bb": -5, "Eb": -6, "Ab": -7,
}


def _accidental_tuple(signed: int) -> tuple[int, int]:
    return (signed, 0) if signed >= 0 else (0, -signed)


def _key_signature(key_name: str) -> tuple[int, int]:
    if not key_name:
        return (0, 0)
    if key_name.endswith("m"):
        signed = _MINOR_KEYS.get(key_name[:-1], 0)
    else:
        signed = _MAJOR_KEYS.get(key_name, 0)
    return _accidental_tuple(signed)


#: General MIDI programs a 'piano / lead only' import keeps: 0-7 are the
#: acoustic/grand/upright/electric pianos through Clavinet.
PIANO_PROGRAMS = frozenset(range(0, 8))
#: The General MIDI drum channel (0-based). Some files put drums on another
#: channel, so each track's ``is_drum`` flag is honoured too.
DRUM_CHANNEL = 9
#: Channel-message data-byte counts by status nibble (0xC0/0xD0 take one).
_DATA_LENGTHS = {0x8: 2, 0x9: 2, 0xA: 2, 0xB: 2, 0xC: 1, 0xD: 1, 0xE: 2}
#: A complete, empty single-track MIDI file (header + one empty ``MTrk``).
_EMPTY_MIDI_FILE = (
    b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x01\xe0"
    b"MTrk\x00\x00\x00\x00"
)
#: SysEx status bytes (they carry a length field before their payload).
_SYSEX = (0xF0, 0xF7)
#: Instruments that can carry a lead when a file has no piano track:
#: chromatic percussion, organ, guitar, brass, reeds, pipes and synth leads.
#: Bass, strings/ensembles, synth pads and sound effects are backing.
LEAD_PROGRAMS = frozenset(range(8, 32)) | frozenset(range(56, 88))


def _load_mido():
    try:
        import mido
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise RuntimeError(
            "mido is required to read MIDI files: pip install mido"
        ) from exc
    return mido


def _open_midi_file(data: bytes):
    """Open MIDI bytes with mido, clamping out-of-range data bytes.

    Plenty of the ``.mid`` files on the free-MIDI sites carry data bytes above
    127 (a velocity of 200, a controller value of 130...), which mido rejects
    with ``data byte must be in range 0..127``. ``clip=True`` makes mido clamp
    them; files that are already clean are handed over untouched. A file with
    damaged bytes is pre-clamped by :func:`_clipped_midi_bytes` instead, so a
    track whose bytes are misaligned still keeps every later event, and older
    mido releases without the ``clip`` keyword work too.
    """
    fixed = _clipped_midi_bytes(data)
    if fixed != data:
        return _read_midi_file(_load_mido(), fixed, clip=False)
    return _read_midi_file(_load_mido(), data, clip=True)


def _read_midi_file(mido, data: bytes, *, clip: bool):
    """Open MIDI bytes; a file mido refuses is re-read track by track.

    A damaged chunk header makes mido raise before it keeps a single track.
    The tracks are then read here one by one, so the notes of every readable
    track still come through instead of the whole import failing.
    """
    try:
        return mido.MidiFile(file=BytesIO(data), clip=clip)
    except (OSError, EOFError, IndexError, ValueError):
        header = _parse_header(data)
        if header is None or header[1] == 0:
            raise
        fmt, tracks, tpb, offset = header
        intact = _intact_tracks(data, offset)
        if not intact:
            # Every track is beyond repair: an empty score beats crashing.
            intact = [b""] * tracks
        # Open a header that always declares exactly one empty track (the
        # original header may count more, or its first chunk may be gone).
        scratch = _EMPTY_MIDI_FILE[:10] + b"\x00\x01" + bytes(data[12:offset])
        scratch += b"MTrk\x00\x00\x00\x00"
        mid = mido.MidiFile(file=BytesIO(scratch), clip=clip)
        mid.tracks.clear()
        mid.type, mid.ticks_per_beat = fmt, tpb
        for raw in intact:
            mid.tracks.append(_track_from_raw(mido, raw, clip))
        return mid


def _intact_tracks(data: bytes, offset: int) -> list[bytes]:
    """The raw payload of every readable ``MTrk`` chunk, damaged ones included."""
    found = []
    while offset + 8 <= len(data):
        if data[offset:offset + 4] != b"MTrk":
            break
        size = int.from_bytes(data[offset + 4:offset + 8], "big")
        start = offset + 8
        end = start + size
        if end > len(data):
            found.append(data[start:])  # truncated last chunk: keep what is there
            break
        found.append(data[start:end])
        offset = end
    return found


def _track_from_raw(mido, raw: bytes, clip: bool):
    """A track built from raw chunk bytes; an unreadable track keeps its bytes."""
    single_track = _EMPTY_MIDI_FILE[:14] + b"MTrk" + len(raw).to_bytes(4, "big") + raw
    try:
        return mido.MidiFile(file=BytesIO(single_track), clip=clip).tracks[0]
    except Exception:
        track = mido.MidiTrack()
        track._raw_bytes = raw  # type: ignore[attr-defined]
        track.clip = clip  # type: ignore[attr-defined]
        return track


def _clipped_midi_bytes(data: bytes) -> bytes:
    """Copy an SMF with every data byte above 127 clamped to 127.

    Status bytes keep their high bit and delta-time varints are left alone,
    so only channel-message and sysex payloads are touched.
    """
    out = bytearray(data)
    header = _parse_header(bytes(out))
    if header is None:
        return bytes(out)
    fmt, tracks, _tpb, offset = header
    if fmt > 1:
        return bytes(out)  # unknown layout: let mido report the problem
    while tracks and offset + 8 <= len(out):
        if bytes(out[offset:offset + 4]) != b"MTrk":
            break  # unknown chunk (e.g. SMPTE offset): stop, keep what we have
        size = int.from_bytes(out[offset + 4:offset + 8], "big")
        start = offset + 8
        _clamp_track(out, start, end=min(start + size, len(out)))
        offset = start + size
        tracks -= 1
    return bytes(out)


def _parse_header(data: bytes) -> tuple[int, int, int, int] | None:
    """(format, track count, ticks per beat, first chunk offset), or None."""
    if len(data) < 14 or data[:4] != b"MThd":
        return None
    length = int.from_bytes(data[4:8], "big")
    return (
        int.from_bytes(data[8:10], "big"),
        int.from_bytes(data[10:12], "big"),
        int.from_bytes(data[12:14], "big"),
        min(8 + length, len(data)),
    )


def _clamp_track(buf: bytearray, pos: int, *, end: int) -> None:
    """Clamp the out-of-range data bytes of one track, in place.

    Every data byte is visited (not only those of readable events), so later
    status bytes stay aligned and the clamped file always parses.
    """
    last_status = 0
    while pos < end:
        pos = _skip_varint(buf, pos)          # delta time
        if pos >= end:
            break
        byte = buf[pos]
        if byte == 0xFF:                      # meta: type, length, payload
            if pos + 1 >= end:
                break
            length, pos = _read_varint(buf, pos + 2)
            pos = min(pos + length, end)
            continue
        if byte in _SYSEX:                    # sysex: length, payload
            length, pos = _read_varint(buf, pos + 1)
            pos = min(pos + length, end)
            continue
        if byte & 0x80:                       # status byte
            last_status = byte
            pos += 1
        count = _DATA_LENGTHS.get(last_status >> 4, 2)  # running status reuses it
        for _ in range(count):
            if pos >= end:
                return
            if buf[pos] & 0x80:
                buf[pos] = 127
            pos += 1


def _read_varint(buf: bytearray, pos: int) -> tuple[int, int]:
    """Read a variable-length quantity: (value, position after it)."""
    value = 0
    while pos < len(buf):
        byte = buf[pos]
        pos += 1
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            break
    return value, pos


def _skip_varint(buf: bytearray, pos: int) -> int:
    """Advance past a variable-length quantity; returns the position after it."""
    while pos < len(buf) and buf[pos] & 0x80:
        pos += 1
    return pos + 1


def _iter_salvaged_events(mido, track):
    """Yield a track's messages, keeping the good ones when it is malformed.

    mido drops every event of a track it cannot finish reading (a truncated
    file, a stray status byte). The events before the damage are still good,
    so a track kept as raw bytes (:func:`_track_from_raw`) is read again by
    hand up to the first error.
    """
    raw = getattr(track, "_raw_bytes", None)
    if raw is None:      # an ordinary track: mido already parsed it
        try:
            return list(track)
        except Exception:  # pragma: no cover - defensive
            return []
    if not raw:          # pragma: no cover - an empty chunk
        return []
    try:
        from mido.midifiles import midifiles as reader
        read_variable_int = reader.read_variable_int
        read_bytes = reader.read_bytes
        read_meta_message = reader.read_meta_message
        read_sysex = reader.read_sysex
        read_message = reader.read_message
    except (ImportError, AttributeError):  # pragma: no cover - mido changed
        return []
    clip = bool(getattr(track, "clip", False))
    last_status = None
    events: list = []
    buffer = BytesIO(bytes(raw))
    try:
        while True:
            delta = read_variable_int(buffer)
            peek = buffer.read(1)
            if not peek:
                break                     # truncated: nothing more to read
            status = peek[0]
            if status < 0x80:
                if last_status is None:
                    break                 # a stray data byte
                status = last_status      # running status
                buffer.seek(-1, 1)        # the byte is this message data
            if status == 0xFF:
                events.append(read_meta_message(buffer, delta))
                continue
            if status in _SYSEX:
                events.append(read_sysex(buffer, delta, clip))
                continue
            if status >= 0xF0:
                break                     # system-common message: stop
            last_status = status
            size = _DATA_LENGTHS.get(status >> 4, 2) - 1
            events.append(read_message(buffer, status, read_bytes(buffer, size), delta, clip))
    except Exception:
        pass                          # keep whatever was read before the damage
    return events


def _track_channels(track) -> set[int]:
    """The MIDI channels a track actually uses (ignoring meta events)."""
    channels = set()
    for msg in _iter_salvaged_events(_load_mido(), track):
        channel = getattr(msg, "channel", None)
        if channel is not None:
            channels.add(int(channel))
    return channels


def _track_program(track) -> int | None:
    """The first General MIDI program change on a track (None if there is none)."""
    for msg in _iter_salvaged_events(_load_mido(), track):
        if msg.type == "program_change":
            return int(msg.program)
    return None


def _is_drum_track(track, channels: set[int]) -> bool:
    """Whether a track is percussion (MIDI channel 10 or ``is_drum``)."""
    if getattr(track, "is_drum", False):
        return True
    if DRUM_CHANNEL in channels:
        return True
    for msg in _iter_salvaged_events(_load_mido(), track):
        if getattr(msg, "is_drum", False):
            return True
    return False


def is_piano_track(track) -> bool:
    """Whether a track is a dedicated piano part (program 0-7, no drums)."""
    channels = _track_channels(track)
    if not channels or _is_drum_track(track, channels):
        return False
    program = _track_program(track)
    # No program change means the file relies on the channel default, which
    # is the Acoustic Grand Piano on every General MIDI player.
    return program is None or program in PIANO_PROGRAMS


def _has_notes(track) -> bool:
    return any(
        getattr(m, "type", "") in ("note_on", "note_off")
        for m in _iter_salvaged_events(_load_mido(), track)
    )


def select_tracks(tracks, piano_only: bool = False) -> list:
    """Pick the tracks to merge: drums never, plus non-piano ones if asked.

    ``piano_only`` keeps General MIDI pianos (programs 0-7) and, when the
    file has no piano track at all, melodic leads (chromatic percussion,
    organ, guitar, brass, reeds and synth leads) instead of returning
    nothing. Bass, orchestral strings/ensembles, synth pads and sound
    effects are treated as backing and left out. Meta-only conductor tracks
    (tempo / time signature) are always kept.
    """
    kept: list = []       # conductor tracks (no notes) are always merged
    melodic: list = []    # playable, non-drum tracks
    for track in tracks:
        if not _has_notes(track):
            kept.append(track)
            continue
        if _is_drum_track(track, _track_channels(track)):
            continue  # percussion never becomes a piano macro
        melodic.append(track)
        if not piano_only:
            kept.append(track)
    if not piano_only:
        return kept

    pianos = [t for t in melodic if is_piano_track(t)]
    if pianos:
        return kept + pianos

    # No dedicated piano: keep the instruments that can carry a lead line.
    leads = [
        t for t in melodic
        if (program := _track_program(t)) is None or program in LEAD_PROGRAMS
    ]
    return kept + leads


# Two onsets this close are the same strike. Black MIDI exports stack
# 10-30 identical copies of every note at one instant; they all sound on
# the same frame, so keeping one changes nothing audible.
STACK_EPS = 0.002


def _collapse_stacks(notes: list[Note], *, eps: float = STACK_EPS) -> list[Note]:
    """Merge same-pitch notes stacked on one instant into a single note.

    A stack becomes one note at its earliest onset, keeping the longest
    duration and the highest velocity, so the sound is unchanged while the
    score (and every pass over it) shrinks back to something playable."""
    if len(notes) < 2:
        return notes
    stacks: dict[int, list[Note]] = {}
    counted = 0  # notes still sounding on their own (for the no-op check)
    for note in sorted(notes, key=lambda n: n.start):
        group = stacks.setdefault(note.pitch, [])
        head = group[-1] if group else None
        if head is not None and note.start - head.start <= eps:
            # Same instant: keep the longest tail and the hardest strike.
            keep_duration = note if note.duration > head.duration else head
            group[-1] = Note(
                pitch=head.pitch,
                start=head.start,
                duration=keep_duration.duration,
                velocity=max(head.velocity, note.velocity),
                confidence=max(head.confidence, note.confidence),
                hand=head.hand,
                source=head.source,
            )
        else:
            group.append(note)
            counted += 1
    if counted == len(notes):
        return notes  # nothing was stacked: keep the original order
    return [note for group in stacks.values() for note in group]


def _score_from_midi_file(
    mido, mid, *, title: str, source_ref: str, piano_only: bool
) -> Score:
    """Build the score of an already-opened ``mido.MidiFile``."""
    tpb = mid.ticks_per_beat or 480

    # Drums are always skipped; "piano / lead only" additionally drops backing
    # instruments (bass, strings, pads, effects) when a piano track exists.
    tracks = list(mid.tracks)
    selected = select_tracks(tracks, piano_only=piano_only)
    merged = mido.merge_tracks(selected) if selected else []

    tempo = 500000  # microseconds per beat, default 120 bpm
    tempo_map: list[tuple[float, float]] = [(0.0, 60_000_000 / tempo)]
    time_signature = (4, 4)
    key_signature = (0, 0)

    absolute_tick = 0
    now = 0.0
    active: dict[tuple[int, int], list[tuple[float, int]]] = {}
    notes: list[Note] = []

    for msg in merged:
        absolute_tick += msg.time
        now += mido.tick2second(msg.time, tpb, tempo)

        if msg.type == "set_tempo":
            tempo = msg.tempo
            tempo_map.append((now, 60_000_000 / tempo))
        elif msg.type == "time_signature":
            time_signature = (msg.numerator, msg.denominator)
        elif msg.type == "key_signature":
            key_signature = _key_signature(msg.key)
        elif msg.type == "note_on" and msg.velocity > 0:
            active.setdefault((msg.channel, msg.note), []).append((now, msg.velocity))
        elif msg.type in ("note_off",) or (msg.type == "note_on" and msg.velocity == 0):
            stack = active.get((msg.channel, msg.note))
            if stack:
                start, velocity = stack.pop(0)
                notes.append(
                    Note(
                        pitch=msg.note,
                        start=start,
                        duration=max(now - start, 0.0),
                        velocity=velocity,
                        confidence=1.0,
                        source="midi",
                    )
                )

    # Any notes left hanging (no matching note_off): close at the end.
    for (_, pitch), stack in active.items():
        for start, velocity in stack:
            notes.append(
                Note(pitch=pitch, start=start, duration=max(now - start, 0.0),
                     velocity=velocity, confidence=1.0, source="midi")
            )

    notes = _collapse_stacks(notes)
    notes.sort(key=lambda n: (n.start, n.pitch))

    if piano_only and not notes and any(_has_notes(t) for t in tracks):
        raise ValueError(
            "this MIDI has no piano or lead tracks left after filtering - "
            "untick 'Piano / Lead Only' to import every non-drum track"
        )

    total_beats = absolute_tick / tpb
    beats_per_bar = time_signature[0] * (4 / time_signature[1]) if time_signature[1] else 4
    bars = int(round(total_beats / beats_per_bar)) if beats_per_bar else 0

    return Score(
        title=title,
        notes=notes,
        tempo_map=tempo_map,
        time_signature=time_signature,
        key_signature=key_signature,
        source_kind="midi",
        source_ref=source_ref,
        bars=bars,
    )


def parse_midi(
    data: bytes,
    *,
    title: str = "Untitled",
    source_ref: str = "",
    piano_only: bool = False,
) -> Score:
    """Parse raw MIDI bytes into a :class:`Score`.

    Damaged files are repaired rather than rejected: out-of-range data bytes
    are clamped, and a track mido cannot finish keeps the events read before
    the damage (see :func:`_open_midi_file`).
    """
    mido = _load_mido()
    mid = _open_midi_file(data)
    return _score_from_midi_file(
        mido, mid, title=title, source_ref=source_ref, piano_only=piano_only
    )


def load_midi(path: str, *, title: str | None = None) -> Score:
    """Parse a ``.mid`` file from disk into a :class:`Score`."""
    with open(path, "rb") as fh:
        data = fh.read()
    import os

    return parse_midi(data, title=title or os.path.splitext(os.path.basename(path))[0],
                      source_ref=path)
