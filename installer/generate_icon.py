"""Generate a crisp multi-resolution Windows 11 .ico (16..256px) in Apple Liquid Glass style."""

from __future__ import annotations

from pathlib import Path
import struct
import sys

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QApplication


def render_icon_png(size: int) -> bytes:
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)

    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    s = float(size)
    pad = s * 0.05
    r = QRectF(pad, pad, s - 2 * pad, s - 2 * pad)
    rad = r.width() * 0.24

    # Apple Obsidian Liquid Glass squircle base
    bg = QLinearGradient(r.left(), r.top(), r.right(), r.bottom())
    bg.setColorAt(0.0, QColor("#1E2430"))
    bg.setColorAt(0.45, QColor("#0E1118"))
    bg.setColorAt(1.0, QColor("#06070B"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg)
    p.drawRoundedRect(r, rad, rad)

    # Subtle Apple System Blue/Green inner glow
    glow = QRadialGradient(QPointF(s * 0.5, s * 0.44), s * 0.46)
    glow.setColorAt(0.0, QColor(48, 209, 88, 72))
    glow.setColorAt(0.55, QColor(10, 132, 255, 36))
    glow.setColorAt(1.0, QColor(0, 0, 0, 0))
    p.setBrush(glow)
    p.drawRoundedRect(r, rad, rad)

    # Top specular sheen
    clip = QPainterPath()
    clip.addRoundedRect(r, rad, rad)
    p.save()
    p.setClipPath(clip)
    sheen = QLinearGradient(r.left(), r.top(), r.left(), r.top() + r.height() * 0.44)
    sheen.setColorAt(0.0, QColor(255, 255, 255, 42))
    sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.setBrush(sheen)
    p.drawRect(QRectF(r.left(), r.top(), r.width(), r.height() * 0.44))
    p.restore()

    # Directional glass rim
    rim = QLinearGradient(r.left(), r.top(), r.right(), r.bottom())
    rim.setColorAt(0.0, QColor(255, 255, 255, 135))
    rim.setColorAt(0.4, QColor(255, 255, 255, 32))
    rim.setColorAt(1.0, QColor(48, 209, 88, 125))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(rim, max(1.0, s * 0.022)))
    p.drawRoundedRect(r.adjusted(s * 0.012, s * 0.012, -s * 0.012, -s * 0.012), rad, rad)

    # Crisp SF-Symbol Face ID glyph
    cx, cy = s * 0.5, s * 0.5
    h = s * 0.255
    c = h * 0.42
    cr = h * 0.28
    lw = max(1.4, s * 0.052)
    p.setPen(
        QPen(
            QColor("#F5F5F7"),
            lw,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
        path = QPainterPath()
        xe, ye = cx + sx * h, cy + sy * h
        path.moveTo(xe - sx * c, ye)
        path.lineTo(xe - sx * cr, ye)
        path.quadTo(xe, ye, xe, ye - sy * cr)
        path.lineTo(xe, ye - sy * c)
        p.drawPath(path)

    # Eyes, J-nose, smile in luminous Apple Emerald/White
    p.setPen(
        QPen(
            QColor("#30D158"),
            max(1.2, lw * 0.92),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    p.drawLine(QPointF(cx - h * 0.34, cy - h * 0.26), QPointF(cx - h * 0.34, cy - h * 0.04))
    p.drawLine(QPointF(cx + h * 0.34, cy - h * 0.26), QPointF(cx + h * 0.34, cy - h * 0.04))
    nose = QPainterPath()
    nose.moveTo(cx, cy - h * 0.22)
    nose.lineTo(cx, cy + h * 0.09)
    nose.quadTo(cx, cy + h * 0.17, cx - h * 0.11, cy + h * 0.17)
    p.drawPath(nose)
    p.drawArc(QRectF(cx - h * 0.33, cy + h * 0.10, h * 0.66, h * 0.34), 205 * 16, 130 * 16)
    p.end()

    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def build_ico(out_path: Path) -> None:
    sizes = [16, 24, 32, 48, 64, 128, 256]
    pngs = [render_icon_png(sz) for sz in sizes]

    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = bytearray()
    for sz, data in zip(sizes, pngs):
        b_sz = 0 if sz >= 256 else sz
        entries += struct.pack("<BBBBHHII", b_sz, b_sz, 0, 0, 1, 32, len(data), offset)
        offset += len(data)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(header + bytes(entries) + b"".join(pngs))


if __name__ == "__main__":
    app = QApplication(sys.argv)
    out = Path(__file__).resolve().parent / "facelock.ico"
    build_ico(out)
    print(f"Generated {out} ({out.stat().st_size} bytes)")
