import os
import sys
from pathlib import Path

# Ensure the project root is importable as ``pianoforge`` when running pytest.
sys.path.insert(0, os.path.dirname(__file__))

# The UI-behaviour tests create real Qt widgets. Use the offscreen platform so
# they are deterministic and never steal focus (or need a display) in CI.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_app_support(tmp_path, monkeypatch):
    """Keep pytest off the real ``~/Library/Application Support/PianoForge``.

    Every test runs against a throwaway app-support folder: the import
    library via ``PIANOFORGE_LIBRARY`` (read per call by
    ``library.default_library_root``) and ``settings.json`` plus the download
    cache via ``macos.app_support_dir``. A test that forgets ``tmp_path`` can
    therefore never create dummy songs in (or otherwise touch) the user's
    real library - a past version of the memory tests did exactly that.
    """

    def fake_app_support() -> Path:
        path = tmp_path / "appsupport"
        path.mkdir(parents=True, exist_ok=True)
        return path

    from pianoforge.platform import macos  # noqa: E402

    monkeypatch.setenv("PIANOFORGE_LIBRARY", str(tmp_path / "Library"))
    monkeypatch.setattr(macos, "app_support_dir", fake_app_support)
    yield


@pytest.fixture(scope="session")
def qapp():
    """A single QApplication shared by every widget test."""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    return app
