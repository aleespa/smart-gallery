"""Build smart_gallery/gui/resources/app_icon.ico from the icon's SVGs.

Each size is drawn from vector, not scaled down from 256 px: 16-24 px use
app_icon_small.svg, the rest app_icon.svg. Every entry is stored as PNG,
which Windows Vista and later read.

Run from the repository root:
    uv run --extra gui python packaging/make_icon.py
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

RESOURCES = Path(__file__).resolve().parents[1] / "smart_gallery" / "gui" / "resources"
SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
SMALL_UP_TO = 24


def render_png(svg: Path, size: int) -> bytes:
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(str(svg)).render(painter, QRectF(0, 0, size, size))
    painter.end()
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data)


def write_ico(path: Path, images: list[tuple[int, bytes]]) -> None:
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = len(header) + 16 * len(images)
    entries, blobs = b"", b""
    for size, png in images:
        dim = 0 if size >= 256 else size  # 0 means 256 in an ICONDIRENTRY
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset)
        blobs += png
        offset += len(png)
    path.write_bytes(header + entries + blobs)


def main() -> None:
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)  # noqa: F841
    images = []
    for size in SIZES:
        name = "app_icon_small.svg" if size <= SMALL_UP_TO else "app_icon.svg"
        images.append((size, render_png(RESOURCES / name, size)))
    out = RESOURCES / "app_icon.ico"
    write_ico(out, images)
    print(f"Wrote {out} ({', '.join(str(s) for s, _ in images)} px)")


if __name__ == "__main__":
    main()
