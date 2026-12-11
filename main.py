"""PianoForge entry point: ``python main.py`` (or the packaged ``PianoForge.app``)."""

from __future__ import annotations

import sys
import traceback


def _log_crash() -> None:
    """Write the traceback to the app-support log so a crash is diagnosable.

    A packaged ``.app`` launched from Finder has no terminal to show a
    traceback in, so a failure would otherwise vanish without a trace.
    """
    try:
        from pianoforge.platform import macos

        path = macos.app_support_dir() / "crash.log"
        path.write_text(traceback.format_exc(), encoding="utf-8")
    except Exception:
        pass


def _apply_icon(app) -> None:
    """Give ``python main.py`` the PianoForge icon instead of Python's.

    Skipped in the packaged app: on macOS ``setWindowIcon`` replaces the Dock
    tile with a static bitmap (``NSApp.applicationIconImage``), which stops
    macOS 26+ from drawing the layered, tintable icon from ``Assets.car``.
    """
    if getattr(sys, "frozen", False):
        return
    try:
        from PySide6.QtGui import QIcon

        from pianoforge.platform import macos

        root = macos.bundle_root()
        for candidate in (root / "Resources" / "PianoForge.icns",
                          root / "PianoForge.icns"):
            if candidate.is_file():
                app.setWindowIcon(QIcon(str(candidate)))
                return
    except Exception:
        pass


def main() -> int:
    from pianoforge.platform import macos

    # Must run before QApplication: Qt's plugin scanner skips files carrying the
    # macOS `hidden` flag, and some venvs mark every entry hidden.
    macos.ensure_qt_plugins_visible()

    from PySide6.QtWidgets import QApplication

    from pianoforge.app import MainWindow
    from pianoforge.app import style as style_module

    app = QApplication(sys.argv)
    app.setApplicationName("PianoForge")
    app.setOrganizationName("PianoForge")
    _apply_icon(app)

    # When the host can render the native macOS glass material, let the window
    # be translucent so the frosted backdrop shows through the theme scrim.
    translucent = macos.supports_native_glass()
    style_module.apply_theme(app, translucent=translucent)

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001 - a crash must still be recorded
        _log_crash()
        raise
