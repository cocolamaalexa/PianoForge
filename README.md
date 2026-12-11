# Piano Forge 🎹

**Piano Forge** turns any song — a YouTube link, an audio file, or a `.mid` / `.midi` file — into a playable piano performance for **Jujutsu Shenanigans** on Roblox. It listens to the music, arranges it for a real piano keyboard, and then *literally plays it for you*: an ordered stream of real keystrokes (Shift + base key for the sharps), either through a built-in piano synth or straight into the Roblox game window.

Built for **macOS on Apple Silicon**.

## Features

- **Import anything**
  - **YouTube links** — fetched with `yt-dlp`, decoded with `ffmpeg`, then transcribed to notes.
  - **Direct `.mid` / `.midi` files** — parsed exactly, note for note. Perfect Black-MIDI stacks (yes, *Rush E* opens in seconds) are handled: every note is kept, collisions are resolved without ever dropping one.
  - **Audio files & drag-and-drop** — drop a `.wav`/`.mp3`/`.flac` (or a MIDI, or a URL) anywhere on the window.
- **One-click Song Styles** — *Piano Cover*, *Fast / Virtuoso*, *Full Song / Vocals & Drums*, *Rich / Unfiltered*. Presets are remembered **per song**.
- **Live Fine-Tune sliders** — transposition suggestion, note thinning, polyphony caps, harmonic-ghost suppression, humanization — with a 5-second **Preview** button so you can hear the change before committing. Everything re-fits in place; a Trim / crop tool cuts intros and outros.
- **A real piano roll** — colour-coded keys, conflict highlights, zoomable viewport with a cached playhead that stays at 50 fps.
- **Two playback targets**
  - **Internal Synth** — a physically-flavoured piano (inharmonicity, detuned strings, hammer transient, Schroeder reverb) so you can hear the arrangement without touching the game.
  - **Roblox injection** — posts real Quartz key events into the focused game window, with a configurable countdown so you have time to click into Roblox.
- **Intuitive transport controls**
  - **`F19` / Play button** — play the selected song from the beginning (or the Trim Start, if configured).
  - **`F18` (Play / Stop toggle)** — a true **pause & resume**: press once to freeze mid-song, press again to continue from that exact spot.
  - **`Esc` / Stop button** — stop everything and rewind the playhead to the start.
  - All three hotkeys work **globally** — while Roblox is focused.
- **Honest conflict handling** — when two notes genuinely can't share a physical key, PianoForge resolves what it can (legato re-strikes, hand-overs between a white key and its sharp) and *tells you* what's left for manual review instead of silently deleting your music.
- **Light on resources** — heavy transcription libraries load only when you actually import audio; reopening a song from the Library is a cached, near-instant load.

## Quick Setup

1. **Download & open** — grab `PianoForge-macOS-AppleSilicon.zip` from the [releases](../../releases), unzip it, and drag **PianoForge.app** into `/Applications`.
   On first launch, **right-click the app → Open** (macOS Gatekeeper asks once for apps that aren't notarized) and confirm.
2. **Grant Accessibility** — for Roblox playback, allow key injection:
   **System Settings → Privacy & Security → Accessibility** → enable **PianoForge**.
   (The in-app **Setup Check** panel verifies this for you and offers a shortcut to the right pane.)
3. **For YouTube imports**, install the two command-line helpers once:

   ```bash
   brew install yt-dlp ffmpeg
   ```

   Direct `.mid`/`.midi` files and local audio don't need these.
4. **Optional: audio transcription on Apple Silicon** — the default transcriber is [basic-pitch](https://basicpitch.spotify.com/). If you build from source on Python 3.13+, install it with the CoreML backend (see the note in `requirements.txt`); plain MIDI importing never needs it.

That's it — import a song, pick a Song Style, hit **Play**.

## Building from source

```bash
# 1. Create a virtual environment and install the dependencies
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. Run the test suite (widget tests run offscreen — no display needed)
.venv/bin/pytest -q

# 3. Generate the app icon (needs Xcode's actool, ships with Xcode/CLT)
.venv/bin/python tools/make_icon.py

# 4. Build PianoForge.app
.venv/bin/pyinstaller PianoForge.spec --noconfirm
# → dist/PianoForge.app
```

To run it without building: `.venv/bin/python main.py`.

## Project layout

```
main.py               entry point
pianoforge/core/      pure-Python engine (models, MIDI, transcription, arrangement, conflicts) — headless-testable
pianoforge/app/       PySide6 UI (main window, transport, piano roll, panels, settings)
pianoforge/platform/  macOS layer (Quartz key injection, global hotkeys, app-support paths)
tests/                469 tests, all green
tools/make_icon.py    regenerates the layered macOS icon
```

`MEMORY.md` is the project's working notebook — a detailed, opinionated map of every subsystem and the reasoning behind each non-obvious decision. Worth a read before changing the fragile parts (the keymap and the choreography constants are locked specs).

## Notes

- PianoForge drives the keyboard through the macOS Quartz event system; it never modifies the game or its files. Make sure automation is welcome in your Roblox experience of choice, and use it responsibly.
- Songs you import are cached locally under `~/Library/Application Support/PianoForge/` so reopening from the Library sidebar is instant.
