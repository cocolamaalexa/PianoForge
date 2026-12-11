"""Playback targets: internal synthesised audio vs. Roblox keystroke injection.

Both share the :class:`PlaybackTarget` interface so the transport can drive
either one with the same event stream.
"""

from __future__ import annotations

import math
import random
import threading
import time

try:
    import numpy as np

    _HAVE_NUMPY = True
except Exception:  # pragma: no cover - numpy is a hard dep, but stay safe
    _HAVE_NUMPY = False

__all__ = ["PlaybackTarget", "NullTarget", "InternalSynth", "RobloxInjector", "make_target"]


class PlaybackTarget:
    """Common interface driven by the playback engine."""

    #: Seconds to wait (non-focus-stealing) before the first event fires.
    countdown_seconds: float = 0.0

    #: True for the real in-game target; the transport uses this to decide
    #: whether the configured Roblox start delay applies.
    is_roblox = False

    name = "target"

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def note_on(self, event) -> None: ...
    def note_off(self, event) -> None: ...
    def shift_down(self) -> None: ...
    def shift_up(self) -> None: ...
    def beat(self) -> None: ...
    def preview(self, pitch: int, ms: int = 350) -> None:
        """One-shot note for the on-screen keyboard (optional)."""
        return None


class NullTarget(PlaybackTarget):
    """Does nothing - used when audio/injection is unavailable."""

    name = "silent"

    def note_on(self, event) -> None:  # noqa: D401
        return None


# --------------------------------------------------------------------------
# Internal synthesis
# --------------------------------------------------------------------------
# A physically-flavoured piano synth. Each note is one voice built from a bank
# of oscillators: the partials are stretched by a small inharmonicity term (the
# way real strings are stiff), each partial decays at its own rate (high ones
# fade first, and bass notes ring far longer than treble), and 2-3 slightly
# detuned "strings" per note add the chorusing of a real unison. A short hammer
# noise burst supplies the strike transient. Audio is rendered on demand into a
# stereo QAudioSink, guarded by a lock shared with the playback thread.

_ATTACK = 0.004         # seconds for the hammer to excite the string
_RELEASE_TAU = 0.16     # damping time once the key lifts
_MAX_PARTIALS = 9       # harmonics kept per string (fewer survive up high)
_MAX_VOICES = 28        # polyphony ceiling before the oldest voice is stolen
_CHANNELS = 2           # stereo output (notes panned low-left / high-right)

#: Overall voice gain: a single note sits well below full scale so a fistful of
#: notes lands near unity, then a soft saturator catches the rest.
_VOICE_GAIN = 0.55

# --- piano model ----------------------------------------------------------
_INHARMONICITY = 0.0004   # partial stretch B (higher B = stiffer / more metallic)
_DETUNE_CENTS = 3.0       # spread of the unison strings, in cents


def _build_bank(freq: float, sr: float, bright: float):
    """Oscillator bank for one note: ``(freqs, amps, taus)`` numpy arrays.

    Partials are stretched by inharmonicity, rolled off with a brightness
    low-pass, and duplicated across 2-3 detuned strings for a rich unison.
    """
    nyquist = sr * 0.40
    n_strings = 3 if freq < 320.0 else 2
    spread = (_DETUNE_CENTS / 1200.0) if n_strings > 1 else 0.0
    detunes = [((i - (n_strings - 1) / 2.0) * spread) for i in range(n_strings)]
    # Bass strings are long and heavy: they ring for seconds; treble is short.
    ring = min(9.0, max(0.30, 3.4 * (261.63 / freq) ** 0.45))
    freqs: list[float] = []
    amps: list[float] = []
    taus: list[float] = []
    for k in range(1, _MAX_PARTIALS + 1):
        ratio = k * math.sqrt(1.0 + _INHARMONICITY * k * k)
        fk = freq * ratio
        if fk >= nyquist:
            break
        amp = (1.0 / k ** 1.35) * math.exp(-(k - 1) / (1.0 + bright * 7.0))
        if amp < 1e-3:
            break
        tau = ring / (k ** 0.6)
        for d in detunes:
            freqs.append(fk * (1.0 + d))
            amps.append(amp / n_strings)
            taus.append(tau)
    return (np.array(freqs, dtype=np.float32),
            np.array(amps, dtype=np.float32),
            np.array(taus, dtype=np.float32))


