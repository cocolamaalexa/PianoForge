"""Shift choreography: turn notes into an ordered key-event stream and
validate it against the three JJS Shift rules before export.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from . import keymap, simplify
from .models import Score

#: Simultaneous-event window (seconds).
WINDOW = 0.002

#: Key events this close are one physical chord cluster. Inside a cluster the
#: four phases are enforced even when the detector mis-timed a voice by a few
#: milliseconds: releases (white then black), black presses, white presses.
#: 4 ms is wide enough to catch a transcription flam and narrow enough that a
#: deliberate fast run (~40 ms+) is never reordered.
CHORD_EVENT_WINDOW = 0.004

SHIFT_KEY = "shift"

#: Roblox samples the keyboard once per frame and its input buffer drops a
#: burst that is too wide, so a single chord attack is capped. 8 keys is above
#: any real piano chord (10ths with both hands are ~6) and below the point
#: where simultaneous presses start getting lost. The cap is voice-aware: the
#: melody (top) and bass (bottom) always survive, the muddy middle does not.
MAX_SIMULTANEOUS_KEYS = 8

#: Notes this close are one physical attack for the burst cap. Wider than the
#: event window so a transcription flam is capped as one chord, not two.
CHORD_BURST_WINDOW = 0.006

#: Minimum time a key is held, so a very short source note still produces a
#: press the game can actually register (and a key never "blinks" in <2 ms).
_MIN_HOLD = 0.020

#: Minimum time a key must be released before it can be pressed again. The game
#: samples the keyboard once per frame, so a legato repeat of one note (release
#: and re-press at the same instant) collapses into a single held note and the
#: repeat is silently lost. A clean 20 ms release gap guarantees two distinct
#: presses without being audible in a fast run.
_RETRIGGER = 0.020

#: A short note only needs a sliver of silence before the next attack of the
#: same key; anything longer than this at the end of a sustained note means the
#: next attack is a separate musical event and the note keeps its full length.
_SLIVER_GAP = 0.005

# Rule 3 ordering ranks (lower = earlier within a chord window):
#   white releases -> black releases -> black presses -> white presses
_RANK = {
    ("up", False): 0,     # white release
    ("up", True): 1,      # black release
    ("shift_up", None): 2,
    ("shift_down", None): 3,
    ("down", True): 4,    # black press
    ("down", False): 5,   # white press
}


@dataclass(frozen=True, slots=True)
class KeyEvent:
    """A single input action at a given time.

    Slotted: a dense score builds hundreds of thousands of these (two per
    note, plus shift events) and the per-instance ``__dict__`` would dominate
    the memory of the whole app.
    """

    time: float
    action: str  # 'down' | 'up' | 'shift_down' | 'shift_up'
    physical_key: str  # base key (e.g. 's'), or 'shift'
    display_char: str  # what the key shows ('' for shift events)
    pitch: int  # MIDI pitch, -1 for shift events
    shift: bool  # for key events: whether Shift is needed

    @property
    def is_shift(self) -> bool:
        return self.action in ("shift_down", "shift_up")


def _rank(ev: KeyEvent) -> int:
    if ev.is_shift:
        return _RANK[(ev.action, None)]
    return _RANK[(ev.action, ev.shift)]


def _order_key(ev: KeyEvent) -> tuple:
    """Sort key of :func:`sort_events`, without the per-event tuple churn."""
    return (round(ev.time, 6), _rank(ev), ev.pitch)


def sort_events(events: list[KeyEvent]) -> list[KeyEvent]:
    return sorted(events, key=_order_key)


def order_key_events(
    events: list[KeyEvent], window: float = CHORD_EVENT_WINDOW
) -> list[KeyEvent]:
    """Put key events into strict 4-phase order within each chord cluster.

    Events whose starts are within ``window`` are one physical cluster. They
    are moved onto the cluster's earliest onset (so a chord lands as one crisp
    attack) and ordered:

    1. white releases (Shift up),
    2. black releases (Shift down),
    3. black presses (Shift down),
    4. white presses (Shift up).

    Within a rank, a release always comes before a press of the same key, so a
    re-strike in one cluster is posted as key-up then key-down.
    """
    if not events:
        return []
    if window <= 0:
        return sorted(events, key=lambda e: (e.time, _rank(e), e.pitch))

    ranks = {id(ev): _rank(ev) for ev in events}
    ordered = sorted(events, key=lambda e: (e.time, ranks[id(e)], e.pitch))
    out: list[KeyEvent] = []
    i = 0
    while i < len(ordered):
        anchor = ordered[i].time
        cluster = [ordered[i]]
        j = i + 1
        while j < len(ordered) and ordered[j].time - anchor <= window:
            cluster.append(ordered[j])
            j += 1
        if len(cluster) == 1:
            out.append(cluster[0])
        else:
            cluster.sort(key=lambda e: (ranks[id(e)], e.time, e.pitch))
            # A direct constructor beats ``dataclasses.replace`` by ~3x, and a
            # dense score re-times tens of thousands of events here.
            out.extend(KeyEvent(anchor, e.action, e.physical_key,
                                e.display_char, e.pitch, e.shift)
                       for e in cluster)
        i = j
    return out


def _attach_shift(key_events: list[KeyEvent]) -> list[KeyEvent]:
    """Insert Shift transitions so every key event has its required modifier.

    The previous implementation inferred Shift transitions from note times;
    that cannot survive 4-phase clustering (a white release and a black release
    in the same cluster need Shift up *and* down). Each :class:`KeyEvent`
    already carries its ``shift`` flag, so this walks the ordered events and
    toggles Shift immediately before the event that needs it. The injector does
    the same check defensively, but keeping the event stream self-consistent is
    what :func:`validate_macro` and the exported macro consume.
    """
    if not key_events:
        return []

    out: list[KeyEvent] = []
    shift = False
    for ev in key_events:
        want = bool(ev.shift)
        if want != shift:
            out.append(KeyEvent(
                ev.time, "shift_down" if want else "shift_up",
                SHIFT_KEY, "", -1, want,
            ))
            shift = want
        out.append(ev)
    if shift:
        out.append(KeyEvent(
            out[-1].time + 0.001, "shift_up", SHIFT_KEY, "", -1, False
        ))
    return out


def _hold_end(note) -> float:
    """Note-off time, never sooner than ``_MIN_HOLD`` after the note-on."""
    return max(note.end, note.start + _MIN_HOLD)


def _retrigger_gap(spans):
    """Guarantee a release gap before a key is pressed again.

    ``spans`` is ``[(note, pk, start, end), ...]``. For each physical key, a
    press landing closer than ``_RETRIGGER`` to the previous release is pulled
    clear - by releasing the earlier note a touch sooner when its hold allows,
    otherwise by nudging the later press past the gap (never past the following
    note, so no new overlap is introduced). Overlapping notes are left alone:
    they are genuine collisions for :mod:`conflicts` to resolve, and the
    validator must still see them.

    A note is never shortened below ``_MIN_HOLD`` (a key must stay pressed long
    enough to register). When the requested gap would be exactly the whole
    length of a short note, a sliver of silence is enough instead - the note
    keeps its length and the release still differs from the press - so a held
    note is only trimmed when its next attack is genuinely imminent.
    """
    by_key: dict[str, list] = {}
    for note, pk, start, end in spans:
        by_key.setdefault(pk.physical_key, []).append([note, pk, start, end])

    out: list = []
    for group in by_key.values():
        group.sort(key=lambda s: s[2])
        for i in range(1, len(group)):
            prev, cur = group[i - 1], group[i]
            if cur[2] < prev[3] - 1e-9:
                continue  # overlapping -> leave for conflict resolution
            deficit = _RETRIGGER - (cur[2] - prev[3])
            if deficit <= 1e-9:
                continue
            if (prev[3] - deficit) - prev[2] >= _MIN_HOLD - 1e-9:
                prev[3] -= deficit                      # release sooner
                continue
            if prev[3] - prev[2] > _SLIVER_GAP + 1e-9:
                # A short note: keep its whole length, take only a sliver.
                prev[3] = prev[2] + _SLIVER_GAP
                continue
            nxt = group[i + 1] if i + 1 < len(group) else None
            room = float("inf") if nxt is None else nxt[2] - _RETRIGGER - cur[3]
            shift = min(deficit, room)
            if shift > 1e-9:                            # else: no room, leave
                cur[2] += shift
                cur[3] += shift
        out.extend((note, pk, start, end) for note, pk, start, end in group)
    return out


def cap_chord_burst(notes: list, limit: int = MAX_SIMULTANEOUS_KEYS) -> list:
    """Drop the muddy middle of any attack wider than ``limit`` keys.

    A dense virtuoso climax can put a dozen detected notes on one onset. Roblox
    loses part of such a burst, so the same voice-aware selection the
    arrangement uses is applied here as a final guarantee: melody and bass are
    kept, and the loudest/confident notes fill the remaining slots.
    """
    if limit <= 0 or len(notes) <= limit:
        return list(notes)
    ordered = sorted(notes, key=lambda n: (n.start, n.pitch))
    out: list = []
    i = 0
    while i < len(ordered):
        anchor = ordered[i].start
        j = i + 1
        while (j < len(ordered)
               and ordered[j].start - anchor <= CHORD_BURST_WINDOW):
            j += 1
        cluster = ordered[i:j]
        if len(cluster) > limit:
            cluster = simplify.select_cluster(cluster, limit)
        out.extend(cluster)
        i = j
    return sorted(out, key=lambda n: (n.start, n.pitch))


def build_events(score: Score, *, check_range: bool = True,
                 max_chord: int = MAX_SIMULTANEOUS_KEYS) -> list[KeyEvent]:
    """Return the ordered, Shift-aware key-event stream for ``score``.

    Notes outside the playable range are ignored (callers should range-fit
    first); set ``check_range=False`` to emit them anyway. ``max_chord`` caps
    how many keys may be pressed on one attack, so a burst never overflows the
    game's per-frame input buffer.
    """
    notes = cap_chord_burst(list(score.notes), max_chord)
    white_pairs: list = []
    black_pairs: list = []
    for n in notes:
        pk = keymap.pitch_to_key(n.pitch)
        if pk is None:
            if check_range:
                continue
            raise ValueError(f"pitch {n.pitch} is not on the Advanced keyboard")
        if n.duration < 0:
            continue  # corrupt note; a zero-length note is still a strike
        (black_pairs if pk.black else white_pairs).append((n, pk))

    # Blacks need a release gap between repeats just as much as whites do.
    # Whites and blacks no longer have to be nudged apart in time: the strict
    # 4-phase cluster order inserts the Shift up/down between the black and
    # white phases, so a black+white chord still lands as one crisp attack.
    black_spans = _retrigger_gap(
        [(n, pk, n.start, _hold_end(n)) for n, pk in black_pairs]
    )
    white_spans = _retrigger_gap(
        [(n, pk, n.start, _hold_end(n)) for n, pk in white_pairs]
    )
    whites = white_spans

    key_events: list[KeyEvent] = []
    for n, pk, start, end in whites:
        key_events.append(KeyEvent(start, "down", pk.physical_key, pk.display_char, n.pitch, False))
        key_events.append(KeyEvent(end, "up", pk.physical_key, pk.display_char, n.pitch, False))
    for n, pk, start, end in black_spans:
        key_events.append(KeyEvent(start, "down", pk.physical_key, pk.display_char, n.pitch, True))
        key_events.append(KeyEvent(end, "up", pk.physical_key, pk.display_char, n.pitch, True))

    # Enforce strict 4-phase order inside every ~4 ms cluster, then bracket
    # each phase with the Shift state it requires. The result is already in
    # execution order (the playback engine stable-sorts equal times).
    ordered = order_key_events(key_events)
    return _attach_shift(ordered)


def validate_macro(events: list[KeyEvent]) -> list[str]:
    """Return a list of rule violations (empty list == valid).

    Rules enforced:
      1. Shift is down across both key-down and key-up of every black key.
      2. Shift is up whenever any white key is pressed or released.
      3. Within a ~2 ms window the key events are ordered
         white-releases -> black-releases -> black-presses -> white-presses.
         (Shift transitions are covered by rules 1 and 2 and are exempt here.)
    """
    violations: list[str] = []
    shift = False
    open_keys: dict[str, int] = {}

    for ev in events:
        if ev.action == "shift_down":
            shift = True
        elif ev.action == "shift_up":
            shift = False
        elif ev.action in ("down", "up"):
            name = keymap.midi_note_name(ev.pitch)
            if ev.shift and not shift:
                violations.append(
                    f"{ev.action} of black key '{ev.display_char}' ({name}) at "
                    f"{ev.time:.4f}s while Shift is up"
                )
            elif not ev.shift and shift:
                violations.append(
                    f"{ev.action} of white key '{ev.display_char}' ({name}) at "
                    f"{ev.time:.4f}s while Shift is down"
                )
            # A physical key can only sound one note at a time. This is what
            # makes C5 and C#5 (which share 's') unplayable when they overlap,
            # even though the Shift states themselves can be sequenced.
            if ev.action == "down":
                held = open_keys.get(ev.physical_key)
                if held is not None:
                    held_name = keymap.midi_note_name(held)
                    violations.append(
                        f"key '{ev.display_char}' ({name}) pressed at "
                        f"{ev.time:.4f}s while {held_name} is still held"
                    )
                open_keys[ev.physical_key] = ev.pitch
            else:
                open_keys.pop(ev.physical_key, None)

    if shift:
        violations.append("Shift is still held at the end of the macro")

    for a, b in zip(events, events[1:]):
        if a.is_shift or b.is_shift:
            continue
        if abs(b.time - a.time) <= WINDOW and _rank(b) < _rank(a):
            violations.append(
                f"chord ordering violated near {b.time:.4f}s: "
                f"{a.action} '{a.display_char}' should follow {b.action} '{b.display_char}'"
            )

    return violations


def is_valid(events: list[KeyEvent]) -> bool:
    return not validate_macro(events)


def span_map(events: list[KeyEvent]) -> dict[str, list[list[float]]]:
    """Group key holds into ``{display_char: [[start, end], ...]}``."""
    open_at: dict[str, float] = {}
    spans: dict[str, list[list[float]]] = {}
    for ev in sort_events([e for e in events if not e.is_shift]):
        char = ev.display_char
        if ev.action == "down":
            open_at[char] = ev.time
        elif ev.action == "up" and char in open_at:
            spans.setdefault(char, []).append([open_at.pop(char), ev.time])
    for char, start in open_at.items():
        spans.setdefault(char, []).append([start, start])
    return spans
