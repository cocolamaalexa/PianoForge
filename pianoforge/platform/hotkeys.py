"""System-wide hotkeys for PianoForge using a Quartz event tap.

Qt's ``QShortcut`` only fires while PianoForge owns the keyboard. The game
(Roblox) is usually focused while a macro plays, so the play/stop shortcuts
must be observed globally. A listen-only ``CGEventTap`` does that without
``pynput`` (which resolves characters through Carbon and can abort the
process - see :mod:`pianoforge.platform.capture`).

Every key event PianoForge synthesises is stamped with
:data:`SYNTHETIC_EVENT_MARKER`; the tap ignores those, so playback's own
letters/shifted keys can never trigger a hotkey.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass

from PySide6.QtCore import QObject, QMetaObject, Q_ARG, Qt, Signal, Slot
from PySide6.QtGui import QKeySequence

from ..core import keymap

#: User-data field written on every synthetic playback event. Any 32-bit value
#: works; "PFOR" just makes it obvious in a debugger.
SYNTHETIC_EVENT_MARKER = 0x50464F52

#: ``kCGEventSourceUserData`` (Quartz does not always expose it through PyObjC
#: on older SDKs, so keep the documented value as a fallback).
_SOURCE_USER_DATA_FIELD = 42

_QUARTZ_FLAGS = {
    Qt.ControlModifier: 1 << 20,   # kCGEventFlagMaskCommand (Qt swaps Ctrl/Meta)
    Qt.MetaModifier: 1 << 18,      # kCGEventFlagMaskControl
    Qt.AltModifier: 1 << 19,       # kCGEventFlagMaskAlternate
    Qt.ShiftModifier: 1 << 17,     # kCGEventFlagMaskShift
}
_RELEVANT_FLAGS = (1 << 20) | (1 << 18) | (1 << 19) | (1 << 17)

#: Qt keys whose macOS virtual key code is not simply an ASCII character.
_SPECIAL_VKCODES = {
    Qt.Key_Space: 49,
    Qt.Key_Return: 36,
    Qt.Key_Enter: 76,
    Qt.Key_Escape: 53,
    Qt.Key_Tab: 48,
    Qt.Key_Backspace: 51,
    Qt.Key_Delete: 117,
    Qt.Key_Insert: 114,
    Qt.Key_Home: 115,
    Qt.Key_End: 119,
    Qt.Key_PageUp: 116,
    Qt.Key_PageDown: 121,
    Qt.Key_Left: 123,
    Qt.Key_Right: 124,
    Qt.Key_Down: 125,
    Qt.Key_Up: 126,
    Qt.Key_Minus: 27,
    Qt.Key_Equal: 24,
    Qt.Key_BracketLeft: 33,
    Qt.Key_BracketRight: 30,
    Qt.Key_Backslash: 42,
    Qt.Key_Semicolon: 41,
    Qt.Key_Apostrophe: 39,
    Qt.Key_Comma: 43,
    Qt.Key_Period: 47,
    Qt.Key_Slash: 44,
    Qt.Key_QuoteLeft: 50,
}
#: macOS virtual key codes for F1..F20 (F13+ live on the numeric row of
#: extended keyboards and still arrive through the event tap).
_FUNCTION_KEY_CODES = (
    122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111,
    105, 107, 113, 106, 64, 79, 80, 90,
)
_SPECIAL_VKCODES.update({
    getattr(Qt, f"Key_F{i}"): code
    for i, code in enumerate(_FUNCTION_KEY_CODES, start=1)
})

#: Keys that are safe to bind on their own: they never produce a character in
#: Roblox's piano text field, so they cannot be mistaken for a played note.
#: Function keys, Escape and the navigation cluster are all modifier-free.
_MODIFIER_FREE_KEYS = frozenset({
    Qt.Key_Escape,
    Qt.Key_Delete,
    Qt.Key_Home,
    Qt.Key_End,
    Qt.Key_PageUp,
    Qt.Key_PageDown,
})


def _allows_without_modifier(key: int) -> bool:
    """True for keys that may be bound without Command/Control/Option."""
    return Qt.Key_F1 <= key <= Qt.Key_F20 or key in _MODIFIER_FREE_KEYS


def _qt_key_to_vkcode(key: int) -> int | None:
    """Map a Qt key value to its macOS (US ANSI) virtual key code."""
    if Qt.Key_A <= key <= Qt.Key_Z:
        return keymap.vkcode_for_char(chr(key).lower())
    if Qt.Key_0 <= key <= Qt.Key_9:
        return keymap.vkcode_for_char(chr(key))
    return _SPECIAL_VKCODES.get(key)


@dataclass(frozen=True)
class HotkeyBinding:
    """One shortcut as the Quartz tap needs to see it."""

    name: str
    sequence: str
    keycode: int
    flags: int


def binding_from_sequence(name: str, sequence: str) -> HotkeyBinding | None:
    """Build a :class:`HotkeyBinding` from Qt portable text.

    An empty sequence disables the shortcut. A sequence that cannot be posted
    through Quartz, or that would collide with PianoForge's own shifted piano
    letters, raises :class:`ValueError`.

    Letters, digits and punctuation need Command/Control/Option because they
    are exactly the keys the game piano types with. Function keys, Escape and
    the navigation cluster are modifier-free: they never type a note, so a
    single-key ``F19`` or ``Esc`` is a perfectly safe shortcut.
    """
    seq = QKeySequence(sequence)
    if seq.isEmpty():
        return None
    combo = seq[0]
    keycode = _qt_key_to_vkcode(combo.key())
    if keycode is None:
        raise ValueError("that key cannot be used as a global shortcut")
    flags = 0
    modifiers = combo.keyboardModifiers()
    for modifier, flag in _QUARTZ_FLAGS.items():
        if modifiers & modifier:
            flags |= flag
    has_command_key = bool(flags & ((1 << 20) | (1 << 18) | (1 << 19)))
    if not has_command_key and not _allows_without_modifier(combo.key()):
        raise ValueError(
            "include Command, Control or Option, or use a function key, "
            "Escape, Delete, Home, End, Page Up or Page Down"
        )
    return HotkeyBinding(name=name, sequence=sequence, keycode=keycode, flags=flags)


class GlobalHotkeys(QObject):
    """Watches for registered shortcuts through a Quartz event tap.

    The tap's callback runs on the ``PianoForgeHotkeys`` thread (inside
    ``CFRunLoopRun``) - NOT on the Qt GUI thread. Every notification is
    therefore marshaled onto the main thread before it is emitted: touching
    ``Transport``/``QTimer``/widgets directly from the tap callback (or
    emitting ``triggered`` to a plain-callable receiver, which delivers
    directly) crashed the app natively (``EXC_BAD_ACCESS`` /
    ``QObject::killTimer`` assertions) when F18 paused an active playback.
    """

    triggered = Signal(str)  # binding name
    status = Signal(str)     # human-readable diagnostic

    # ------------------------------------------------- thread-safe emissions
    @Slot(str)
    def _dispatch_triggered(self, name: str) -> None:
        """Re-emit ``triggered`` on the GUI thread (see :meth:`_emit_hotkey`)."""
        self.triggered.emit(name)

    @Slot(str)
    def _dispatch_status(self, message: str) -> None:
        """Re-emit ``status`` on the GUI thread (see :meth:`_emit_status`)."""
        self.status.emit(message)

    def _emit_hotkey(self, name: str) -> None:
        """Emit ``triggered`` from any thread, delivered on the GUI thread.

        The invokeMethod hop guarantees the main thread even for receivers
        that are plain Python callables (which Qt delivers directly, on the
        emitter's thread).
        """
        if threading.current_thread() is threading.main_thread():
            self.triggered.emit(name)
            return
        QMetaObject.invokeMethod(
            self, "_dispatch_triggered", Qt.QueuedConnection, Q_ARG(str, name)
        )

    def _emit_status(self, message: str) -> None:
        """Emit ``status`` from any thread, delivered on the GUI thread."""
        if threading.current_thread() is threading.main_thread():
            self.status.emit(message)
            return
        QMetaObject.invokeMethod(
            self, "_dispatch_status", Qt.QueuedConnection, Q_ARG(str, message)
        )

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._bindings: list[HotkeyBinding] = []
        self._thread: threading.Thread | None = None
        self._tap = None
        self._run_loop = None
        self._quartz = None
        self._callback = None
        self._pressed: set[int] = set()

    # ----------------------------------------------------------------- setup
    def set_bindings(self, bindings: list[HotkeyBinding], *, prompt: bool = False) -> None:
        """Replace the active shortcuts (an empty list stops the tap)."""
        self.stop()
        self._bindings = list(bindings)
        # Don't start the tap at all if there are no bindings configured.
        # This avoids creating a Quartz event tap that would consume resources
        # while providing no functionality.
        if not self._bindings:
            return
        self.start(prompt=prompt)

    def start(self, *, prompt: bool = False) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return True
        from . import macos

        if not macos.is_macos():
            self._emit_status("Global hotkeys are only available on macOS.")
            return False
        # An active event tap needs Accessibility (the same grant Roblox
        # injection uses). Prompt when the user has just saved a binding.
        if not macos.is_accessibility_trusted(prompt=prompt):
            self._emit_status(
                "Global hotkeys need Accessibility permission: "
                "System Settings > Privacy & Security > Accessibility."
            )
            # Still try: a previously granted Input Monitoring permission can
            # let a listen-only tap work even when Accessibility is off.
        thread = threading.Thread(
            target=self._run, name="PianoForgeHotkeys", daemon=True
        )
        self._thread = thread
        thread.start()
        return True

    def stop(self) -> None:
        """Stop the tap and wait briefly for its run loop to unwind."""
        quartz = self._quartz
        tap = self._tap
        loop = self._run_loop
        self._tap = None
        self._run_loop = None
        if quartz is not None:
            if tap is not None:
                try:
                    quartz.CGEventTapEnable(tap, False)
                except Exception:
                    pass
            if loop is not None:
                try:
                    quartz.CFRunLoopStop(loop)
                except Exception:
                    pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._thread = None
        self._pressed.clear()

    # ---------------------------------------------------------- tap thread
    def _run(self) -> None:
        try:
            import Quartz
        except ImportError:
            self._emit_status("Global hotkeys unavailable: Quartz is not installed.")
            return
        self._quartz = Quartz

        # Only listen to KeyDown events for hotkeys. KeyUp is not needed
        # because we only care about the initial press to trigger an action.
        # This reduces callback invocations by ~50% and avoids processing
        # key releases which are irrelevant for shortcut detection.
        key_down = Quartz.kCGEventKeyDown
        mask = Quartz.CGEventMaskBit(key_down)

        tap = self._create_tap(Quartz, mask)
        if tap is None:
            self._emit_status(
                "Global hotkeys could not start - grant Accessibility (or Input "
                "Monitoring) permission to PianoForge, then reopen Settings."
            )
            self._thread = None
            return

        self._tap = tap
        source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        self._run_loop = Quartz.CFRunLoopGetCurrent()
        Quartz.CFRunLoopAddSource(
            self._run_loop, source, Quartz.kCFRunLoopCommonModes
        )
        Quartz.CGEventTapEnable(tap, True)
        self._emit_status("Global hotkeys active.")
        Quartz.CFRunLoopRun()

        # The run loop ended (stop() or tap invalidation). Drop the reference
        # so a later start() can build a fresh tap.
        self._tap = None
        self._run_loop = None
        self._thread = None

    def _create_tap(self, quartz, mask):
        """Try an active tap first, then a listen-only tap."""
        # Keep the Python callback alive for as long as the C tap can call it.
        self._callback = self._tap_callback
        callback = self._callback
        for options in (quartz.kCGEventTapOptionDefault,
                        quartz.kCGEventTapOptionListenOnly):
            try:
                tap = quartz.CGEventTapCreate(
                    quartz.kCGSessionEventTap,
                    quartz.kCGHeadInsertEventTap,
                    options,
                    mask,
                    callback,
                    None,
                )
            except Exception:
                tap = None
            if tap is not None:
                return tap
        return None

    def _tap_callback(self, proxy, type_, event, refcon):
        quartz = self._quartz
        if quartz is None:
            return event
        try:
            if type_ in (quartz.kCGEventTapDisabledByTimeout,
                         quartz.kCGEventTapDisabledByUserInput):
                # macOS disables a slow tap; turn it back on and forget any
                # stuck key state so a missed key-up cannot wedge a shortcut.
                self._pressed.clear()
                if self._tap is not None:
                    quartz.CGEventTapEnable(self._tap, True)
                return event

            # We only registered for KeyDown events, but be defensive.
            if type_ != quartz.kCGEventKeyDown:
                return event

            # A held key emits a stream of auto-repeat KeyDown events. Now that
            # we no longer observe KeyUp, these must be filtered here or the
            # shortcut would keep re-firing while the key is held. macOS flags
            # a repeat with the autorepeat field, so a real press still fires
            # once and a later fresh press fires again.
            repeat_field = getattr(quartz, "kCGKeyboardEventAutorepeat", None)
            if repeat_field is not None:
                try:
                    if int(quartz.CGEventGetIntegerValueField(
                            event, repeat_field)):
                        return event
                except Exception:  # pragma: no cover - defensive
                    pass

            marker = int(quartz.CGEventGetIntegerValueField(
                event,
                getattr(quartz, "kCGEventSourceUserData",
                        _SOURCE_USER_DATA_FIELD),
            ))
            if marker == SYNTHETIC_EVENT_MARKER:
                return event
            # Belt-and-braces: ignore events whose source process is us.
            source_pid = int(quartz.CGEventGetIntegerValueField(
                event,
                getattr(quartz, "kCGEventSourceUnixProcessID", 41),
            ))
            if source_pid and source_pid == os.getpid():
                return event

            keycode = int(quartz.CGEventGetIntegerValueField(
                event, quartz.kCGKeyboardEventKeycode))
            flags = int(quartz.CGEventGetFlags(event)) & _RELEVANT_FLAGS
            for binding in self._bindings:
                if binding.keycode == keycode and binding.flags == flags:
                    self._emit_hotkey(binding.name)
                    break
        except Exception:
            # Never let a diagnostic path take down the event tap.
            pass
        return event
