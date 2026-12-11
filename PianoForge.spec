# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for PianoForge.app (macOS).

Build with:
    .venv/bin/pyinstaller PianoForge.spec
Result: dist/PianoForge.app
"""

from PyInstaller.utils.hooks import collect_submodules, collect_all

hidden = [
    # Key events are posted through Quartz (PyObjC), never through pynput:
    # pynput resolves characters through Carbon, which can abort the process.
    "Quartz",
    "CoreFoundation",
    "objc",
    *collect_submodules("AppKit"),
]

bp_datas, bp_bins, bp_hid = collect_all("basic_pitch")
cm_datas, cm_bins, cm_hid = collect_all("coremltools")
lr_datas, lr_bins, lr_hid = collect_all("librosa")
pr_datas, pr_bins, pr_hid = collect_all("pkg_resources")
hidden += bp_hid + cm_hid + lr_hid + pr_hid

a = Analysis(
    ["main.py"],
    pathex=["."],
    # yt-dlp is deliberately NOT bundled: the venv shim's shebang embeds the
    # build machine's absolute Python path (a privacy leak in the shipped
    # app, and broken on any other machine). The app resolves yt-dlp through
    # PATH at runtime (see rthook_path.py) - documented as
    # `brew install yt-dlp ffmpeg` in the README and Setup Check.
    binaries=bp_bins + cm_bins + lr_bins + pr_bins,
    # The layered Icon Composer icon, compiled by tools/make_icon.py.  macOS 26+
    # can only re-tint (Dark / Clear / Tinted) an icon that ships as an asset
    # catalogue, so the Dock picks up the user's accent colour from here.
    datas=[("build/icon/Assets.car", ".")] + bp_datas + cm_datas + lr_datas + pr_datas,
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=["rthook_path.py"],
    # Optional heavy engines are lazy-imported; keep the bundle lean.
    excludes=["tkinter", "matplotlib", "torch", "crepe", "pynput"],
    noarchive=False,
)


def _scrub_build_paths(toc):
    """Drop collected caches that embed the build machine's absolute paths.

    Numba's function caches (``*.nbc`` / ``*.nbi``, stored under package
    ``__pycache__`` dirs that ``collect_all`` sweeps in) record paths like
    ``/Users/<you>/PianoForge/.venv/...`` inside the shipped app. Numba
    simply re-JITs on the user's machine without them, so privacy wins and
    nothing is lost.
    """
    return [
        (name, path, kind)
        for (name, path, kind) in toc
        if "__pycache__" not in name and not name.endswith((".nbc", ".nbi"))
    ]


a.datas = _scrub_build_paths(a.datas)
a.binaries = _scrub_build_paths(a.binaries)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PianoForge",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="PianoForge",
)

app = BUNDLE(
    coll,
    name="PianoForge.app",
    icon="PianoForge.icns",
    bundle_identifier="com.pianoforge.app",
    info_plist={
        "CFBundleName": "PianoForge",
        "CFBundleDisplayName": "PianoForge",
        # Points at the layered icon inside Assets.car (the .icns stays as the
        # CFBundleIconFile fallback for macOS 15 and earlier).
        "CFBundleIconName": "PianoForge",
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "11.0",
        "NSAppleEventsUsageDescription":
            "PianoForge sends keyboard input to the game window you choose.",
    },
)
