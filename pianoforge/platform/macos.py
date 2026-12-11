"""macOS integration: Accessibility permission, app bundle paths.

Kept separate from ``core`` so the rest of the app stays testable headless.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "PianoForge"

_UF_HIDDEN = 0x8000  # macOS `hidden` file flag


def is_macos() -> bool:
    return sys.platform == "darwin"


def ensure_qt_plugins_visible() -> None:
    """Clear the macOS ``hidden`` flag on Qt's plugin directory.

    Qt's plugin scanner lists directories with ``QDir``'s default filter, which
    excludes entries carrying the ``hidden`` flag. Some venv creators/extractors
    mark every file (and even the ``.venv`` root) hidden, which makes Qt report
    ``Could not find the Qt platform plugin "cocoa"`` and the app abort before
    showing a window. Clearing the flag on PySide6's plugins lets it always
    start. Safe to call on every launch; a no-op off macOS.
    """
    if not is_macos():
        return
    try:
        import PySide6  # noqa: WPS433 (lazy, optional at import time)
    except ImportError:
        return

    plugins = Path(PySide6.__file__).resolve().parent / "Qt" / "plugins"
    if not plugins.is_dir():
        return

    targets = [plugins]
    try:
        for root, dirs, files in os.walk(plugins):
            targets.extend(Path(root) / name for name in (*dirs, *files))
    except OSError:
        pass

    for target in targets:
        try:
            flags = os.lstat(target).st_flags
        except OSError:
            continue
        if flags & _UF_HIDDEN:
            try:
                os.chflags(target, flags & ~_UF_HIDDEN, follow_symlinks=False)
            except OSError:
                pass


def app_support_dir() -> Path:
    """``~/Library/Application Support/PianoForge`` (created on demand)."""
    path = Path.home() / "Library" / "Application Support" / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def cache_dir() -> Path:
    path = app_support_dir() / "cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def library_dir() -> Path:
    path = app_support_dir() / "Library"
    path.mkdir(parents=True, exist_ok=True)
    return path


def bundle_root() -> Path:
    """Root of the running bundle (``.app/Contents`` inside PyInstaller)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent.parent
    return Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------
# Native "Liquid Glass" / vibrancy
# --------------------------------------------------------------------------
# macOS renders its translucent materials (the frosted blur behind the sidebar,
# Control Center, Spotlight, ...) through ``NSVisualEffectView``. Placing one
# behind the window's content view and letting Qt paint a translucent scrim on
# top gives PianoForge a native glass look without needing Xcode or Swift.


def supports_native_glass() -> bool:
    """Whether the host can render a native macOS glass material."""
    if not is_macos():
        return False
    try:
        import objc  # noqa: F401
        from AppKit import NSVisualEffectView  # noqa: F401
    except Exception:
        return False
    return True


_GLASS_MATERIALS = {
    "window": "NSVisualEffectMaterialUnderWindowBackground",
    "sidebar": "NSVisualEffectMaterialSidebar",
    "hud": "NSVisualEffectMaterialHUDWindow",
}


def apply_window_glass(widget, *, material: str = "window") -> bool:
    """Install a native glass backdrop behind a top-level Qt widget.

    Call this *after* the widget has a native window (i.e. after ``show()``).
    The widget should be translucent (``WA_TranslucentBackground``) so the
    material shows through. Returns ``True`` once a material is installed;
    ``False`` on non-macOS hosts or when PyObjC/AppKit is unavailable, letting
    the caller fall back to an opaque stylesheet.

    Qt draws the whole interface into a single native view, so the material
    must be attached as a *sibling* of that view (inside the window frame,
    ordered below it) — a child view would paint over the entire UI.
    """
    if not is_macos() or widget is None:
        return False
    try:
        import objc
        from AppKit import (
            NSVisualEffectView,
            NSWindowBelow,
        )

        appkit = __import__("AppKit", fromlist=["x"])
    except Exception:
        return False

    try:
        ns_view = objc.objc_object(c_void_p=int(widget.winId()))
    except Exception:
        return False

    try:
        host = ns_view.superview()
        ns_window = ns_view.window()
        if host is None or ns_window is None:
            return False

        ns_window.setOpaque_(False)

        mask = getattr(appkit, "NSViewWidthSizable", 2) | getattr(
            appkit, "NSViewHeightSizable", 16
        )
        effect = NSVisualEffectView.alloc().initWithFrame_(host.bounds())
        effect.setAutoresizingMask_(mask)
        effect.setMaterial_(
            getattr(appkit, _GLASS_MATERIALS.get(material, _GLASS_MATERIALS["window"]))
        )
        effect.setState_(getattr(appkit, "NSVisualEffectStateActive", 1))
        effect.setBlendingMode_(
            getattr(appkit, "NSVisualEffectBlendingModeBehindWindow", 0)
        )
        effect.setWantsLayer_(True)
        # Order it directly *below* the Qt view, so the frosted layer sits
        # behind the interface instead of covering it.
        host.addSubview_positioned_relativeTo_(effect, NSWindowBelow, ns_view)
        widget.setProperty("_pianoforge_glass", effect)
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------
# Accessibility permission (needed for keystroke injection into Roblox)
# --------------------------------------------------------------------------
def is_accessibility_trusted(*, prompt: bool = False) -> bool:
    """Return whether the process may post synthetic events.

    Uses the ApplicationServices framework when available; returns ``False``
    off macOS or when PyObjC is missing.
    """
    if not is_macos():
        return False
    try:
        from ApplicationServices import (  # type: ignore
            AXIsProcessTrusted,
            AXIsProcessTrustedWithOptions,
            kAXTrustedCheckOptionPrompt,
        )
    except ImportError:
        return False

    if not prompt:
        return bool(AXIsProcessTrusted())
    options = {kAXTrustedCheckOptionPrompt: True}
    return bool(AXIsProcessTrustedWithOptions(options))


