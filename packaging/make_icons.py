r"""Draws the MSIX tile images and the .exe icon from the same design as the tray icon (n0tch/app.py app_icon).

Run:  .venv\Scripts\python.exe packaging\make_icons.py <output folder>
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter  # noqa: E402

ACCENT = "#4F8BFF"   # the default accent in n0tch/store.py


def draw(size: int) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 128, size / 128)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#0B0B0F"))
    p.drawRoundedRect(QRectF(4, 4, 120, 120), 28, 28)
    p.setBrush(QColor(ACCENT))
    p.drawRoundedRect(QRectF(34, 30, 60, 22), 11, 11)
    p.setBrush(QColor(255, 255, 255, 60))
    p.drawRoundedRect(QRectF(26, 70, 76, 30), 10, 10)
    p.end()
    return img


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "build/Assets")
    out.mkdir(parents=True, exist_ok=True)
    QGuiApplication(sys.argv)
    for name, size in {"Square44x44Logo.png": 44, "Square150x150Logo.png": 150, "StoreLogo.png": 50,
                       "Square44x44Logo.targetsize-256_altform-unplated.png": 256}.items():
        draw(size).save(str(out / name))
    draw(256).save(str(out / "app.ico"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
