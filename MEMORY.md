# PianoForge — memory notes

**What it is:** a macOS PySide6 app that turns a score / audio file / YouTube link into a
**Jujutsu Shenanigans "Advanced" piano macro** — an ordered stream of real keystrokes
(Shift + base key for sharps) that plays the music inside the game.

**Version:** 0.1.0 · **Python:** 3.13 (tests pass on 3.15) · **Stack:** PySide6, pynput, mido, numpy

## Layout

```
PianoForge/
├── main.py                 entry point (macos.ensure_qt_plugins_visible() BEFORE QApplication)
├── PianoForge.spec         PyInstaller bundle (excludes torch/basic_pitch/crepe/pynput)
├── PianoForge.icns         app icon (regenerate with tools/make_icon.py)
├── requirements.txt        core + audio deps; basic-pitch needs CoreML on py3.13
├── conftest.py             puts project root on sys.path for `import pianoforge`
├── pianoforge/
│   ├── core/               100% pure Python — no GUI/OS imports, headless-testable
│   │   ├── models.py       Note, Score (frozen dataclasses + to_dict/from_dict)
│   │   ├── keymap.py       pitch ↔ char ↔ physical key; the JJS Advanced table
│   │   ├── piano_map.py    PianoProfile; ADVANCED = C2..C7 (36..96)
│   │   ├── midi_io.py      MIDI bytes → Score (lazy `mido`)
│   │   ├── musescore.py    MuseScore URL → MIDI bytes (injectable fetch=)
│   │   ├── audio_io.py     YouTube→wav→transcribe→Score (lazy heavy deps)
│   │   ├── analysis.py     Krumhansl-Schmuckler key detection, range report
│   │   ├── range_fit.py    fold / transpose / re-voice into C2..C7 (register-aware)
│   │   ├── simplify.py     note thinning, voice-aware cap, trim sustains, harmonic ghosts
│   │   ├── trim.py         crop a score to [start, end] and shift the head to t=0
│   │   ├── conflicts.py    physical-key collisions + 6 resolution strategies
│   │   ├── choreography.py  notes → KeyEvent stream, chord-burst cap, Shift validator
│   │   ├── schedule.py     TempoMap, quantise, humanise, bar/beat
│   │   ├── engine.py       PlaybackEngine (perf_counter, daemon thread)
│   │   ├── macro.py        export bundle (.py / .sh / CHEATSHEET / .json / events.txt)
│   │   └── library.py      import folders: score.json + original.json + fitted.json + source/, order.json, meta.json
│   ├── app/                PySide6 UI
│   │   ├── main_window.py  transport + library dock + piano roll + tabs + keyboard
│   │   ├── state.py        AppState: the single document, Qt signals
│   │   ├── transport.py    play/stop/loop/speed/metronome + target selector
│   │   ├── piano_roll.py   editable timeline (cached backdrop + notes layers)
│   │   ├── keyboard_widget.py  playable 61-key piano (white-then-black paint order)
│   │   ├── analysis_panel.py / conflict_panel.py / inspector.py / source_panel.py
│   │   ├── setup_check.py  Setup Check dialog (Accessibility + yt-dlp/ffmpeg)
│   │   ├── websites.py     Free MIDI sites + the link list widget
│   │   ├── widgets.py      CollapsibleSection (disclosure for rare diagnostics)
│   │   ├── settings.py     AppSettings + Song Style presets + compact SettingsDialog + settings.json
│   │   └── style.py        one stylesheet; colour tokens substituted, not f-strings
│   └── platform/           OS layer
│       ├── capture.py      PlaybackTarget iface; InternalSynth, RobloxInjector
│       ├── hotkeys.py      global shortcuts via a Quartz CGEventTap
│       └── macos.py        Accessibility check, app-support paths, native glass
├── tests/                  469 tests, all green
└── _diag_*.py, _bench_synth.py   throwaway probes (not part of the package)
```

## The keymap (locked spec)

- Advanced profile spans **C2..C7 = MIDI 36..96**.
- 36 white keys typed directly: `"1234567890qwertyuiopasdfghjklzxcvbnm"` (ascending pitch).
- 25 black keys = **Shift + the physical key of the white note immediately to their left**.
  Display chars: `37→! 39→@ 42→$ 44→% 46→^ 49→* 51→( 54→Q 56→W 58→E 61→T 63→Y
  66→I 68→O 70→P 73→S 75→D 78→G 80→H 82→J 85→L 87→Z 90→C 92→V 94→B`.