class _Reverb:
    """A compact Schroeder room reverb (4 combs + 2 allpass, numpy only).

    A dry synth sounds synthetic; a little room ambience is the single biggest
    step towards a believable piano. Each comb/allpass is a fixed feedback-delay
    line implemented as an ``O(N)`` recurrence (a scipy IIR filter with a
    ~1300-tap denominator would cost ``O(N * D)`` and starve the audio thread).
    The delay-line state is kept between blocks so the tail is continuous, and
    :meth:`active` lets the mixer stop pulling work once it has died out.
    """

    def __init__(self, sample_rate: int, *, decay: float = 0.72,
                 mix: float = 0.20) -> None:
        self.mix = mix
        self._energy = 0.0
        self._combs: list[list] = []
        for delay in (0.0297, 0.0371, 0.0411, 0.0437):
            n = max(1, int(delay * sample_rate))
            self._combs.append([np.zeros(n, dtype=np.float32), decay])
        self._allpasses: list[list] = []
        for delay, g in ((0.0050, 0.5), (0.0017, 0.5)):
            n = max(1, int(delay * sample_rate))
            self._allpasses.append([np.zeros(n, dtype=np.float32),
                                    np.zeros(n, dtype=np.float32), g])

    @staticmethod
    def _push(buf, y, n):
        """Rotate a delay line so it holds the most recent ``n`` output samples."""
        if n >= buf.shape[0]:
            buf[:] = y[-buf.shape[0]:]
        else:
            buf[:] = np.concatenate((buf[n:], y))

    def _comb(self, x, buf, g):
        d = buf.shape[0]
        n = x.shape[0]
        y = x.copy()                              # y[n] = x[n] + g*y[n-D]
        m = min(n, d)
        y[:m] += np.float32(g) * buf[:m]
        start = d
        while start < n:
            end = min(start + d, n)
            y[start:end] += np.float32(g) * y[start - d:end - d]
            start = end
        self._push(buf, y, n)
        return y

    def _allpass(self, x, xd, yd, g):
        d = xd.shape[0]
        n = x.shape[0]
        y = np.float32(-g) * x                    # y[n] = -g*x[n] + x[n-D] + g*y[n-D]
        m = min(n, d)
        y[:m] += xd[:m] + np.float32(g) * yd[:m]
        start = d
        while start < n:
            end = min(start + d, n)
            y[start:end] += x[start - d:end - d] + np.float32(g) * y[start - d:end - d]
            start = end
        self._push(xd, x, n)
        self._push(yd, y, n)
        return y

    def process(self, x):
        acc = np.zeros_like(x)
        for buf, g in self._combs:
            acc += self._comb(x, buf, g)
        acc /= np.float32(len(self._combs))
        for xd, yd, g in self._allpasses:
            acc = self._allpass(acc, xd, yd, g)
        self._energy = float(np.max(np.abs(acc))) if acc.size else 0.0
        return acc

    def active(self) -> bool:
        return self._energy > 1e-4

    def reset(self) -> None:
        for entry in self._combs:
            entry[0][:] = 0.0
        for entry in self._allpasses:
            entry[0][:] = 0.0
            entry[1][:] = 0.0
        self._energy = 0.0


class _Voice:
    __slots__ = ("freq", "osc_f", "osc_a", "osc_tau", "osc_phase", "gain", "pan",
                 "hammer", "elapsed", "release_at", "rel_scale")

    def __init__(self, freq: float, osc_f, osc_a, osc_tau, osc_phase, gain: float,
                 pan: float, hammer: float, *, rel_scale: float = 1.0,
                 release_at: float | None = None) -> None:
        self.freq = freq
        self.osc_f = osc_f
        self.osc_a = osc_a
        self.osc_tau = osc_tau
        self.osc_phase = osc_phase
        self.gain = gain
        self.pan = pan
        self.hammer = hammer
        self.elapsed = 0.0
        self.release_at = release_at
        self.rel_scale = rel_scale


