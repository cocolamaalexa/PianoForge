"""Emit the export bundle: ``<song>.py`` (standalone pynput runner),
``<song>.sh``, ``<song>_CHEATSHEET.txt`` and optional ``.json`` /
``_events.txt``. Export is refused while ``validate_macro`` reports
violations.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import choreography, keymap, schedule
from .choreography import KeyEvent
from .models import Score

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_name(name: str) -> str:
    cleaned = _SAFE.sub("_", name.strip()).strip("_")
    return cleaned or "song"


def build_spans(events: list[KeyEvent]) -> dict[str, list[list[float]]]:
    """Exact on-screen hold spans (seconds), keyed by display char.

    Derived from the choreographed event stream rather than raw note times, so
    the readable ``SPANS`` table matches what actually plays - including every
    note and the small timing nudges the Shift choreography applies.
    """
    raw = choreography.span_map(events)
    return {
        char: [[round(s, 4), round(e, 4)] for s, e in spans]
        for char, spans in raw.items()
    }


def _events_literal(events: list[KeyEvent]) -> str:
    lines = []
    for ev in events:
        lines.append(f"    [{ev.time:.4f}, {ev.action!r}, {ev.physical_key!r}],")
    return "\n".join(lines)


def _vk_table_literal() -> str:
    """The US ANSI virtual key codes, embedded so the macro stays standalone."""
    return json.dumps(keymap.CHAR_TO_VKCODE, ensure_ascii=False, sort_keys=True)


def render_python(score: Score, events: list[KeyEvent], *, name: str = "song") -> str:
    """A fully standalone ``.py`` macro: only needs PyObjC (or pynput)."""
    spans = build_spans(events)
    return f'''#!/usr/bin/env python3
"""PianoForge macro -- {score.title}

