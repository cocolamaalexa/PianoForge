"""Running the test suite must never touch the real user library.

A past version of the memory tests imported dummy songs ("big", "small",
"tiny"...) straight into ``~/Library/Application Support/PianoForge/``,
mixing throwaway 10-note scores in with real imported music. Two layers
guard against that now:

1. ``conftest._isolated_app_support`` (autouse) points every test at a
   throwaway app-support folder - the import library via
   ``PIANOFORGE_LIBRARY`` and ``settings.json``/the download cache via
   ``macos.app_support_dir``.
2. The test below runs a real nested pytest session and asserts the real
   folder is byte-for-byte untouched, so the guard itself cannot rot
   silently.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

#: The real folder, resolved the same way the app resolves it (deliberately
#: NOT through library.default_library_root / macos.app_support_dir - those
#: are what the isolation fixture redirects).
REAL_APP_SUPPORT = Path.home() / "Library" / "Application Support" / "PianoForge"


def _snapshot() -> list[tuple[str, bool, int, int]] | None:
    """(relative path, is_dir, size, mtime_ns) for everything in the folder."""
    if not REAL_APP_SUPPORT.exists():
        return None
    entries = []
    for path in sorted(REAL_APP_SUPPORT.rglob("*")):
        try:
            stat = path.stat()
        except OSError:  # pragma: no cover - raced with an external change
            continue
        entries.append(
            (str(path.relative_to(REAL_APP_SUPPORT)), path.is_dir(),
             stat.st_size, stat.st_mtime_ns)
        )
    return entries


def test_pytest_leaves_the_real_app_support_folder_untouched():
    """A nested full run of the library-writing tests must change nothing."""
    before = _snapshot()

    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_memory_footprint.py",
         "-q", "--no-header"],
        cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=300,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    after = _snapshot()
    if before is None:
        # The user has no real folder yet; the nested run must not have
        # created one (conftest redirects every write to pytest tmp dirs).
        assert after is None, (
            "running pytest created " + str(REAL_APP_SUPPORT)
        )
        return
    assert after == before, (
        "running pytest changed the real app-support folder: "
        + "\n".join(
            f"{b!r} -> {a!r}" for b, a in zip(before, after) if b != a
        )
    )


def test_the_isolation_fixture_redirects_every_write_path(tmp_path):
    """Both write paths point into the test's tmp folder, not the real one."""
    from pianoforge.core import library
    from pianoforge.platform import macos

    assert library.default_library_root() == tmp_path / "Library"
    assert macos.app_support_dir() == tmp_path / "appsupport"
    assert str(REAL_APP_SUPPORT) not in str(library.default_library_root())
    assert str(REAL_APP_SUPPORT) not in str(macos.app_support_dir())