try:  # QtMultimedia is optional at import time (headless CI, tests).
    from PySide6.QtCore import QIODevice
    from PySide6.QtMultimedia import QAudioFormat, QAudioSink

    _HAVE_AUDIO = True
except Exception:  # pragma: no cover - environment dependent
    _HAVE_AUDIO = False


if _HAVE_AUDIO:

    class _MixerDevice(QIODevice):  # type: ignore[misc]
        def __init__(self, synth: "InternalSynth") -> None:
            super().__init__()
            self._synth = synth

        def readData(self, maxlen):  # noqa: N802
            return self._synth.render(int(maxlen))

        def writeData(self, data):  # noqa: N802
            return len(data)

        def bytesAvailable(self):  # noqa: N802
            # ~46 ms of stereo int16. Rendering a dense chord costs ~half this
            # budget, so the slack absorbs scheduling jitter instead of letting
            # the sink underrun (which sounded like the audio jumping between
            # spots). Kept small enough that key releases stay prompt.
            return 8192 + super().bytesAvailable()

        def isSequential(self):  # noqa: N802
            return True


class InternalSynth(PlaybackTarget):
    """A polyphonic piano synth rendered into a stereo QAudioSink.

    The audio sink is kept alive for a short idle timeout after playback stops
    so that quick key clicks (previews, on-screen keyboard) still feel instant.
    After the timeout, the sink is closed to avoid streaming silent buffers to
    CoreAudio and triggering "Using Significant Energy" warnings.
    """

    name = "internal synth"
    _IDLE_TIMEOUT = 0.5  # seconds to keep sink alive after last note/preview

    def __init__(self, sample_rate: int = 44100) -> None:
        self.sample_rate = sample_rate
        self._voices: list[_Voice] = []
        self._lock = threading.Lock()
        self._sink_lock = threading.Lock()
        self._sink = None
        self._device = None
        self._rng = random.Random()
        self._available = _HAVE_AUDIO and _HAVE_NUMPY
        self._reverb = _Reverb(sample_rate) if _HAVE_NUMPY else None
        self._bank_cache: dict[tuple[int, int], tuple] = {}
        self._idle_timer: threading.Timer | None = None
        self._last_activity = 0.0

    # ------------------------------------------------------------------ setup
    def _ensure_sink(self) -> bool:
        if not self._available:
            return False
        if self._sink is not None:
            return True
        # Serialise creation so the playback thread and the GUI thread can never
        # race into building two sinks (which would double-play the synth).
        with self._sink_lock:
            if self._sink is not None:
                return True
            try:
                fmt = QAudioFormat()
                fmt.setSampleRate(self.sample_rate)
                fmt.setChannelCount(_CHANNELS)
                fmt.setSampleFormat(QAudioFormat.Int16)
                self._sink = QAudioSink(fmt)
                self._device = _MixerDevice(self)
                self._device.open(QIODevice.ReadOnly | QIODevice.Unbuffered)
                self._sink.start(self._device)
                return True
            except Exception:  # pragma: no cover - no audio device
                self._available = False
                self._sink = None
                return False

    def _note_activity(self) -> None:
        """Called when a note on/off or preview occurs; resets idle timer."""
        self._last_activity = time.monotonic()
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _schedule_idle_close(self) -> None:
        """Schedule sink closure after idle timeout if no voices remain."""
        if self._idle_timer is not None:
            return
        # Only schedule if no voices are currently playing (or about to release)
        with self._lock:
            has_active = any(v.release_at is None for v in self._voices)
        if has_active:
            return
        self._idle_timer = threading.Timer(self._IDLE_TIMEOUT, self._close_sink_if_idle)
        self._idle_timer.daemon = True
        self._idle_timer.start()

    def _close_sink_if_idle(self) -> None:
        """Close the sink if still idle (no new activity since scheduling)."""
        self._idle_timer = None
        now = time.monotonic()
        if now - self._last_activity >= self._IDLE_TIMEOUT:
            self._close_sink()

    def _close_sink(self) -> None:
        """Immediately stop and release the audio sink."""
        with self._sink_lock:
            if self._sink is not None:
                try:
                    self._sink.stop()
                except Exception:
                    pass
                self._sink = None
            if self._device is not None:
                try:
                    self._device.close()
                except Exception:
                    pass
                self._device = None
            if self._reverb is not None:
                self._reverb.reset()

    def start(self) -> None:
        self._ensure_sink()

    def stop(self) -> None:
        # Release all voices so their release tails can ring out
        with self._lock:
            for v in self._voices:
                if v.release_at is None:
                    v.release_at = v.elapsed
        # Let the release tails ring out briefly.
        time.sleep(0.12)
        with self._lock:
            self._voices.clear()
        # Schedule sink closure after idle timeout (allows quick previews to reuse it)
        self._schedule_idle_close()

    def note_on(self, event) -> None:
        self._note_activity()
        if not self._ensure_sink():
            return
        pitch = getattr(event, "pitch", -1)
        if pitch < 0:
            return
        velocity = getattr(event, "velocity", 100) or 100
        vel = max(1, min(127, velocity)) / 127.0
        freq = 440.0 * (2.0 ** ((pitch - 69) / 12.0))
        # Lower notes ring with more harmonics; harder strikes are brighter too.
        pitch_bright = max(0.15, min(1.0, (84 - pitch) / 56.0))
        bright = pitch_bright * (0.40 + 0.60 * vel)
        key = (pitch, int(bright * 40))
        bank = self._bank_cache.get(key)
        if bank is None:
            bank = _build_bank(freq, self.sample_rate, bright)
            self._bank_cache[key] = bank
        osc_f, osc_a, osc_tau = bank
        if osc_f.size == 0:
            return
        phase = np.array([self._rng.uniform(0.0, 2.0 * math.pi)
                          for _ in range(osc_f.size)], dtype=np.float32)
        gain = _VOICE_GAIN * (0.35 + 0.65 * vel)
        pan = max(-0.35, min(0.35, (pitch - 60) / 42.0))
        hammer = 0.05 * vel
        voice = _Voice(freq, osc_f, osc_a, osc_tau, phase, gain, pan, hammer)
        with self._lock:
            for i, v in enumerate(self._voices):
                if abs(v.freq - freq) < 0.5:
                    self._voices[i] = voice  # re-strike replaces the old voice
                    return
            if len(self._voices) >= _MAX_VOICES:
                self._voices.pop(0)  # steal the oldest voice
            self._voices.append(voice)

    def note_off(self, event) -> None:
        self._note_activity()
        pitch = getattr(event, "pitch", -1)
        if pitch < 0:
            return
        freq = 440.0 * (2.0 ** ((pitch - 69) / 12.0))
        with self._lock:
            for v in self._voices:
                if abs(v.freq - freq) < 0.5 and v.release_at is None:
                    v.release_at = v.elapsed

    def preview(self, pitch: int, ms: int = 350) -> None:
        class _Ev:
            pass

        ev = _Ev()
        ev.pitch = pitch
        ev.velocity = 100
        self.note_on(ev)

        def _release() -> None:
            self.note_off(ev)

        threading.Timer(max(0.05, ms / 1000.0), _release).start()

    def shift_down(self) -> None:
        return None

    def shift_up(self) -> None:
        return None

    def beat(self) -> None:
        if not self._ensure_sink():
            return
        freq = 2200.0
        osc_f, osc_a, _ = _build_bank(freq, self.sample_rate, 0.6)
        if osc_f.size == 0:
            return
        osc_tau = np.full(osc_f.size, 0.045)  # very short, for a bright tick
        click = _Voice(freq, osc_f, osc_a, osc_tau, np.zeros(osc_f.size),
                       0.22, 0.0, 0.0)
        click.release_at = 0.0  # decays immediately -> a short tick
        with self._lock:
            if len(self._voices) >= _MAX_VOICES:
                self._voices.pop(0)
            self._voices.append(click)

    # ---------------------------------------------------------------- render
    def render(self, nbytes: int) -> bytes:
        frames = nbytes // (2 * _CHANNELS)
        if frames <= 0:
            return b""
        blank = b"\x00" * (frames * 2 * _CHANNELS)
        with self._lock:
            reverb = self._reverb
            tail = reverb is not None and reverb.active()
            if not self._voices and not tail:
                if reverb is not None:
                    reverb.reset()
                return blank

            sr = self.sample_rate
            t = np.arange(frames, dtype=np.float32) / np.float32(sr)
            two_pi = np.float32(2.0 * np.pi)
            left = np.zeros(frames, dtype=np.float32)
            right = np.zeros(frames, dtype=np.float32)

            for v in list(self._voices):
                # Time since the strike, so every decay stays continuous across
                # render blocks (a per-block clock would click on each chunk).
                age = np.float32(v.elapsed) + t
                # Per-partial decay: high partials fade first, and bass notes ring
                # far longer than treble. One exp per partial keeps the audio
                # thread well under realtime (two-stage decay couldn't keep up).
                decay = np.exp(-age[:, None] / v.osc_tau[None, :])
                wave = (v.osc_a[None, :] * decay
                        * np.sin(v.osc_phase[None, :]
                                 + two_pi * v.osc_f[None, :] * t[:, None])
                        ).sum(axis=1, dtype=np.float32)

                env = 1.0 - np.exp(-age / _ATTACK)          # hammer excitation ramp
                if v.release_at is not None:
                    rel = age - v.release_at
                    rel_tau = max(_RELEASE_TAU * v.rel_scale, 1e-3)
                    env = env * np.where(rel >= 0.0,
                                         np.exp(-np.maximum(rel, 0.0) / rel_tau), 1.0)
                wave = wave * env * np.float32(v.gain)

                if v.hammer > 0.0 and v.elapsed < 0.06:      # strike transient
                    burst = np.random.standard_normal(frames).astype(np.float32)
                    wave = wave + burst * np.exp(-age / 0.006) * v.hammer * (age < 0.06)

                left += wave * np.float32(math.sqrt((1.0 - v.pan) / 2.0))
                right += wave * np.float32(math.sqrt((1.0 + v.pan) / 2.0))

                v.osc_phase = (v.osc_phase + two_pi * v.osc_f * np.float32(frames / sr)) % two_pi
                v.elapsed += frames / sr
                if v.release_at is not None and \
                        (v.elapsed - v.release_at) > 5.0 * _RELEASE_TAU * v.rel_scale:
                    self._voices.remove(v)

            # Room ambience: feed the mono mix through the reverb and fold the
            # wet signal back in, decorrelated slightly left/right for width.
            if reverb is not None:
                wet = reverb.process(np.float32(0.5) * (left + right)) * np.float32(reverb.mix)
                left = left + wet * np.float32(0.92)
                right = right + wet * np.float32(1.08)

            # Soft saturation keeps dense chords warm instead of clipping.
            left = np.tanh(left)
            right = np.tanh(right)
            out = np.empty(frames * 2, dtype=np.float32)
            out[0::2] = left
            out[1::2] = right
            return (out * 32767.0).astype(np.int16).tobytes()