Generated automatically. This file is standalone: on macOS install the single
dependency with ``pip install pyobjc-framework-Quartz`` (or run the companion
.sh). Playback targets the JJS "Advanced" piano (C2..C7).
"""

import time

TITLE = {score.title!r}
BPM = {score.bpm:.3f}
DURATION = {score.duration:.4f}

# key char -> list of [start, end] seconds (readable, not used at runtime)
SPANS = {json.dumps(spans, ensure_ascii=False)}

# US ANSI virtual key codes for the characters this macro types.
VK = {_vk_table_literal()}
SHIFT_VK = {keymap.SHIFT_VKCODE}

# ordered playback: [time_seconds, action, physical_key]
# action is one of 'down', 'up', 'shift_down', 'shift_up'
EVENTS = [
{_events_literal(events)}
]


def _quartz():
    """Return the Quartz module, or None if PyObjC is not installed."""
    try:
        import Quartz
    except ImportError:
        return None
    return Quartz


def _post_quartz(quartz, vk, char, down, shift):
    import ctypes

    event = quartz.CGEventCreateKeyboardEvent(None, vk, down)
    quartz.CGEventSetFlags(
        event, quartz.kCGEventFlagMaskShift if shift else 0)
    if char:
        buf = (ctypes.c_uint16 * len(char))(*[ord(c) for c in char])
        quartz.CGEventKeyboardSetUnicodeString(event, len(char), buf)
    quartz.CGEventPost(quartz.kCGHIDEventTap, event)


def _post_pynput(key, down, is_shift):
    from pynput.keyboard import Key

    controller = _post_pynput.controller
    if is_shift:
        if down:
            controller.press(Key.shift)
        else:
            controller.release(Key.shift)
    elif down:
        controller.press(key)
    else:
        controller.release(key)


_post_pynput.controller = None


def dump():
    for t, action, key in EVENTS:
        print(f"{{t:8.4f}}  {{action:<10}} {{key}}")


def play(speed=1.0, loop=False):
    speed = speed or 1.0
    quartz = _quartz()
    if quartz is None:
        try:
            from pynput.keyboard import Controller
        except ImportError as exc:
            raise SystemExit(
                "This macro needs pyobjc-framework-Quartz "
                "(pip install pyobjc-framework-Quartz) or pynput"
            ) from exc
        _post_pynput.controller = Controller()
    else:
        _post_pynput.controller = None

    shift_held = False
    try:
        while True:
            previous = 0.0
            for t, action, key in EVENTS:
                delay = (t - previous) / speed
                previous = t
                if delay > 0:
                    time.sleep(delay)
                if quartz is not None:
                    if action == "shift_down":
                        _post_quartz(quartz, SHIFT_VK, "", True, True)
                        shift_held = True
                    elif action == "shift_up":
                        _post_quartz(quartz, SHIFT_VK, "", False, False)
                        shift_held = False
                    else:
                        vk = VK.get(key)
                        if vk is None:
                            continue
                        char = key.upper() if shift_held else key
                        _post_quartz(quartz, vk, char,
                                     action == "down", shift_held)
                else:
                    if action == "shift_down":
                        _post_pynput("shift", True, True)
                        shift_held = True
                    elif action == "shift_up":
                        _post_pynput("shift", False, True)
                        shift_held = False
                    else:
                        _post_pynput(key, action == "down", False)
            tail = (DURATION - previous) / speed
            if tail > 0:
                time.sleep(tail)
            if not loop:
                break
    except KeyboardInterrupt:
        pass
    finally:
        if quartz is not None:
            _post_quartz(quartz, SHIFT_VK, "", False, False)
        elif _post_pynput.controller is not None:
            try:
                from pynput.keyboard import Key
                _post_pynput.controller.release(Key.shift)
            except Exception:
                pass


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="PianoForge macro runner")
    parser.add_argument("--speed", type=float, default=1.0, help="0.5 - 1.5")
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--dump", action="store_true", help="print events and exit")
    args = parser.parse_args()

    if args.dump:
        dump()
    else:
        print(f"Playing '{{TITLE}}' in 3 seconds -- focus the game window...")
        time.sleep(3)
        play(speed=args.speed, loop=args.loop)
    '''


def render_shell(name: str) -> str:
    return f'''#!/usr/bin/env bash
# PianoForge launcher -- installs the key-posting dependency if missing, then
# runs the macro.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
PY="${{PYTHON:-python3}}"

if ! "$PY" -c "import Quartz" >/dev/null 2>&1; then
  if ! "$PY" -c "import pynput" >/dev/null 2>&1; then
    echo "Installing pyobjc-framework-Quartz..."
    "$PY" -m pip install --quiet --user pyobjc-framework-Quartz || true
  fi
fi

exec "$PY" "$DIR/{name}.py" "$@"
'''


def _fmt_time(t: float) -> str:
    minutes = int(t // 60)
    seconds = t - minutes * 60
    return f"{minutes:02d}:{seconds:05.2f}"


def _key_label(score: Score) -> str:
    sharps, flats = score.key_signature
    if sharps:
        return f"{sharps} sharp(s)"
    if flats:
        return f"{flats} flat(s)"
    return "C / none"


def render_cheatsheet(score: Score, events: list[KeyEvent]) -> str:
    lines = [
        f"PianoForge cheatsheet -- {score.title}",
        f"key: {_key_label(score)}   "
        f"bpm: {score.bpm:.1f}   time: {score.time_signature[0]}/{score.time_signature[1]}",
        f"Range: {keymap.midi_note_name(keymap.MIN_PITCH)} -> "
        f"{keymap.midi_note_name(keymap.MAX_PITCH)} (JJS Advanced)",
        "",
        f"{'BAR.BEAT':>10}  {'TIME':>8}  {'KEY':>4}  {'SHIFT':>5}  NOTE",
        "-" * 44,
    ]
    notes = sorted(score.notes, key=lambda n: (n.start, n.pitch))
    for n in notes:
        pk = keymap.pitch_to_key(n.pitch)
        if pk is None:
            continue
        bar, beat = schedule.bar_beat(score, n.start)
        lines.append(
            f"{bar:>4}.{beat:<4.2f}  {_fmt_time(n.start):>8}  {pk.display_char:>4}  "
            f"{('yes' if pk.shift else '-'):>5}  {pk.name}"
        )
    lines.append("")
    lines.append(f"Total events: {len([e for e in events if e.action in ('down', 'up')])}")
    return "\n".join(lines) + "\n"


def render_json(score: Score, events: list[KeyEvent]) -> str:
    payload = {
        "score": score.to_dict(),
        "spans": build_spans(events),
        "events": [
            {"time": round(e.time, 5), "action": e.action, "key": e.physical_key,
             "char": e.display_char, "pitch": e.pitch}
            for e in events
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def render_events_txt(events: list[KeyEvent]) -> str:
    lines = []
    for ev in events:
        lines.append(f"{ev.time:8.4f}\t{ev.action:<10}\t{ev.physical_key}")
    return "\n".join(lines) + "\n"


def write_exports(
    score: Score,
    events: list[KeyEvent],
    out_dir: str | os.PathLike,
    *,
    name: str | None = None,
    write_json: bool = False,
    write_events_txt: bool = False,
    force: bool = False,
) -> list[Path]:
    """Write the export bundle and return the list of created paths."""
    violations = choreography.validate_macro(events)
    if violations and not force:
        joined = "\n  - ".join(violations[:10])
        raise ValueError(
            "refusing to export: choreography validation failed:\n  - " + joined
        )

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = safe_name(name or score.title or "song")

    written: list[Path] = []
    py_path = out / f"{stem}.py"
    py_path.write_text(render_python(score, events, name=stem), encoding="utf-8")
    written.append(py_path)

    sh_path = out / f"{stem}.sh"
    sh_path.write_text(render_shell(stem), encoding="utf-8")
    sh_path.chmod(0o755)
    written.append(sh_path)

    cheat = out / f"{stem}_CHEATSHEET.txt"
    cheat.write_text(render_cheatsheet(score, events), encoding="utf-8")
    written.append(cheat)

    if write_json:
        js = out / f"{stem}.json"
        js.write_text(render_json(score, events), encoding="utf-8")
        written.append(js)

    if write_events_txt:
        ev = out / f"{stem}_events.txt"
        ev.write_text(render_events_txt(events), encoding="utf-8")
        written.append(ev)

    return written


def export_from_score(
    score: Score,
    out_dir: str | os.PathLike,
    *,
    name: str | None = None,
    write_json: bool = False,
    write_events_txt: bool = False,
    force: bool = False,
) -> list[Path]:
    """Build events from a (range-fitted) score, validate, and write exports."""
    from . import range_fit

    fitted = range_fit.fit_to_profile(score)
    events = choreography.build_events(fitted.score)
    return write_exports(
        fitted.score, events, out_dir,
        name=name, write_json=write_json,
        write_events_txt=write_events_txt, force=force,
    )