def accessibility_hint() -> str:
    return (
        "PianoForge needs Accessibility permission to send keystrokes to "
        "Roblox.\nOpen System Settings > Privacy & Security > Accessibility "
        "and enable PianoForge, then try again."
    )
# --------------------------------------------------------------------------
# Setup & dependency check (the "Setup Check" dialog)
# --------------------------------------------------------------------------
ACCESSIBILITY_PANE_URL = (
    "x-apple.systempreferences:"
    "com.apple.preference.security?Privacy_Accessibility"
)
#: One command that installs every optional command-line tool.
YOUTUBE_TOOLS_BREW_COMMAND = "brew install yt-dlp ffmpeg"
YOUTUBE_TOOLS = ("yt-dlp", "ffmpeg")


def accessibility_status(*, trusted: bool | None = None) -> tuple[bool, str]:
    """``(granted, label)`` for the Accessibility permission.

    ``trusted`` is injectable so tests never have to ask the real TCC
    database (which is what makes the check slow and touchy to fake).
    """
    if trusted is None:
        trusted = is_accessibility_trusted()
    if trusted:
        return True, "Granted"
    return False, "Required for Roblox & Global Hotkeys"


def youtube_tools_status(*, found=None) -> dict:
    """Which YouTube download tools exist, and the exact fix if any is missing.

    ``found`` may map a tool name to its path (or ``None``); by default the
    audio pipeline's own resolution is used, so a venv or Homebrew install
    counts exactly as it does for a real download.
    """
    if found is None:
        from ..core.audio_io import _resolve_tool

        found = {name: _resolve_tool(name) for name in YOUTUBE_TOOLS}
    tools = {
        name: (str(found.get(name)) if found.get(name) else None)
        for name in YOUTUBE_TOOLS
    }
    missing = [name for name, path in tools.items() if not path]
    if not missing:
        label = "Installed (yt-dlp, ffmpeg)"
    else:
        label = "Missing: " + ", ".join(missing)
    return {
        "ok": not missing,
        "tools": tools,
        "missing": missing,
        "label": label,
        "command": YOUTUBE_TOOLS_BREW_COMMAND if missing else "",
    }


def open_accessibility_settings(*, opener=None) -> bool:
    """Open System Settings at Privacy & Security > Accessibility."""
    if not is_macos():
        return False
    import subprocess

    run = opener or subprocess.run
    try:
        run(["open", ACCESSIBILITY_PANE_URL], check=False)
    except (OSError, TypeError):  # pragma: no cover - defensive
        return False
    return True


def setup_report(found=None) -> list[dict]:
    """Everything the Setup Check dialog shows, as plain data.

    Each row carries a title, the status label, whether it passed, and an
    optional one-click action so the dialog stays free of platform logic.
    """
    trusted, ax_label = accessibility_status()
    youtube = youtube_tools_status(found=found)
    return [
        {
            "key": "accessibility",
            "title": "Accessibility permission",
            "label": ax_label,
            "ok": trusted,
            "action": "open_accessibility",
            "action_label": "Open Accessibility Settings",
        },
        {
            "key": "youtube",
            "title": "YouTube download tools (yt-dlp & ffmpeg)",
            "label": youtube["label"],
            "ok": youtube["ok"],
            "detail": youtube["tools"],
            "command": youtube["command"],
            "action": "copy_command" if youtube["command"] else "",
            "action_label": "Copy Command" if youtube["command"] else "",
        },
    ]