# --------------------------------------------------------------------------
# Roblox keystroke injection
# --------------------------------------------------------------------------
class _CGEventPoster:
    """Posts synthetic key events through Quartz.

    This replaces ``pynput`` for playback. ``pynput`` resolves a character to
    a virtual key code through Carbon (``TISCopyCurrentKeyboardInputSource``),
    and that call can trip a Carbon assertion that kills the process with
    SIGTRAP - uncatchable from Python. Posting through Quartz with an
    explicit virtual key code never touches Carbon, so playback cannot crash
    the app.

    The event semantics mirror ``pynput``'s: the Shift flag rides along on the
    key event while Shift is held, and the unicode string is set explicitly so
    the game receives the intended character regardless of the user's own
    keyboard layout.
    """

    def __init__(self, quartz_module) -> None:
        import ctypes

        self._q = quartz_module
        self._ctypes = ctypes

    def post(self, vkcode: int, char: str, is_down: bool, shift: bool) -> None:
        q = self._q
        event = q.CGEventCreateKeyboardEvent(None, vkcode, is_down)
        flags = q.kCGEventFlagMaskShift if shift else 0
        q.CGEventSetFlags(event, flags)
        # Stamp our own synthetic events: the global-hotkey tap ignores this
        # marker, so the macro's piano letters cannot re-trigger a shortcut.
        from .hotkeys import SYNTHETIC_EVENT_MARKER

        try:
            q.CGEventSetIntegerValueField(
                event,
                getattr(q, "kCGEventSourceUserData", 42),
                SYNTHETIC_EVENT_MARKER,
            )
        except Exception:  # pragma: no cover - older SDKs
            pass
        if char:
            buf = (self._ctypes.c_uint16 * len(char))(*[ord(c) for c in char])
            q.CGEventKeyboardSetUnicodeString(event, len(char), buf)
        q.CGEventPost(q.kCGHIDEventTap, event)