- `PitchKey`: `pitch, name, black, display_char, physical_key, shift`.
- A white key and its sharp share one physical key → **overlapping them is unplayable**
  (that's what `conflicts.py` exists for).
- `CHAR_TO_VKCODE` maps every one of those characters to its **US ANSI virtual key code**
  (`SHIFT_VKCODE` = 56). The values were read back from macOS itself, not written by hand.
  Posting a virtual key code directly never touches Carbon — see the crash notes below.

## Pipeline (app order, in `AppState._refit`)

```
import → range_fit → simplify → auto_resolve → humanise → build_events → validate
```

**Note lengths are sacred.** Every stage only ever shortens a note when the
*same pitch* is struck again while it still sounds (plus the 20 ms hold floor).
A black key playing elsewhere on the keyboard, or a different voice entering,
never clips a sustained note. The checklist if notes ever sound like ~50 ms
staccato blips again: `simplify.trim_sustains`, `_merge_frames`,
`conflicts.apply_fix` and `choreography._retrigger_gap`.

1. **range_fit.fit_to_profile** (never mutates the input; every change logged as `FitAction`):
   - optional white-key transpose (**off by default**, audio only) → octave **fold** (below C2; the
     target is capped at one octave above the floor so a deep bass note never
     jumps into the melody) → **body** octave shift (uses the 80th percentile,
     so one stray high note can't drag the whole piece down) → optional
     whole-score transpose (scored on the duration-weighted body register, not
     min/max) → **re-voice** stragglers toward the neighbouring note's register
     (always flagged) → dedupe (most prominent duplicate wins).
2. **simplify.simplify_notes**: remove transcribed ghost blips first, collapse
   same-pitch attacks within 4 ms, drop micro-fragments, cap polyphony (keep
   melody + bass + most prominent), `trim_sustains` (a note only stops at the
   next attack of *its own* pitch), enforce a release gap before same-pitch
   re-strikes. Harmonic
   suppression removes octave/12th/15th partials of a louder chord tone *and*
   of a louder note that is still ringing (e.g. a bass fundamental), but only
   when the partial is very quiet (< 0.35x the fundamental) and ultra-short
   (< 90 ms) - real melody notes and intentional octave doublings survive.
   The polyphony cap and re-strike gap apply to transcribed (audio) material
   only. The cap/threshold bundle comes from the **Song Style** preset or the
   **Fine-Tune** sliders (see below).
3. **conflicts.auto_resolve**: passes of detect→fix until clean (64-pass
   budget). Strategies: `offset_black` (default white fix), `split_white`,
   `merge`, `revoice_white`, `revoice_black`, `manual`. A white key and its
   sharp **hand the physical key over** (black first, then the white in full,
   or vice versa); the white note is never split into pieces around the black
   one. Resolution **never removes a note**: a same-pitch clash is a legato
   re-strike (the earlier note is trimmed to release just before the later
   attack) or the later take is nudged past it, and a white/sharp clash ends
   with one of them releasing early. `apply_fix(..., "merge")` still exists as
   the explicit user-chosen strategy, but `auto_resolve` never picks it.
   **Conflicts that share no note are independent**, so a pass resolves a whole
   batch of them and re-detects once: a fix only moves the two notes it names,
   so nothing else in the batch can observe it. The old loop queued every fix
   and re-swept the vicinity of each one, re-testing thousands of queued
   conflicts per fix - that is the quadratic that used to freeze the window.
   A pass that settles nothing new is a tug of war between two notes that
   really cannot share one key; the loop stops and reports what is left
   (`conflict_count` in the Analysis tab) for manual resolution.
   `_separate_key_strikes` settles same-pitch clashes for the *whole* score in
   one monotone sweep (per pitch, left to right) after each batch, which keeps
   a fix from landing on the previous strike of its own key and bouncing back.
   `Conflict` is frozen (compares/hashes by value).
4. **choreography.build_events** → ordered `KeyEvent`s, then `validate_macro`.

## Importing: MIDI, audio, and drag-and-drop

The Import dialog (`source_panel.IMPORT_FILTER`) and `source_panel.import_path`
accept **`.mid` / `.midi`** alongside the audio formats. A MIDI file goes
straight to `midi_io.parse_midi` and becomes an **exact** `Score`
(`source_kind="midi"`, `confidence=1.0`, `source="midi"`) - no transcription,
no audio-only clean-up. Everything downstream still applies: C2..C7 range fit,
arrangement, choreography and export. `Score.is_transcribed` is
`source_kind == "audio"`, and `AppState._refit` gates `remove_ghosts`, harmonic
pruning, the polyphony cap and the re-strike gap on it, so MIDI keeps every
note it came with while still being folded into the playable range.

Importing (dialog, URL fetch, dropped file) writes both `score.json` and
`original.json` into a new library folder, so MIDI songs reopen exactly and the
normal Save/Export paths work unchanged.

**Drums and backing.** Full band MIDIs are common, so `midi_io.parse_midi`
selects tracks instead of merging everything:

- **Drums are always skipped** - a track counts as percussion when its
  `is_drum` flag is set or when it uses MIDI channel 10 (`DRUM_CHANNEL`).
- **`piano_only=True`** (the `AppSettings.midi_piano_only` default, exposed as
  *Piano / Lead Only* in the Library sidebar and *Piano / Lead Instruments
  Only (Skip Drums && Backing)* in the Import dialog) keeps General MIDI
  pianos (programs `0-7`) and drops bass, strings/ensembles, pads and sound
  effects. When no piano track exists it keeps a lead instead:
  `LEAD_PROGRAMS` = 8-31 (chromatic percussion, organ, guitar) and 56-87
  (brass, reeds, pipes, synth leads).
- **`piano_only=False`** imports every non-drum track, as before.
- Meta-only conductor tracks (tempo / time signature / key) are always merged
  so the timing survives. A file with no notes left raises `ValueError` with
  the "untick Piano / Lead Only" hint instead of producing a silent song.

**Sloppy files import instead of failing.** Free-MIDI downloads are often
broken, and a strict parse lost the whole song. `midi_io` now repairs them:

- **Out-of-range data bytes** (velocity 200, controller 130...) used to raise
  `data byte must be in range 0..127`. `_open_midi_file` passes `clip=True`
  to `mido.MidiFile`; a file that already holds a damaged byte is first
  copied by `_clipped_midi_bytes` (`_clamp_track` walks delta varints, meta
  and sysex payloads and clamps only status-nibble data bytes, so nothing
  gets misaligned) and parsed strictly, which also covers old mido releases.
  The tempo map and note times are untouched; only the bad byte becomes 127.
- **Unreadable tracks.** If mido still raises (`EOFError`, a lost `MTrk`
  header, `running status without last_status`), `_read_midi_file` re-reads
  the chunks one by one (`_intact_tracks`, `_track_from_raw`) and a track it
  cannot finish becomes a `MidiTrack` holding its raw bytes;
  `_iter_salvaged_events` then re-parses those by hand and keeps every event
  read before the damage. Channels/program/drum tests all go through it.
- `tests/test_midi_import.py` covers each path with hand-built SMF bytes.

The same filter runs for MuseScore URL imports (their MIDI is also a full
score). `AppState` keeps the raw MIDI bytes (`midi_source`, also re-read from
`library.source_midi_path` when a song is reopened) so
`set_piano_only()` / `reload_midi()` can re-derive the score without touching
disk, re-save `score.json` + `original.json`, and restore the previous setting
if the filter would leave nothing. The Library checkbox and the Import dialog
checkbox share `AppSettings.midi_piano_only`, which is persisted by
`save_settings`; the dialog syncs the sidebar when it closes.

**Drop anywhere.** `MainWindow.setAcceptDrops(True)` plus `dragEnterEvent` /
`dragMoveEvent` / `dropEvent` call `source_panel.dropped_import_path(urls)` -
the first *local* file whose suffix is in `IMPORT_EXT`; other payloads fall
through to Qt. The dropped path is read in place by
`MainWindow.import_file()` (daemon `_ImportWorker`, same pipeline as the
dialog), so the user's file is never moved. The Library list keeps its own
internal drag reordering - external files dropped over it bubble up to the
window.

## Choreography constants (the fragile part — don't change casually)

| constant | value | why |
|---|---|---|
| `_MIN_HOLD` | 0.020 s | a very short note must still register a press |
| `_MIN_SEP` | 0.004 s | white vs black events can't share an instant (Shift up *and* down) |
| `_RETRIGGER` | 0.020 s | release gap before re-press; the game samples the keyboard per frame, so a 0-gap legato repeat collapses into one held note |
| `MAX_SIMULTANEOUS_KEYS` | 8 | one attack wider than this overflows Roblox's per-frame input buffer; melody + bass are kept |
| `WINDOW` | 0.002 s | chord ordering window |

**Ordering ranks inside a chord window** (lower = earlier):
`white release → black release → shift_up → shift_down → black press → white press`.

**The three validated rules:**
1. Shift is down across both down *and* up of every black key.
2. Shift is up whenever any white key is pressed or released.
3. Within ~2 ms, events follow the rank order above. (Shift events are exempt —
   rules 1 & 2 cover them.)

Shift transitions are placed **mid-way between** consecutive key events, so Shift never
toggles on top of a note and no note's timing is disturbed.

## Gotchas baked into the code (each one is a fix for a real bug)

### Crashes that actually happened (found in ~/Library/Logs/DiagnosticReports)

- **SIGTRAP in Carbon (`EXC_BREAKPOINT`, `islGetInputSourceListWithAdditions`)**
  → the app died the moment playback started. Cause: `pynput.keyboard.Controller()`
  calls `get_unicode_to_keycode_map()`, which resolves a character through
  Carbon's `TISCopyCurrentKeyboardInputSource`; that trips a Carbon assertion
  whenever the current input source cannot be validated. **A SIGTRAP cannot be
  caught from Python.** Fixed by posting through **Quartz** with an explicit
  virtual key code (`capture._CGEventPoster`); Carbon is never consulted.
- **`QThread: Destroyed while thread is still running`** → abort at shutdown.
  Cause: `source_panel._ImportWorker` was a `QThread` and closing the import
  dialog mid-download destroyed it while it ran. Fixed by using a plain daemon
  `threading.Thread` and disconnecting the signals on close.
- `macos.ensure_qt_plugins_visible()` must run **before** `QApplication` — Qt's plugin
  scanner skips files with the macOS `hidden` flag, and some venvs mark everything hidden
  → "Could not find the Qt platform plugin cocoa".
- `main_window._fit_to_screen` measures the **frame**, not the widget: `availableGeometry`
  excludes the menu bar/Dock but the traffic-light title bar sits outside it.
- **Fullscreen sizing:** the windowed mode pins a `maximumSize` to keep the frame
  above the Dock. macOS honours that cap in fullscreen too, which letterboxes the
  screen with black bars. `changeEvent`/`_sync_fullscreen_bounds` therefore lifts
  the cap to `_MAX_WINDOW_SIZE` on entering fullscreen (and `_fit_to_screen`
  refuses to re-apply the cap while fullscreen) and restores the saved windowed
  geometry on exit.
- **Settings is global-only.** The dialog holds exactly two groups - Playback
  and Keybinds / Hotkeys - with a short pointer to the Analysis panel's
  Song Style + Fine-Tune controls. Every audio/transcription/range-fitting
  widget was removed (the fields stay in `AppSettings`/`settings.json`); the
  form still lives in a `QScrollArea` with the OK/Cancel row pinned outside,
  and is ~560×460 so the two groups fit without scrolling.
- **Trim / crop** (`core/trim.py`, Inspector → "Trim / crop song"): start/end
  bounds are clamped, notes are clipped at both edges, everything shifts so the
  new start is `t=0`, and both the imported original and fitted score are
  updated so a re-fit keeps the trim. The library `score.json` is rewritten;
  "Undo trim" restores the in-session pre-trim copy (also persisted).
- **No top-bar "Send to Roblox" button:** the Target dropdown already selects the
  playback target and Play handles the countdown, so the second button was
  redundant. Advanced raw fit/choreography telemetry now lives in a collapsed
  `CollapsibleSection` in the Analysis tab.
- `piano_roll` paints from **two cached `QPixmap` layers** - the row/grid backdrop
  (`_rows`) and backdrop + notes (`_cache`) - and a frame only blits them and draws
  the trim overlay and the playhead. `paintEvent` still narrows the blit to the strip
  the playhead crossed, or nothing repaints visibly.
- **The layers are page-sized, not canvas-sized.** A page is the viewport plus
  `_PAGE = 480` px each side (`_page_span`); a 5-minute song is ~48 000 px wide, so a
  full-width layer would be ~110 MB and one per layer. The page is anchored
  (`_anchor_span`): the margin only re-centres when the viewport actually leaves it,
  otherwise the page slides with every scrolled pixel and is re-rendered forever.
- **Scrolling/playing never re-renders.** `_geometry_key` holds the *page*, never the
  live viewport. Playback scrolls a pixel at a time; the layers are rebuilt only when
  the page, the zoom, the size or the score changes: ~1.9 ms per playhead frame and
  per scroll step on 20 000 notes (was ~18 ms, a full re-render every tick).
- `PianoRollView.scrollContentsBy` (not `valueChanged`) drives `_sync_viewport`: Qt
  scrolls the canvas with a synchronous repaint of its own, so a `valueChanged` handler
  runs *after* a frame has already been painted with the old page.
- `_ordered_index` (start order, onsets, ends, longest note) is kept until the note
  list changes, so scrolling/playing only bisects it; the page slice is cached too.
  Never sort 20 000 notes inside a repaint.
- `Score.duration` is a `max()` over every note: read it once per render, not inside a
  per-line loop (`_render_static` used to call it for every grid line).
- `_cell_cull` skips **only pixel-identical rectangles** (same pitch and same
  start/end pixel): a stack of exact duplicates costs one fill + outline. It never
  touches `Score.notes` (playback/export are unchanged). Notes that merely share an
  onset but differ in length must all be drawn - culling them by a start *bucket*
  dropped their tail and their end outline, which changed the picture.
- `piano_roll.set_position` refuses to move **backwards** except on an explicit reset to 0.
- **Trim markers live in the piano roll.** It is the source of truth
  (`_trim_markers`): only a marker the user *drags* is reported (`trimStartChanged` /
  `trimEndChanged`), a marker set from the trim bar / Inspector is applied with
  `emit=False`, and a song swap announces itself via `apply_pending_trim_reset()`.
  `MainWindow._reset_trim_controls()` writes both controls under a `_from_reset` guard,
  so the three widgets cannot echo each other in a loop. Regression tests:
  `tests/test_piano_roll_cache.py`.
- `piano_roll.set_position` refuses to move **backwards** except on an explicit reset to 0.
- `engine` spins only the final ~0.3 ms before a deadline (bulk sleep, then short sleeps,
  then spin) — tight attacks without burning a core.
- `capture._MixerDevice.bytesAvailable` returns `8192 + …` (~46 ms) — a dense chord costs
  ~half that, so the slack absorbs scheduling jitter and stops the sink underrunning.
- `capture.InternalSynth` renders per-partial decay in **one** `exp` (two-stage decay
  couldn't keep up in realtime); voices carry `elapsed` so decay is continuous across
  block boundaries (a per-block clock clicks).
- `audio_io.download_youtube` records which WAVs existed **before** the run and only
  returns a file this run produced — yt-dlp reuses its work dir and a previous song's
  WAV may still be sitting there.
- `audio_io` `min_note_length` default is 0.045 s, not basic-pitch's 127.7 ms, or fast
  16ths at 180 BPM (~83 ms) get swallowed.
- `musescore` sends browser-like headers + `Referer` (Cloudflare blocks plain requests);
  the public download redirects to a signed S3 URL, so it falls back to scraping the page.
- **`Rush E` used to freeze the window forever** (rainbow ball, never
  finishes) because `conflicts.auto_resolve` merged one duplicate conflict,
  re-detected the whole 19 232-note score, and repeated that thousands of times
  (3 308 distinct duplicate groups, 64 passes were nowhere near enough). The
  resolver now batches independent conflicts and separates same-pitch strikes
  with one monotone sweep; the song resolves in ~1.5 s at import and opens in
  ~190 ms from its cached fitted score, with `auto_resolve` removing **no
  notes**. Its 19 232 -> 16 590 note count comes from the *pre-existing*
  "same pitch within 4 ms is one attack" normalisation in `range_fit._dedupe`
  and `simplify.simplify_notes`, not from conflict resolution.
  `tests/test_rush_e_freeze.py` pins it: a 105 000-note stacked-take score
  opens with every note intact, a reopen reuses the cached fit (no
  `fit_to_profile` call, under 0.5 s), and `build_events` stays fast.
- `library` order is persisted to `order.json`; `rowsMoved` fires mid-move, so saving is
  deferred with `QTimer.singleShot(0, …)`.
- `macro.write_exports` **refuses to export** while `validate_macro` reports violations
  unless `force=True`; the UI asks "Export anyway (may mis-play in game)?".
- `style.py` substitutes colour tokens into the CSS rather than f-strings — the sheet is
  full of literal `{`/`}` braces.
- **Global hotkeys** (`platform/hotkeys.py`) use a Quartz `CGEventTap`, never
  `pynput`. The tap ignores any event stamped with `kCGEventSourceUserData =
  0x50464F52` (and any event whose source PID is ours), so the macro's own
  letters/shifted keys can never re-trigger Play/Stop. The tap is stopped while
  the Settings dialog records a key; in-window `QShortcut`s are a fallback and a
  0.35 s cooldown swallows the duplicate when both fire.
- **The tap callback runs on its own thread - every notification hops to the
  GUI thread before it is emitted.** `_tap_callback` executes inside
  `CFRunLoopRun` on the `PianoForgeHotkeys` daemon thread; pressing F18 there
  while playback was active used to reach Qt from a foreign thread and crash
  the app natively (`EXC_BAD_ACCESS` / `QObject::killTimer` assertions).
  `_emit_hotkey` / `_emit_status` marshal via `QMetaObject.invokeMethod(...,
  Qt.QueuedConnection)` onto the main-thread `GlobalHotkeys` object
  (`_dispatch_triggered` / `_dispatch_status` slots), so `triggered`/`status`
  always emit on the main thread even for plain-callable receivers; the
  window's connections additionally pin `Qt.QueuedConnection`. The same rule
  fixed the engine side: `PlaybackEngine`'s finish callback fires on the
  engine thread and hopped straight to `Transport._engine_finished`
  (`@Slot`, queued) — the old code called `QTimer.stop()` from the engine
  thread, the exact `QObject::killTimer: Timers cannot be stopped from
  another thread` assertion (`tests/test_playback.py` captures Qt messages
  to prove the paths are clean; `test_energy_optimization.py` pumps the
  queued finish).
- **Keybinds persist** in `~/Library/Application Support/PianoForge/settings.json`
  (`load_settings` / `save_settings`); the dialog stores Qt portable text
  (`Ctrl+Shift+P`). Three optional bindings exist: **Play selected song**,
  **Stop all playback**, and **Play / Stop toggle** (one key that stops when
  active and starts when idle). The two combos default to `Ctrl+Shift+P` /
  `Ctrl+Shift+Escape`; the toggle defaults to empty.
- **Modifier rules:** letters/digits/punctuation still need Command/Control/Option
  because they are the game piano's own keys. Function keys **F1–F20**, **Escape**
  and **Delete/Home/End/Page Up/Page Down** are allowed bare — they type no note
  and are mapped through `_SPECIAL_VKCODES` (F13–F20 included: 105/107/113/106/
  64/79/80/90). Blank/cleared fields are saved as disabled with no warning.
- **Bottom keyboard sizing:** `KeyboardWidget` is 120 px minimum and its labels
  sit at the very bottom, so `KeyboardDock` must be at least
  `keyboard.minimumHeight() + 56` (keys + panel margins + title bar). The keyboard
  has a fixed vertical policy; the central roll is the expanding widget.
- **Short windows:** the right dock's tab pages sit inside `QScrollArea`s
  (otherwise the Analysis/Inspector stack pins a ~572 px minimum height), and the
  piano roll scrolls vertically below 61×9 px instead of clipping low notes.
  This keeps the whole window freely resizable while the bottom keys stay whole.

## Playback

- `PlaybackEngine` (core/engine.py): callbacks `on_event` / `on_beat` / `on_finish`,
  daemon thread, absolute `time.perf_counter()` schedule, speed + loop + start offset.
  `position()` interpolates from live clock anchors so the cursor glides smoothly.
- **Start position** (`AppSettings.playback_start`, Settings → Playback): `beginning`
  (0.0 s, default), `playhead` (wherever the piano-roll cursor sits), or `trim_start`
  (the Inspector's Trim / crop Start value). `Transport.set_start_provider()` asks
  the window via `resolve_start_position()`, which clamps to `duration - 0.01` and
  falls back to 0 on an unknown mode. The same path serves the toolbar Play button
  and every play hotkey. Starting earlier than the cursor forces the monotonic
  playhead back (`PianoRoll.set_position(..., force=True)` in `_on_playing_changed`).
- **Three controls, three meanings** (all wired through the window):
  - **F18/F19 `play_toggle` = pause & resume.** While playing,
    `_toggle_playback` → `_stop_all_playback(rewind=False)` →
    `Transport.pause()`: keys released, targets stopped, but the playhead and
    `transport._cursor` freeze at the exact timestamp and
    `transport.resume_position` keeps it. While paused, `_toggle_playback` →
    `Transport.resume(origin="hotkey")`, which starts at the paused timestamp
    **deliberately ignoring the configured Play-from setting** (a Roblox
    countdown still applies; the resume point survives it via
    `_pending_start`). With nothing paused, `resume` falls back to an
    ordinary `play`; with nothing loaded, the toggle still offers the
    selected Library song.
  - **Esc (`stop_all`) and the toolbar Stop button = stop & rewind.** Both
    land in `Transport.stop()`, which rewinds the playhead and cursor to
    `_rewind_position()` — `0.0 s`, or the Trim Start when Play-from is
    `trim_start` (supplied by `MainWindow._rewind_position` via
    `set_rewind_provider`). The rewind is announced on `Transport.rewound`
    because the piano-roll cursor is monotonic and refuses a plain backwards
    tick; the window forces it (`set_position(..., force=True)`). Stop also
    clears `resume_position` - nothing is remembered. The other
    `_stop_all_playback` callers (panic stop, close, song switch) use the
    same rewind.
  - **F19 (`play_selected`) and the toolbar Play button = fresh start.** Both
    end in `Transport.play()`, which starts at the configured start
    (`AppSettings.playback_start`: `beginning` default, or `trim_start`) and
    discards any paused position. There is deliberately **no "playhead"
    option left** in `PLAYBACK_START_MODES`: resuming is F18's job, and a
    saved `"playhead"` migrates to `"beginning"` in `load_settings`
    (`"trim_start"` is kept). `resolve_start_position("playhead", ...)` still
    exists for compatibility.
- **A cancelled run must not report a finish** (`PlaybackEngine._cancelled`).
  `stop()` sets the flag and the engine thread's `finally` only calls
  `on_finish` for a natural end. Without it, stopping mid-song had the engine
  thread queue a `positionTick(0.0)` that landed *after* `Transport.stop()`
  had preserved the position — the exact F18-toggle bug where the playhead
  (and the next resume) snapped back to the beginning. `play()` clears the
  flag, so `play()`'s internal stop-then-restart does not lose finish
  reporting either. Pinned end-to-end by
  `test_f18_play_stop_toggle_resumes_from_the_stopped_playhead` (F18 press →
  ~0.8 s → F18 pause → playhead frozen → F18 resumes; verified to fail when
  the engine fix is reverted).
- Two targets behind one `PlaybackTarget` interface:
  - **InternalSynth** — physically-flavoured piano: oscillator bank with inharmonicity
    (`B=0.0004`), 2–3 detuned strings (`3 cents`), per-partial decay, hammer transient,
    Schroeder reverb (4 combs + 2 allpass, numpy only), stereo panning, `tanh` saturation.
    Polyphony ceiling 28, oldest voice stolen.
  - **RobloxInjector** — real `pynput` key events; **requires macOS Accessibility
    permission**. The start delay is now configurable separately for the two ways
    playback is triggered (Settings → Playback): **toolbar Play** defaults to
    `3.0 s` so there is time to focus the game window, while the **global hotkey**
    defaults to `0.0 s` because it is pressed from inside the game. A delay of
    `0.0` skips the countdown entirely. `Transport.play(origin="toolbar"|"hotkey")`
    reads `AppSettings.roblox_start_delay_toolbar` / `..._hotkey`; the internal
    synth never counts down.

## Energy / battery (macOS "Using Significant Energy")

PianoForge was flagged for high energy use while merely sitting open. The fixes
(all covered by `tests/test_energy_optimization.py`):

- **Idle UI timers are fully stopped, not just idle.** `Transport._pos_timer`
  (playhead) only runs while playing: started in `_begin_play`, stopped in
  `stop()` **and** `_on_engine_finish()`. Interval is **20 ms (50 fps)** — smooth
  but inside an energy-friendly 30–60 fps budget. `InternalSynth.preview` uses a
  one-shot `threading.Timer`, not a repeating poll.
- **Dirty-region repaints only.** `PianoRoll` paints from cached layers (see
  "piano roll" notes) and repaints just the playhead strip; `KeyboardWidget` caches the whole keyboard in a
  `QPixmap` (`_render_static`) and `set_active`/`clear_active` repaint **only the
  changed key rects** (`_key_rects`, widened to the overlapping black keys by
  `dirty_rect`). The paint order is layered, not layout order: all whites first,
  then every black key that intersects the dirty rect - see "_paint_scene". A lit
  white key therefore never covers the black keys it reaches under, even when a
  partial update is the only thing being repainted.
- **Audio sink idles out.** `InternalSynth` keeps the `QAudioSink` only while
  notes are sounding. `stop()` schedules a close after `_IDLE_TIMEOUT = 0.5 s`
  (`_schedule_idle_close` → `_close_sink_if_idle` → `_close_sink`), so quick
  previews/on-screen key clicks still feel instant, but an idle app stops
  streaming silent PCM to CoreAudio. `note_on`/`note_off`/`preview` call
  `_note_activity`, which cancels a pending close. `_ensure_sink` transparently
  rebuilds the sink on the next note after a close.
- **Efficient scheduler sleep.** `PlaybackEngine._wait_until` already bulk-sleeps,
  tightens to short sleeps, then spins only the final ~0.3 ms — no busy-wait.
- **Hotkey tap listens to KeyDown only and only when configured.**
  `GlobalHotkeys.set_bindings([])` stops the tap and does **not** create one;
  the tap mask is `kCGEventKeyDown` alone. Because KeyUp is no longer observed,
  held-key **auto-repeats** are filtered via `kCGKeyboardEventAutorepeat`, so a
  press fires once and a later fresh press fires again.
- **Background playback survives window hide/minimize.** `MainWindow`
  `changeEvent`/`hideEvent`/`showEvent` pause only the visual timers
  (`_pause_visual_updates` stops `_pos_timer`, clears key highlights) and resume
  them on restore. The engine thread, Roblox injection and the global tap keep
  running while minimised.

## Memory footprint (the app idled at ~800 MB)

Three independent fixes (all covered by `tests/test_memory_footprint.py`):

- **Heavy ML/audio libraries are lazy.** `basic_pitch`, `librosa`, `soundfile`,
  `scipy` and `numba` are imported *inside* the `audio_io.py` functions that
  use them, never at module level - so launching the app, browsing the Library
  and playing `.mid` files never pay for them (UI + MIDI startup is ~80 MB RSS
  with none of them in `sys.modules`). The test runs a fresh interpreter
  (once imported, a module stays in `sys.modules`, so a clean process is the
  only honest measurement) and also asserts no heavy `import` sits at column 0
  in `audio_io.py`. Keep new detector/audio imports inside functions.
- **The high-volume dataclasses are slotted.** `Note`, `KeyEvent` and
  `Conflict` are `@dataclass(..., slots=True)`: ~200 → 88 / 80 bytes per
  instance (~55-60% less object RAM), which is what a Black-MIDI score holds
  tens of thousands of. Slots also construct slightly faster. Nothing may
  subclass these or reach for `obj.__dict__` - slotted instances have none
  (that is the point); `dataclasses.replace` / `asdict` / `Score.copy` all
  keep working.
- **Switching songs releases the previous song's buffers.**
  `AppState._release_previous_song` (called at the top of `load_score`,
  `load_from_library` and `clear`) drops `original` / `score` / `fit_result` /
  `events` / `conflicts` / `_trim_history` / `midi_source` *before* the next
  song allocates, and runs one `gc.collect()` when the previous song was
  large (> 5 000 notes) - only then, because a full collection is not free and
  a normal song's objects die by refcounting. `PianoRoll.release_caches` is
  connected to `scoreChanged` ahead of the repaint handlers: the QPixmap
  layers live in the window server until explicitly dropped, and the
  whole-score note index (`_index_cache`, `_span_cache`) holds start-sorted
  copies of every note; both must go before the next song renders.

Timing budgets in the perf tests are relative, not absolute: a machine under
load (a game running, memory pressure) slows blits and cache hits by the same
factor, so `test_a_frame_costs_a_blit_not_a_redraw` compares a frame against a
freshly measured rebuild, and the reopen test's hard assertion is "the fit is
never re-run" (its 2 s budget is only a smoke check).

## The note-making algorithm (audio → notes)

`audio_io.transcribe()` runs: engine → **merge frames** → same-pitch
resolution → confidence cut → velocity normalise → quantise. Merging first lets a held note bridge the weak frames inside
it before the confidence cut can truncate it.

- **Frame merging** (`_merge_frames`). Detector fragments of one held note are
  joined across gaps up to 60 ms (16ths at 180 BPM are ~83 ms, so a real fast
  repeat survives). Only a real *gap* is bridged: overlapping same-pitch
  events are always two attacks (an over-extended duration hides the first
  release), and a re-strike inside the 60 ms onset smear is never welded in -
  welding is what used to leave one over-extended note that a later stage
  chopped to a blip. A clearly later (`≥60 ms`), comparably loud attack is a
  re-strike too.
- **Same-pitch resolution** (`_resolve_same_pitch`, after merging). Any
  same-pitch events still overlapping in time are separated here: the earlier
  note is released `SAME_PITCH_GAP` (20 ms) before the re-strike - never below
  the detector's 45 ms floor - so both attacks are kept and no later stage has
  to chop a note.
- **Adaptive confidence cut** (`_apply_confidence_floor`). The cut is placed at the
  **knee** of the confidence distribution — the widest gap in the sorted curve —
  instead of at a fixed percentile. A transcription's confidences are bimodal
  (a cluster of real notes + a tail of noise), so a fixed percentile threw away
  real notes on clean transcriptions and kept most of the junk on noisy ones.
  `confidence_floor` is now the *budget* (max fraction that may be dropped,
  default 0.5); the knee is chosen inside it, with the old percentile as fallback.
  Measured on a 74-note synthetic transcription (60 real + 14 junk):
  old → 60 real + 7 junk kept; new → **60 real + 0 junk**.
- **Velocity normalisation** (`_normalise_velocities`). Transcribed amplitudes are
  not loudness; they cluster in a narrow band, so everything arrives at the same
  volume and the piece plays flat (the synth's brightness follows velocity).
  The observed range (5th..95th percentile) is stretched onto 45..127.
  Measured: spread 10 → 82.
- **Ghost notes** (`simplify.remove_ghosts`). A transcription of a loud passage
  picks up quiet, short blips. A note is removed only when it is *both* quieter
  than 35 % of the loudest note in its own onset cluster *and* under 80 ms — a
  soft but sustained note survives, and the loudest note of a cluster never goes.
  Two harmonic passes drop octave/12th/15th partials: one inside a simultaneous
  chord attack, and one over **overlapping** notes so an overtone that arrives a
  few frames after a sustained bass fundamental is caught. They are deliberately
  conservative — only a partial **< 0.35x** the fundamental and **< 90 ms** is
  removed, so real melody notes and intentional octave doublings survive (the
  old 0.5x / 120 ms cut was stripping them and made full songs sound thin).
  Wired in for transcribed material only (`AppSettings.remove_ghosts`); the
  intervals/ratios live in `TranscribeSettings`. Defaults: `merge_gap=0.04`
  (was 0.06, which welded two deliberate fast strikes into one note),
  `min_duration=0.04`, detector `onset=0.45` / `frame=0.25` (slightly below
  basic-pitch's 0.5 / 0.3 so soft expressive notes survive).
- **Voice-aware polyphony** (`simplify.select_cluster`). When the audio cap
  kicks in, the highest (melody) and lowest (bass) notes of every onset cluster
  are always protected; extra slots go to the most prominent inner notes, and
  ties prefer the note nearer an outer voice - so the muddy middle register is
  what gets dropped. A cap of 1 cannot protect two voices, so the single most
  prominent note wins. The default cap is **12** (was 8), so a full two-hand
  chord keeps its natural richness.
- **Simultaneous chord-burst guard** (`choreography.cap_chord_burst`, called by
  `build_events`). Roblox samples the keyboard once per frame and drops part of
  a too-wide burst, so any one attack is capped at **8** keys
  (`MAX_SIMULTANEOUS_KEYS`; notes within 6 ms count as one attack). The same
  voice-aware selection is used, so the melody and bass always survive a
  virtuoso climax. `build_events(..., max_chord=0)` disables it for diagnostics.
- **Arrangement-density presets** (`simplify.DENSITY_PROFILES`,
  `AppSettings.arrangement_density`, `apply_arrangement_preset`) still exist as
  data and as a migration/back-compat API, but they no longer have a widget:
  the Analysis panel's **Song Style** dropdown + **Fine-Tune** sliders replace
  the old Sparse / Balanced / Full combo. Old `settings.json` files without
  `arrangement_density` still migrate to the Balanced bundle once.
- **Same-pitch release gap** (`simplify.enforce_restrike_gap`). Roblox polls the
  keyboard about once per frame, so a release + re-press at the same instant
  collapses into one held note. Every same-pitch re-strike is trimmed so the
  earlier note ends `restrike_gap_ms` (default **30 ms**, Fine-Tune → Repeat
  Separation) before the next attack; notes are never shortened below 20 ms, and
  a note that already ends in time is left exactly as it is.
- **`trim_sustains` only knows about its own pitch.** It used to cap *every*
  note to 90 % of the gap to the next onset anywhere in the score, which is
  what turned a 1.2 s melody note into a 50 ms blip whenever the left hand
  played 50 ms later. It now cuts a note only when the **same pitch** is
  attacked again while it still sounds, more than `REPITCH_OVERLAP` (60 ms)
  overhanging it, and then leaves `REPITCH_GAP` (25 ms) of silence before the
  repeat. Choreography's `_retrigger_gap` likewise takes a `_SLIVER_GAP`
  (5 ms) from a short note instead of flooring every hold at 20 ms.
- **HPSS is off by default.** A piano's hammer strike is a percussive
  transient, so `librosa.effects.hpss` also strips the attack of every real
  piano note - missed notes and drifting timing on covers/acoustic tracks.
  `TranscribeSettings.suppress_percussion = False` by default and basic-pitch
  receives the full-fidelity audio; the **Remove Drums (HPSS)** switch in
  Fine-Tune is for heavy drum/EDM material only.
- **Songs play in their original key.** `AppSettings.fit_white_keys = False`
  by default (the keyboard has all 61 chromatic keys, so re-centring audio
  imports onto white keys only warped their key - Bb minor became C / A minor).
  White-key re-centring survives only as a `settings.json` field (no widget:
  the Advanced keyboard has every chromatic key). A one-time
  migration (`defaults_version`, `load_settings`) resets
  `fit_white_keys`/`white_strategy`/`suppress_percussion` to these defaults for
  an older `settings.json`, and keeps every other stored choice.
- **Transposition scoring** (`analysis.suggest_white_key_transposition`, only
  used when white-key re-centring is enabled by hand - it is **off** by
  default). Each shift in `-6..+6` is scored on black-key fraction *plus* how many notes fall
  outside C2..C7, whether the melody/bass voice lines stay in range, and whether
  octave folding splits an interval *inside a phrase*. A shift is only chosen
  when it clearly reduces black keys (`min_improvement`), so the melody stays
  intact instead of chasing a white-key ratio at the cost of an octave jump.

## Song Style presets (per song, top of the right panel)

The **Song Style** combo is the first control in the Analysis tab
(`AnalysisPanel._song_style_group`). It bundles transcription + clean-up +
polyphony knobs into one choice; each preset writes the *ordinary* settings
fields (`apply_song_style` in `app/settings.py`), so the Fine-Tune sliders and
`settings.json` stay the single source of truth (no parallel preset state).

| preset | merge gap | min dur | polyphony | special |
|---|---|---|---|---|
| **Piano Cover** (default) | 0.04 | 0.04 | 10 | gentle 0.35x / 90 ms harmonic cleanup |
| **Fast / Virtuoso** | 0.02 | 0.03 | 6 | `restrike_gap_ms=22`, melody + bass protected |
| **Full Song / Vocals & Drums** | 0.04 | 0.04 | 6 | HPSS on, 65-2200 Hz focus, 0.45x / 100 ms cleanup |
| **Rich / Unfiltered** | 0.035 | 0.04 | 20 | ghost + harmonic cleanup off |

- The preset is saved **per song** in `<library folder>/meta.json`
  (`library.save_song_style` / `load_song_style`); the score JSON is untouched.
  Older songs without a `meta.json` default to Piano Cover.
- Picking a preset in the panel persists it and refits immediately. If a
  *transcription* knob changed (`TRANSCRIPTION_STYLE_FIELDS`: merge gap,
  min duration, detector floor, HPSS, frequency window), the window also runs
  `_reanalyze_current` on the saved audio, so the new recipe really changes
  what is heard; arrangement-only changes just refit.
- **A reopened song is not refitted.** `_refit` caches its result as
  `<library folder>/fitted.json` with a key (`library.fit_key`) over every
  setting the fit depends on plus the source file's `mtime_ns:size`, and
  `load_from_library` loads that file straight into `score` when the key still
  matches (`library.load_fitted`). Clicking a minute-long dense MIDI in the
  sidebar used to re-run the whole fit, thinning and conflict resolution on the
  GUI thread; now it is an ordinary JSON load plus `rebuild()` (~190 ms for a
  19 000-note song, 27 ms for a normal one). Any settings change misses the key
  and refits, and `library.FIT_VERSION` must be bumped whenever the fit or the
  resolver changes so old caches are never reused.
- Opening a song (`AppState.load_from_library`) applies its saved preset before
  the refit. Selecting a row in the Library only syncs the dropdown
  (`AnalysisPanel.sync_song_style` blocks the combo's signals) - never a
  re-analysis, and there is no title-based auto-switching.

### Fine-Tune (Advanced) - the four live controls

Directly under the Song Style combo (`AnalysisPanel._finetune_section`, a
`CollapsibleSection`, collapsed by default):

| control | field(s) | range |
|---|---|---|
| Note Density / Max Notes | `max_polyphony` | 2-20 |
| Ghost & Overtones Cleanup | `transcription.ghost_velocity_ratio` + `harmonic_ratio` (0 also turns `remove_ghosts` / `suppress_harmonics` off) | 0-80 % |
| Repeat Separation | `restrike_gap_ms` | 10-60 ms |
| Pitch / Octave Shift | `AppState.pitch_shift` (saved per song) | -12..+12 st |
| Remove Drums (HPSS) | `transcription.suppress_percussion` | on/off |

- **Live and debounced.** A slider change updates its value label, restarts a
  single-shot **120 ms** `finetune_timer`, then `AppState.apply_fine_tune`
  writes the fields and refits (`_refit(report=False)`). No re-download, no
  basic-pitch run - the piano roll reshapes while you drag.
- **Never drifts from the preset.** `_sync_finetune()` mirrors the settings into
  the sliders (guarded by `_syncing_finetune`, and it stops a pending debounce)
  on every refresh and whenever a Song Style is applied. A preset that turns
  cleanup off (Rich) shows 0 %.
- **Only the drum switch needs new audio.** It sets the flag and emits
  `reanalyzeRequested` when the song has saved audio; otherwise it just records
  the preference. Every applied change emits `fineTuneChanged` so the window
  persists `settings.json`.
### Pitch / Octave Shift (per song)

A signed slider (-12..+12 st, default 0) with `-1 Oct` / `Reset` / `+1 Oct`
buttons and a `+0 st` value label. It transposes the **original** via
`range_fit.shift_pitch` *before* `fit_to_profile`, so the whole song really
moves and only notes that leave C2..C7 are folded back (a post-fit transpose
would leave them unplayable). Choreography is rebuilt by the normal
`_refit(report=False)`; audio is never transcribed again. The value is saved
per song as `pitch_shift` in `<library folder>/meta.json`
(`library.save_pitch_shift` / `load_pitch_shift`, clamped and junk-tolerant).
`AppState.load_from_library` restores it and emits `pitchShiftChanged`, so the
panel follows the song; a brand-new import resets to 0. The piano roll redraws
through the existing 120 ms debounce. Song Style presets never touch it.

### Preview 5s

A checkable `Preview 5s` button under the Fine-Tune hint plays the next five
seconds from the playhead (`MainWindow.preview_start()`; 0.0 when the playhead
is at the end) **through the internal synth even when Target is Roblox** -
`Transport.set_preview_target(self.internal)` is wired once by the window, so
auditioning a tweak never types into the game. `Transport.preview()` loads only
the events in `[start, start+5)`, plays them once (no loop, no metronome) and
starts a one-shot 5 s `_preview_timer`. A second click, `Transport.stop()`/
`stop_preview()`, the timer, engine finish or a real `play()` all end it;
`previewStateChanged(bool)` keeps the button in sync. Empty window / no song
produce a status message instead of silence.

## Setup Check

Toolbar **Setup Check** button (and Help -> Setup Check..., `Ctrl+Shift+D`)
opens `app/setup_check.py`, which renders `macos.setup_report()`:

- **Accessibility** - `macos.accessibility_status(trusted=None)` returns
  `(granted, "Granted" | "Required for Roblox & Global Hotkeys")`; the button
  calls `open_accessibility_settings()` (`open` on
  `x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility`).
- **YouTube tools** - `youtube_tools_status(found=None)` resolves `yt-dlp` and
  `ffmpeg` through `audio_io._resolve_tool` (so venv/Homebrew discovery matches
  a real download), names what is missing, and offers
  `brew install yt-dlp ffmpeg` with a **Copy Command** button.

Both helpers take injectable probes (`trusted=`, `found=`) and the dialog takes
`report=`, so every rule is testable offscreen. **Re-check** refreshes labels in
place without rebuilding the dialog. The dialog also ends with a collapsed
*Where to get free MIDI files* disclosure using the same links as the sidebar.

## Free MIDI sites

`app/websites.py` owns the one list both the Library sidebar and Setup Check
render: BitMidi, MuseScore, VGMusic, Kunstderfuge and FreeMidi, each with a
one-line description (`MIDI_SITES` of `MidiSite(name, url, blurb)`).
`site_label()` builds a wrapped rich-text link whose `linkActivated` goes
through `open_site()` → `QDesktopServices.openUrl` (the system browser, no
embedded web view, and easy to stub in tests). The Library dock shows a
collapsed **Websites** `CollapsibleSection` below the import controls; its
content uses `QSizePolicy.Ignored` so the long descriptions wrap inside the
narrow sidebar instead of widening the dock.

## Re-analyze a saved song

New imports keep the source audio under `<library folder>/source/` (the original
file bytes, or the decoded WAV for YouTube), and every import writes both
`score.json` and `original.json`. The Analysis tab's **Re-analyze song** button
(`AnalysisPanel.reanalyzeRequested` → `MainWindow._reanalyze_current`) re-runs
`audio_io.audio_to_score` on that saved file with the *current* settings on a
worker thread, then `AppState.apply_reanalysis` refits, replaces both JSON files
and reloads the piano roll. A song imported before the audio was preserved has no
`source/` file, so the button shows a clear "no saved audio - re-import it"
message instead of failing silently.

## Run / test

**Tests never touch the real user data.** `conftest._isolated_app_support`
(autouse) points every test at a throwaway folder: the import library via
`PIANOFORGE_LIBRARY` (read per call by `library.default_library_root`) and
`settings.json`/the download cache via a patched `macos.app_support_dir`. A
past version of the memory tests imported dummy songs ("big", "small",
"tiny"...) into the real `~/Library/Application Support/PianoForge/` and mixed
them in with real music — that can't happen again, and
`tests/test_test_isolation.py` proves it by running a nested pytest session
and asserting the real folder is unchanged. Individual tests should still pass
`tmp_path` / `persist=False` explicitly where they can.

```bash
.venv/bin/python -m pytest tests/ -q          # 469 passed (widget tests use offscreen Qt)
.venv/bin/python main.py                       # launch the GUI
open /Applications/PianoForge.app             # the installed app
.venv/bin/python _diag_fidelity.py             # pipeline fidelity probe
.venv/bin/python _diag_algo.py                 # tough-input probe
.venv/bin/python _diag_playback.py             # transport timing probe
.venv/bin/python _bench_synth.py               # synth realtime-factor bench
```

The packaged app is installed at **`/Applications/PianoForge.app`** (360 MB).
Rebuild + reinstall with:

```bash
.venv/bin/python tools/make_icon.py   # writes build/icon/Assets.car for the spec
.venv/bin/pyinstaller PianoForge.spec --noconfirm
rm -rf /Applications/PianoForge.app
cp -R dist/PianoForge.app /Applications/PianoForge.app
rm -rf dist build
touch /Applications/PianoForge.app
killall Dock
```

A crash in the packaged app is written to
`~/Library/Application Support/PianoForge/crash.log` (a packaged app has no
terminal to show a traceback in).

### Icon

`tools/make_icon.py` draws it with QPainter: a macOS squircle (824×824 in a
1024 canvas, 185.4 radius) with a piano keyboard lit from below by a forge
glow, plus embers lifting off the top. The black keys follow the real piano
pattern (a gap after E and A). Regenerate with:

```bash
.venv/bin/python tools/make_icon.py     # writes PianoForge.iconset/ + PianoForge.icns
```

### Accessibility permission

Only the **Roblox** target needs it — posting synthetic key events to another
app requires it. The internal synth, the piano roll, and exporting do not.

The grant is **per binary**, so these are separate permissions:
- `python main.py` → the Python interpreter (Terminal, if launched from it)
- `/Applications/PianoForge.app` → PianoForge.app itself

`macos.is_accessibility_trusted(prompt=True)` prompts the system dialog;
`macos.accessibility_hint()` gives the System Settings path.

`.venv` has numpy + mido + pytest + PySide6 (the system Python lacks numpy/mido;
it does have PySide6 + pynput). Delete `.venv` if you don't want it — it's ~1.3 GB.

**Known diagnostic state (2026-12-09):** `_diag_fidelity.py` reports **0 notes lost** and
**0 choreography violations** across dense-arrangement, sub-bass-fold and every-key-once
scenarios.
