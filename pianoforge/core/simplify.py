"""Note thinning: drop redundant notes so a dense piece plays cleanly.

Audio transcription (and, less often, a busy arrangement) can produce far more
notes than a hand can meaningfully play: the same pitch detected in two
near-identical fragments, and - in loud, dense passages - a pile-up of distinct
pitches all starting at the same instant that reads as mud rather than music.

:func:`simplify_notes` removes the genuinely *redundant* notes and optionally
caps how many distinct pitches may start together. It never merges a re-struck
note (a real repeat starts later than ``dedupe_window``), so it stays faithful
to the source while cutting the clutter. Pure Python: the input list is never
mutated and a fresh list is returned.

**Note lengths are never shortened except to make room for the next attack of
the exact same pitch.** A sustained note keeps its full musical duration: a
black key played elsewhere on the keyboard, or a different voice entering, is
no reason to release a held note early.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .models import Note

_EPS = 1e-9

#: Two same-pitch notes starting closer than this are the *same* attack. A real
#: repeat is always further apart (the game samples the keyboard ~per frame),
#: so this can never swallow a legato repeat.
DEDUPE_WINDOW = 0.004

#: How close two onsets must be to count as one chord when capping polyphony.
CLUSTER_WINDOW = 0.020

#: A *repeated pitch* (an alternative voicing of the same key, e.g. C4+C8) is
#: only cut when it overhangs the next attack of that key by more than this.
#: A short overlap trends to a few tens of milliseconds, while an over-extended
#: detector duration runs into hundreds of milliseconds.
REPITCH_OVERLAP = 0.06

#: Silence kept before the next attack of the same pitch when a repeated pitch
#: is cut short (so the two attacks stay distinct in the game).
REPITCH_GAP = 0.025

#: Ghost notes: quieter than this fraction of the loudest note in their own
#: onset cluster, and no longer than this. Both conditions must hold.
GHOST_VELOCITY_RATIO = 0.35
GHOST_MAX_DURATION = 0.08

#: How close two onsets must be to count as the same cluster when looking for
#: ghost notes.
GHOST_WINDOW = 0.05

#: Harmonic ghost suppression: a very quiet, ultra-short note an octave, 12th
#: or two octaves (15th) above a louder note is usually a detector harmonic, not
#: a second hand. Pitches here are semitone intervals above the fundamental.
#: 28/31/36 catch the rarer double-octave-plus-third partials of a very loud
#: bass note.
#:
#: The thresholds are deliberately conservative: only a partial below **0.35x**
#: the fundamental's velocity *and* shorter than **90 ms** is removed. A real
#: melody note or an intentional octave doubling is normally louder or
#: sustained, so it survives. A previous, more aggressive cut (0.5x / 120 ms)
#: stripped those real voices and made full arrangements sound thin.
HARMONIC_INTERVALS = (12, 19, 24, 28, 31, 36)
HARMONIC_RATIO = 0.35
HARMONIC_MAX_DURATION = 0.09

#: Minimum silence inserted before a same-pitch re-strike. Roblox samples the
#: keyboard about once per frame, so a release and re-press at the same instant
#: collapses into one held note and the repeat is lost. ~30 ms is short enough
#: to be inaudible in a fast run but comfortably longer than a frame.
RESTRIKE_GAP = 0.030

#: A note is never shortened below this just to make room for a re-strike, so a
#: very fast repeat cannot be turned into a zero-length blip.
MIN_RESTRIKE_HOLD = 0.020


@dataclass(frozen=True)
class DensityProfile:
    """How aggressively a transcription is thinned before playback.

    The presets trade clutter for richness. ``sparse`` suits chaotic/noisy
    YouTube captures (a tight melody-and-bass cap plus stronger ghost cuts),
    ``balanced`` is a natural two-hand arrangement, and ``full`` keeps almost
    every transcribed note for dense piano solos.
    """

    label: str
    max_polyphony: int
    remove_ghosts: bool
    ghost_velocity_ratio: float
    ghost_max_duration: float
    suppress_harmonics: bool
    harmonic_ratio: float
    harmonic_max_duration: float


#: One-click note-thinning bundles. ``balanced`` mirrors the module defaults;
#: the other two only move the pruning controls, never the re-strike gap.
DENSITY_PROFILES: dict[str, DensityProfile] = {
    "sparse": DensityProfile(
        label="Sparse / Clean",
        max_polyphony=4,
        remove_ghosts=True,
        ghost_velocity_ratio=0.50,
        ghost_max_duration=0.10,
        suppress_harmonics=True,
        harmonic_ratio=0.50,
        harmonic_max_duration=0.12,
    ),
    "balanced": DensityProfile(
        label="Balanced",
        max_polyphony=12,
        remove_ghosts=True,
        ghost_velocity_ratio=GHOST_VELOCITY_RATIO,
        ghost_max_duration=GHOST_MAX_DURATION,
        suppress_harmonics=True,
        harmonic_ratio=HARMONIC_RATIO,
        harmonic_max_duration=HARMONIC_MAX_DURATION,
    ),
    "full": DensityProfile(
        label="Full / Rich",
        max_polyphony=24,
        remove_ghosts=True,
        ghost_velocity_ratio=0.18,
        ghost_max_duration=0.05,
        suppress_harmonics=False,
        harmonic_ratio=0.25,
        harmonic_max_duration=0.07,
    ),
}

#: Preset ids in presentation order (sparsest first).
DENSITY_PRESET_ORDER = ("sparse", "balanced", "full")

#: The preset used when a song is first imported.
DEFAULT_DENSITY = "balanced"


def density_profile(preset: str) -> DensityProfile:
    """Return the profile for ``preset``, falling back to balanced."""
    return DENSITY_PROFILES.get(preset, DENSITY_PROFILES[DEFAULT_DENSITY])


def _prominence(note: Note) -> tuple[float, float]:
    """Rank a note for keeping: loud + confident first, then longer."""
    return (note.velocity * note.confidence, note.duration)


def select_cluster(cluster: list[Note], limit: int) -> list[Note]:
    """Keep at most ``limit`` notes from one onset cluster, voice-first.

    The cap is voice-aware: the **melody** (highest pitch) and the **bass**
    (lowest pitch) are always protected, because they are what makes a thinned
    passage still recognisable. With a limit of two those are the only notes
    kept. Further slots go to the most prominent notes (loud + confident, then
    long) and, when two candidates are equally prominent, to the one nearer an
    outer voice - so the muddy middle register is what gets dropped. A limit
    of one cannot protect two voices, so the most prominent note wins.
    """
    if len(cluster) <= limit:
        return list(cluster)
    if limit <= 1:
        return [max(cluster, key=_prominence)]
    ordered = sorted(cluster, key=lambda n: n.pitch)
    low, high = ordered[0].pitch, ordered[-1].pitch
    # Always protect the outer voices, then fill with the strongest inner ones.
    keep_ids = {id(ordered[0]), id(ordered[-1])}
    chosen = [n for n in cluster if id(n) in keep_ids]
    chosen_ids = {id(n) for n in chosen}

    def rank(note: Note) -> tuple:
        edge = min(note.pitch - low, high - note.pitch)
        velocity, duration = _prominence(note)
        return (velocity, -edge, duration)

    rest = sorted((n for n in cluster if id(n) not in chosen_ids),
                  key=rank, reverse=True)
    chosen.extend(rest[: limit - len(chosen)])
    return chosen


#: Backwards-compatible private alias (the module and its tests used it).
_select_cluster = select_cluster


def _cap_polyphony(notes: list[Note], limit: int, window: float) -> list[Note]:
    """Keep only the ``limit`` most prominent notes per onset cluster."""
    ordered = sorted(notes, key=lambda n: n.start)
    kept: list[Note] = []
    i = 0
    while i < len(ordered):
        anchor = ordered[i].start
        j = i
        while j < len(ordered) and ordered[j].start - anchor <= window:
            j += 1
        kept.extend(_select_cluster(ordered[i:j], limit))
        i = j
    return kept


def trim_sustains(
    notes: list[Note],
    *,
    overlap: float = REPITCH_OVERLAP,
    gap: float = REPITCH_GAP,
) -> list[Note]:
    """Stop a note running past the next attack of *its own pitch*.

    This used to cap every note to 90 % of the gap to the next onset anywhere
    in the score, which is why exported macros played as 46-50 ms staccato
    blips: a held 1.2 s melody note followed by an unrelated bass note 60 ms
    later lost over a second of its length.

    A note is now only shortened when the **same pitch** is struck again while
    it is still sounding (an overlapping re-strike or a duplicate voicing of
    one key), and only when it overhangs that attack by more than
    ``overlap`` seconds. It then releases ``gap`` seconds before the new
    attack. Notes of other pitches, and notes nobody re-strikes, keep their
    full duration.
    """
    if not notes:
        return []
    out = sorted(notes, key=lambda n: (n.start, n.pitch))
    following: dict[int, int] = {}
    for index in range(len(out) - 1, -1, -1):
        note = out[index]
        next_index = following.get(note.pitch)
        if next_index is not None:
            next_start = out[next_index].start
            if note.end - next_start > overlap:
                duration = next_start - gap - note.start
                if duration > 0 and duration < note.duration:
                    out[index] = replace(note, duration=duration)
        following[note.pitch] = index
    return out


def enforce_restrike_gap(
    notes: list[Note],
    *,
    gap: float = RESTRIKE_GAP,
    min_hold: float = MIN_RESTRIKE_HOLD,
) -> list[Note]:
    """Guarantee a release gap before every same-pitch re-strike.

    Roblox (and any sampler that polls the keyboard once per frame) cannot see
    a key released and pressed again at the same instant: the repeat collapses
    into one long held note. Transcription also over-extends note ends, so a
    fast repeated melody note arrives as two overlapping spans.

    For each pair of consecutive same-pitch notes, the earlier note is shortened
    so it ends ``gap`` seconds before the next attack. Only an *overhanging*
    sustain is trimmed - a note that already ends before the next attack keeps
    its exact length. Notes are never lengthened and never shortened below
    ``min_hold``. Different pitches are left alone: a chord or a legato line
    is not a re-strike.
    """
    if not notes or gap <= 0:
        return list(notes)

    by_pitch: dict[int, list[Note]] = {}
    for note in notes:
        by_pitch.setdefault(note.pitch, []).append(note)

    shortened: dict[int, Note] = {}
    for group in by_pitch.values():
        group.sort(key=lambda n: n.start)
        for current, following in zip(group, group[1:]):
            latest_end = following.start - gap
            if current.end <= latest_end + _EPS:
                continue  # already released in time: keep the full note
            new_duration = latest_end - current.start
            if new_duration < min_hold:
                # The pair is too close to fix by trimming alone. Leave it for
                # the choreography retrigger pass rather than destroying a note.
                continue
            if new_duration < current.duration:
                shortened[id(current)] = replace(current, duration=new_duration)

    if not shortened:
        return list(notes)
    return sorted((shortened.get(id(n), n) for n in notes),
                  key=lambda n: (n.start, n.pitch))


def _drop_harmonic_ghosts(
    cluster: list[Note],
    *,
    ratio: float,
    max_duration: float,
    intervals: tuple[int, ...] = HARMONIC_INTERVALS,
) -> list[Note]:
    """Remove quiet, short harmonics of louder chord tones.

    Basic Pitch often reports an octave (or 12th / double-octave) above a
    strong note as its own event. In a chord attack those phantom voices read
    as a wrong extra key. A real octave doubling is usually comparably loud or
    sustained, so the quiet-and-short condition keeps it.
    """
    by_pitch: dict[int, list[Note]] = {}
    for note in cluster:
        by_pitch.setdefault(note.pitch, []).append(note)
    loudest = max(cluster, key=lambda n: n.velocity)

    survivors: list[Note] = []
    for note in cluster:
        if note is loudest:
            survivors.append(note)
            continue
        ghost = False
        for interval in intervals:
            lowers = by_pitch.get(note.pitch - interval)
            if not lowers:
                continue
            lower = max(lowers, key=lambda n: n.velocity)
            if (note.velocity < lower.velocity * ratio
                    and note.duration <= max_duration):
                ghost = True
                break
        if not ghost:
            survivors.append(note)
    # Never empty a cluster: keep at least its loudest note.
    return survivors or [loudest]


def _suppress_overlapping_harmonics(
    notes: list[Note],
    *,
    ratio: float,
    max_duration: float,
    intervals: tuple[int, ...] = HARMONIC_INTERVALS,
) -> list[Note]:
    """Remove quiet, short harmonics of a louder note that is still ringing.

    A loud bass note or piano fundamental keeps exciting its octave, 12th and
    double-octave partials for as long as it sounds. Basic Pitch can report one
    of those partials as a *separate* note a few frames after the fundamental
    started, so it never lands in the fundamental's 50 ms onset cluster and the
    chord-attack harmonic pass misses it. This pass looks at overlapping notes
    instead of just simultaneous onsets.

    Only quiet-and-short notes are removed, so a real octave doubling (which is
    comparably loud or sustained) survives.
    """
    if len(notes) <= 1:
        return list(notes)

    ordered = sorted(notes, key=lambda n: (n.start, n.pitch))
    removed: set[int] = set()
    for note in ordered:
        if note.duration > max_duration:
            continue
        for lower in ordered:
            if lower is note or lower.pitch >= note.pitch:
                continue
            if note.pitch - lower.pitch not in intervals:
                continue
            if note.velocity >= lower.velocity * ratio:
                continue
            # Overlap, allowing a small detector lag either way.
            if (lower.start < note.end + 0.05
                    and note.start < lower.end + 0.05):
                removed.add(id(note))
                break

    if not removed:
        return list(notes)
    survivors = [n for n in notes if id(n) not in removed]
    # Never let a pathological detector tail empty the score.
    return survivors or [max(notes, key=lambda n: (n.velocity, n.duration))]


def remove_ghosts(
    notes: list[Note],
    *,
    velocity_ratio: float = GHOST_VELOCITY_RATIO,
    max_duration: float = GHOST_MAX_DURATION,
    window: float = GHOST_WINDOW,
    suppress_harmonics: bool = True,
    harmonic_ratio: float = HARMONIC_RATIO,
    harmonic_max_duration: float = HARMONIC_MAX_DURATION,
    harmonic_intervals: tuple[int, ...] = HARMONIC_INTERVALS,
) -> list[Note]:
    """Drop quiet, short notes that sit inside a dense onset cluster.

    A transcription of a loud passage picks up low-level blips: notes far
    quieter than the notes around them and over before they can be heard.
    Nothing about such a note is individually wrong - it has a real pitch and
    a real duration - but a handful of them turn a clean passage into mud,
    and they are the first thing a listener blames on the transcription.

    A note is only removed when it is *both* quiet relative to the loudest
    note in its own cluster *and* short, so a genuinely soft but sustained
    note survives. Two further passes look at harmonics: ``suppress_harmonics``
    removes octave/12th/15th partials of a louder chord tone *and* of a louder
    note that is still ringing (a bass fundamental) - but only when the partial
    is very quiet (< :data:`HARMONIC_RATIO` of the fundamental) *and* ultra-short
    (<= :data:`HARMONIC_MAX_DURATION`), so a real melody note or octave doubling
    is kept. The loudest note of a cluster is never removed. A cluster of one is
    untouched.
    """
    if not notes:
        return []

    ordered = sorted(notes, key=lambda n: (n.start, n.pitch))
    clusters: list[list[Note]] = []
    for note in ordered:
        if clusters and note.start - clusters[-1][0].start <= window:
            clusters[-1].append(note)
        else:
            clusters.append([note])

    keep: list[Note] = []
    for cluster in clusters:
        if len(cluster) == 1:
            keep.append(cluster[0])
            continue
        loudest = max(n.velocity for n in cluster)
        survivors = [
            n for n in cluster
            if not (
                n.velocity < loudest * velocity_ratio
                and n.duration <= max_duration
            )
        ]
        # Never empty a cluster: keep its loudest note as a floor.
        if not survivors:
            survivors = [max(cluster, key=lambda n: n.velocity)]
        if suppress_harmonics and len(survivors) > 1:
            survivors = _drop_harmonic_ghosts(
                survivors,
                ratio=harmonic_ratio,
                max_duration=harmonic_max_duration,
                intervals=harmonic_intervals,
            )
        keep.extend(survivors)

    if suppress_harmonics and len(keep) > 1:
        keep = _suppress_overlapping_harmonics(
            keep,
            ratio=harmonic_ratio,
            max_duration=harmonic_max_duration,
            intervals=harmonic_intervals,
        )

    keep.sort(key=lambda n: (n.start, n.pitch))
    return keep


def simplify_notes(
    notes: list[Note],
    *,
    dedupe_window: float = DEDUPE_WINDOW,
    min_duration: float = 0.0,
    max_polyphony: int = 0,
    cluster_window: float = CLUSTER_WINDOW,
    trim_to_onset: bool = False,
    restrike_gap: float = 0.0,
    min_restrike_hold: float = MIN_RESTRIKE_HOLD,
) -> list[Note]:
    """Return a thinned copy of ``notes``.

    ``dedupe_window`` collapses same-pitch attacks that start within it (keeping
    the more prominent); ``min_duration`` (when > 0) drops micro-fragments;
    ``max_polyphony`` (when > 0) keeps at most that many distinct notes per
    :data:`CLUSTER_WINDOW`-wide onset cluster, always protecting the melody
    (highest) and bass (lowest); ``trim_to_onset`` stops a note running past
    the next attack of its *own pitch* (over-extended detector durations); and
    ``restrike_gap`` (when > 0) guarantees that same-pitch re-strikes have that
    much silence before the next attack (for Roblox's per-frame keyboard scan).
    No other note length is ever changed.
    Order is preserved by start time.
    """
    if not notes:
        return []

    # 1. Collapse near-simultaneous repeats of the same pitch.
    by_pitch = sorted(notes, key=lambda n: (n.pitch, n.start))
    deduped: list[Note] = []
    for note in by_pitch:
        if (deduped and deduped[-1].pitch == note.pitch
                and abs(note.start - deduped[-1].start) <= dedupe_window):
            if _prominence(note) > _prominence(deduped[-1]):
                deduped[-1] = note
            continue
        deduped.append(note)

    # 2. Drop micro-fragments (opt-in).
    if min_duration > 0:
        deduped = [n for n in deduped if n.duration >= min_duration]

    # 3. Cap how many distinct notes sound at once (opt-in).
    if max_polyphony > 0 and len(deduped) > max_polyphony:
        deduped = _cap_polyphony(deduped, max_polyphony, cluster_window)

    # 4. Trim over-extended sustains so a melodic line rings cleanly (opt-in).
    if trim_to_onset:
        deduped = trim_sustains(deduped)

    # 5. Guarantee a clean release before a same-pitch re-strike (Roblox).
    if restrike_gap > 0:
        deduped = enforce_restrike_gap(
            deduped, gap=restrike_gap, min_hold=min_restrike_hold
        )

    deduped.sort(key=lambda n: (n.start, n.pitch))
    return deduped
