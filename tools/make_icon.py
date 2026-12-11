"""Generate the PianoForge app icon.

Two flavours of the same artwork are produced:

``PianoForge.icns``
    The classic macOS icon: a rounded square containing a piano keyboard lit
    from below by a forge glow.  Used on macOS 15 and earlier, and as the
    ``CFBundleIconFile`` fallback.

``PianoForge.icon``
    An *Icon Composer* bundle (macOS 26+).  It carries the artwork as separate
    layers on top of a system-drawn glass container, which is what lets macOS
    re-render the icon in the Dark / Clear / **Tinted** icon styles.  A legacy
    ``.icns`` cannot be tinted, so on macOS 26+ only the ``.icon`` bundle
    follows the user's accent colour.

``actool`` compiles the bundle into ``Assets.car`` (plus a flattened ``.icns``
fallback); ``PianoForge.spec`` ships that ``Assets.car`` and points
``CFBundleIconName`` at it.

Run:
    .venv/bin/python tools/make_icon.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]

# macOS app-icon geometry: the artwork is a 824x824 rounded square with a
# 185.4pt corner radius, centred in a 1024x1024 canvas.
CANVAS = 1024
ART = 824
RADIUS = 185.4
MARGIN = (CANVAS - ART) / 2

# The palette follows the in-app theme (style.py).
TOP = QColor("#25252c")
BOTTOM = QColor("#0d0d11")
KEY_LIGHT = QColor("#f4f4f6")
KEY_DARK = QColor("#17171b")
EMBER = QColor("#ff6a1a")
EMBER_HOT = QColor("#ffb454")
EMBER_DEEP = QColor("#c22c05")

# The container colour of the layered icon.  macOS derives the glass gradient
# and the specular highlight from this single colour.
CONTAINER = "#25252c"
CONTAINER_DARK = "#141419"

# The keyboard: how many white keys, and where it sits inside the artwork.
WHITE_KEYS = 14

# Icon Composer artboard: the system draws the container full-bleed, so the
# layers use the whole 1024x1024 canvas.
LAYER_KEYS = QRectF(108, 452, 808, 372)
LAYER_GLOW_CENTRE = QPointF(512, 838)
LAYER_GLOW_RADIUS = 430.0


def _rounded_rect() -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(
        QRectF(MARGIN, MARGIN, ART, ART), RADIUS, RADIUS
    )
    return path


def _keyboard_rect() -> QRectF:
    """The keyboard sits in the lower-middle of the artwork."""
    left = MARGIN + 78
    width = ART - 156
    top = MARGIN + 300
    height = 372
    return QRectF(left, top, width, height)


def _draw_background(painter: QPainter) -> None:
    body = QLinearGradient(0, MARGIN, 0, MARGIN + ART)
    body.setColorAt(0.0, TOP)
    body.setColorAt(1.0, BOTTOM)
    painter.fillPath(_rounded_rect(), QBrush(body))

    # A hairline top highlight, so the icon reads as a physical object.
    painter.setPen(QColor(255, 255, 255, 26))
    painter.drawPath(_rounded_rect())


def _draw_ember_glow(
    painter: QPainter,
    centre: QPointF,
    radius: float,
    clip: QPainterPath | None = None,
) -> None:
    """The forge: heat rising from behind the keyboard."""
    glow = QRadialGradient(centre, radius)
    glow.setColorAt(0.0, QColor(255, 122, 30, 150))
    glow.setColorAt(0.35, QColor(255, 96, 20, 70))
    glow.setColorAt(0.7, QColor(190, 40, 8, 22))
    glow.setColorAt(1.0, QColor(0, 0, 0, 0))

    painter.save()
    if clip is not None:
        painter.setClipPath(clip)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QBrush(glow))
    painter.drawEllipse(centre, radius, radius)
    painter.restore()


def _draw_keyboard(painter: QPainter, keys: QRectF) -> None:
    white_w = keys.width() / WHITE_KEYS
    black_w = white_w * 0.58
    black_h = keys.height() * 0.60

    # --- white keys -------------------------------------------------------
    clip = QPainterPath()
    clip.addRoundedRect(keys, 14, 14)

    painter.save()
    painter.setClipPath(clip)

    key_grad = QLinearGradient(0, keys.top(), 0, keys.bottom())
    key_grad.setColorAt(0.0, KEY_LIGHT)
    key_grad.setColorAt(0.62, QColor("#e2e2e6"))
    key_grad.setColorAt(1.0, QColor("#c9c9cf"))
    painter.fillRect(keys, QBrush(key_grad))

    # The heat: the lower part of every key glows, as if it were being forged.
    heat = QLinearGradient(0, keys.top(), 0, keys.bottom())
    heat.setColorAt(0.0, QColor(255, 106, 26, 0))
    heat.setColorAt(0.55, QColor(255, 122, 30, 40))
    heat.setColorAt(0.82, QColor(255, 150, 60, 150))
    heat.setColorAt(1.0, QColor(255, 196, 120, 235))
    painter.fillRect(keys, QBrush(heat))

    # Key separators.
    painter.setPen(QColor(0, 0, 0, 70))
    for i in range(1, WHITE_KEYS):
        x = keys.left() + i * white_w
        painter.drawLine(QPointF(x, keys.top()), QPointF(x, keys.bottom()))

    painter.restore()

    # --- black keys -------------------------------------------------------
    # The classic piano pattern: C, D, E, F, G, A, B -> gaps after E and A.
    black_after = {0, 1, 3, 4, 5}
    painter.setPen(Qt.NoPen)
    for i in range(WHITE_KEYS - 1):
        if i not in black_after:
            continue
        x = keys.left() + (i + 1) * white_w - black_w / 2
        rect = QRectF(x, keys.top(), black_w, black_h)

        grad = QLinearGradient(0, rect.top(), 0, rect.bottom())
        grad.setColorAt(0.0, KEY_DARK)
        grad.setColorAt(0.70, QColor("#232329"))
        grad.setColorAt(1.0, QColor(255, 130, 40, 255))
        painter.setBrush(QBrush(grad))
        painter.drawRoundedRect(rect, 8, 8)

    # --- the frame --------------------------------------------------------
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QColor(0, 0, 0, 120))
    painter.drawRoundedRect(keys, 14, 14)


def _draw_embers(painter: QPainter, keys: QRectF) -> None:
    """A few sparks lifting off the top of the keyboard."""
    sparks = (
        (0.22, 0.62, 13.0, 0.85),
        (0.47, 0.70, 8.5, 0.70),
        (0.71, 0.66, 11.0, 0.80),
        (0.86, 0.74, 6.5, 0.60),
    )
    for fx, fy, radius, alpha in sparks:
        cx = keys.left() + keys.width() * fx
        cy = keys.top() - keys.height() * (fy - 0.5) * 0.9
        glow = QRadialGradient(QPointF(cx, cy), radius * 3.4)
        glow.setColorAt(0.0, QColor(255, 180, 90, int(210 * alpha)))
        glow.setColorAt(0.4, QColor(255, 122, 30, int(90 * alpha)))
        glow.setColorAt(1.0, QColor(255, 106, 26, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(glow))
        painter.drawEllipse(QPointF(cx, cy), radius * 3.4, radius * 3.4)


def render(size: int) -> QImage:
    """The classic, self-contained macOS icon."""
    image = QImage(size, size, QImage.Format_ARGB32)
    image.fill(Qt.transparent)

    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.scale(size / CANVAS, size / CANVAS)

    keys = _keyboard_rect()
    _draw_background(painter)
    _draw_ember_glow(
        painter, QPointF(keys.center().x(), keys.bottom() + 40), ART * 0.62,
        clip=_rounded_rect(),
    )
    _draw_keyboard(painter, keys)
    _draw_embers(painter, keys)

    painter.end()
    return image


def render_layer(size: int = CANVAS) -> QImage:
    """A transparent Icon Composer layer (the forge glow)."""
    image = QImage(size, size, QImage.Format_ARGB32)
    image.fill(Qt.transparent)

    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.scale(size / CANVAS, size / CANVAS)
    _draw_ember_glow(painter, LAYER_GLOW_CENTRE, LAYER_GLOW_RADIUS)
    painter.end()
    return image


def render_keys(size: int = CANVAS) -> QImage:
    """A transparent Icon Composer layer (the piano keyboard)."""
    image = QImage(size, size, QImage.Format_ARGB32)
    image.fill(Qt.transparent)

    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.scale(size / CANVAS, size / CANVAS)
    _draw_keyboard(painter, LAYER_KEYS)
    _draw_embers(painter, LAYER_KEYS)
    painter.end()
    return image


def _srgb(hex_color: str) -> str:
    """'#rrggbb' -> the 'srgb:r,g,b,a' encoding Icon Composer uses."""
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return f"srgb:{r:.5f},{g:.5f},{b:.5f},1.00000"


def write_icon_bundle(bundle: Path) -> None:
    """Write the Icon Composer bundle (``icon.json`` + ``Assets/``)."""
    assets = bundle / "Assets"
    if bundle.exists():
        shutil.rmtree(bundle)
    assets.mkdir(parents=True)

    render_layer().save(str(assets / "glow.png"), "PNG")
    render_keys().save(str(assets / "keyboard.png"), "PNG")

    # An Icon Composer manifest holds only layer groups: actool renders every
    # size (and the Dark / Clear / Tinted variants) from these layers itself.
    manifest = {
        "fill": {"automatic-gradient": _srgb(CONTAINER)},
        "fill-specializations": [
            {"value": {"automatic-gradient": _srgb(CONTAINER)}},
            {"appearance": "dark", "value": {"automatic-gradient": _srgb(CONTAINER_DARK)}},
        ],
        "groups": [
            {
                "name": "Forge Glow",
                "layers": [{"image-name": "glow.png", "name": "glow"}],
            },
            {
                "name": "Keyboard",
                "layers": [{"image-name": "keyboard.png", "name": "keyboard"}],
            },
        ],
        "supported-platforms": {"squares": ["macOS"]},
    }
    (bundle / "icon.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )


def compile_icon_bundle(bundle: Path, outdir: Path) -> Path:
    """Compile the bundle with actool; returns the compiled Assets.car.

    ``--app-icon`` must be the ``.icon`` bundle's name (``PianoForge``), the
    same value as ``CFBundleIconName`` in the spec. With any other name actool
    still writes the layers but registers no app icon, and macOS 26+ falls
    back to the untinted ``.icns``.
    """
    icon_name = bundle.stem
    if outdir.exists():
        shutil.rmtree(outdir)
    outdir.mkdir(parents=True)

    result = subprocess.run(
        [
            "xcrun", "actool", str(bundle),
            "--compile", str(outdir),
            "--output-format", "human-readable-text",
            "--notices", "--warnings", "--errors",
            "--output-partial-info-plist", str(outdir / "partial.plist"),
            "--app-icon", icon_name,
            "--include-all-app-icons",
            "--enable-on-demand-resources", "NO",
            "--development-region", "en",
            "--target-device", "mac",
            "--minimum-deployment-target", "26.0",
            "--platform", "macosx",
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SystemExit(f"actool failed: {result.stderr.strip()}")
    car = outdir / "Assets.car"
    if not car.exists():
        raise SystemExit("actool did not produce Assets.car")
    if f"<string>{icon_name}</string>" not in (outdir / "partial.plist").read_text():
        raise SystemExit(f"actool did not register the '{icon_name}' app icon")
    return car


def main() -> int:
    app = QApplication(sys.argv)  # QPainter needs a QGuiApplication

    iconset = ROOT / "PianoForge.iconset"
    iconset.mkdir(exist_ok=True)

    master = render(CANVAS)
    variants = {
        "icon_16x16.png": 16,
        "icon_16x16@2x.png": 32,
        "icon_32x32.png": 32,
        "icon_32x32@2x.png": 64,
        "icon_128x128.png": 128,
        "icon_128x128@2x.png": 256,
        "icon_256x256.png": 256,
        "icon_256x256@2x.png": 512,
        "icon_512x512.png": 512,
        "icon_512x512@2x.png": 1024,
    }
    for name, size in variants.items():
        if size == CANVAS:
            image = master
        else:
            image = master.scaled(
                size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
        if not image.save(str(iconset / name), "PNG"):
            raise SystemExit(f"could not write {name}")

    icns = ROOT / "PianoForge.icns"
    result = subprocess.run(
        ["iconutil", "-c", "icns", str(iconset), "-o", str(icns)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SystemExit(f"iconutil failed: {result.stderr.strip()}")
    print(f"wrote {icns} ({icns.stat().st_size / 1024:.0f} KB)")

    bundle = ROOT / "PianoForge.icon"
    write_icon_bundle(bundle)
    car = compile_icon_bundle(bundle, ROOT / "build" / "icon")
    print(f"wrote {bundle}")
    print(f"wrote {car} ({car.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