class RobloxInjector(PlaybackTarget):
    """Posts real key events via Quartz CGEvent (needs Accessibility permission)."""

    name = "roblox"
    is_roblox = True
    countdown_seconds = 3.0

    def __init__(self) -> None:
        self._poster: _CGEventPoster | None = None
        self._held: dict[str, str] = {}
        self._shift = False

    def _ensure(self) -> bool:
        if self._poster is not None:
            return True
        try:
            import Quartz
        except ImportError:
            return False
        try:
            self._poster = _CGEventPoster(Quartz)
        except Exception:  # pragma: no cover - defensive
            self._poster = None
            return False
        return True

    def start(self) -> None:
        self._ensure()

    def stop(self) -> None:
        # Release everything still held, in the reverse order it was pressed,
        # so the game never sees a key stuck down. Shift is released last, so
        # the keys still go up with the modifier state they went down with.
        for key, char in reversed(list(self._held.items())):
            self._post_char(key, is_down=False, char=char)
        self._held.clear()
        if self._shift:
            self._post_shift(is_down=False)
            self._shift = False

    def _post_char(self, key: str, *, is_down: bool, char: str = "") -> None:
        from ..core import keymap

        if self._poster is None:
            return
        vkcode = keymap.vkcode_for_char(key)
        if vkcode is None:
            return
        self._poster.post(vkcode, char or key, is_down, self._shift)

    def _post_shift(self, *, is_down: bool) -> None:
        from ..core import keymap

        if self._poster is None:
            return
        # The Shift flag rides on its own event too, so the modifier state is
        # consistent for the whole press.
        self._poster.post(keymap.SHIFT_VKCODE, "", is_down, is_down)

    def _ensure_shift(self, want: bool) -> None:
        """Make the OS Shift state match the key event that is about to post.

        The 4-phase cluster order deliberately releases a white key with Shift
        up, then a black key with Shift down (and the reverse on presses), so
        relying only on the Shift events in the stream can leave the modifier
        out of sync if a cluster is executed slightly out of order. Each key
        event already says whether it is shifted; enforce that here.
        """
        if self._poster is None or bool(want) == self._shift:
            return
        self._post_shift(is_down=bool(want))
        self._shift = bool(want)

    def shift_down(self) -> None:
        if not self._ensure() or self._shift:
            return
        self._post_shift(is_down=True)
        self._shift = True

    def shift_up(self) -> None:
        if self._poster is None or not self._shift:
            return
        self._post_shift(is_down=False)
        self._shift = False

    def note_on(self, event) -> None:
        if not self._ensure():
            return
        key = event.physical_key
        if not key:
            return
        # A black key must go down with Shift held, a white key with it up.
        self._ensure_shift(bool(getattr(event, "shift", False)))
        # ``display_char`` is the character the game should see: the plain
        # letter for a white key, the shifted symbol for a black key.
        char = getattr(event, "display_char", "") or key
        self._post_char(key, is_down=True, char=char)
        self._held[key] = char

    def note_off(self, event) -> None:
        key = event.physical_key
        if not key or self._poster is None:
            return
        # Key-up must match the Shift state of key-down, otherwise the game
        # sees the release of the wrong note.
        self._ensure_shift(bool(getattr(event, "shift", False)))
        char = getattr(event, "display_char", "") or self._held.get(key, key)
        self._post_char(key, is_down=False, char=char)
        self._held.pop(key, None)

    def beat(self) -> None:
        return None


def make_target(name: str) -> PlaybackTarget:
    """Factory for ``'internal'`` / ``'roblox'`` / anything else."""
    if name in ("roblox", "inject"):
        return RobloxInjector()
    if name in ("internal", "synth"):
        return InternalSynth()
    return NullTarget()
