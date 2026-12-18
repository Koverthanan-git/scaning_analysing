"""Lightweight crisp QPainter icons so Explorer trees and toolbar buttons look native without external icon packs."""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap


def _canvas(size: int = 18) -> tuple[QPixmap, QPainter]:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    return pm, p


def _folder_path(x: float, y: float, w: float, h: float) -> QPainterPath:
    path = QPainterPath()
    tab_w = w * 0.42
    tab_h = h * 0.22
    path.moveTo(x + 1.5, y + tab_h)
    path.lineTo(x + 1.5, y + 1.5)
    path.lineTo(x + tab_w, y + 1.5)
    path.lineTo(x + tab_w + 2.0, y + tab_h)
    path.lineTo(x + w - 1.5, y + tab_h)
    path.lineTo(x + w - 1.5, y + h - 1.5)
    path.lineTo(x + 1.5, y + h - 1.5)
    path.closeSubpath()
    return path


@lru_cache(maxsize=64)
def folder_icon(open_state: bool = False, color_hex: str = "#60a5fa") -> QIcon:
    pm, p = _canvas(18)
    try:
        col = QColor(color_hex)
        fill = QColor(col.red(), col.green(), col.blue(), 65 if open_state else 45)
        p.setPen(QPen(col, 1.4))
        p.setBrush(fill)
        p.drawPath(_folder_path(1, 2, 16, 14))
        if open_state:
            p.drawLine(QPointF(3, 8.5), QPointF(15, 8.5))
    finally:
        p.end()
    return QIcon(pm)


@lru_cache(maxsize=8)
def browse_folder_icon() -> QIcon:
    return folder_icon(open_state=True, color_hex="#fbbf24")


@lru_cache(maxsize=8)
def folder_plus_icon() -> QIcon:
    """Folder with a crisp '+' badge (matches Create New Folder action)."""
    pm, p = _canvas(20)
    try:
        col = QColor("#e5e7eb")
        p.setPen(QPen(col, 1.4))
        p.setBrush(QColor(229, 231, 235, 30))
        p.drawPath(_folder_path(1, 2, 15, 13))
        # Green '+' badge at bottom-right
        p.setBrush(QColor("#22c55e"))
        p.setPen(QPen(QColor("#14532d"), 1.0))
        p.drawEllipse(QRectF(10.5, 10.5, 8.5, 8.5))
        p.setPen(QPen(Qt.GlobalColor.white, 1.6))
        p.drawLine(QPointF(14.75, 12.4), QPointF(14.75, 17.1))
        p.drawLine(QPointF(12.4, 14.75), QPointF(17.1, 14.75))
    finally:
        p.end()
    return QIcon(pm)


@lru_cache(maxsize=8)
def drive_icon() -> QIcon:
    pm, p = _canvas(18)
    try:
        col = QColor("#93c5fd")
        p.setPen(QPen(col, 1.4))
        p.setBrush(QColor(147, 197, 253, 35))
        p.drawRoundedRect(QRectF(2, 4, 14, 10), 2.5, 2.5)
        p.drawLine(QPointF(2, 10.5), QPointF(16, 10.5))
        p.setBrush(QColor("#22c55e"))
        p.drawEllipse(QRectF(12.5, 11.7, 2.2, 2.2))
    finally:
        p.end()
    return QIcon(pm)


_EXT_COLORS = {
    "py": ("#2dd4bf", "Py"),
    "js": ("#facc15", "JS"),
    "ts": ("#38bdf8", "TS"),
    "jsx": ("#38bdf8", "JX"),
    "tsx": ("#38bdf8", "TX"),
    "json": ("#fbbf24", "{}"),
    "toml": ("#fb923c", "T"),
    "yaml": ("#fb923c", "Y"),
    "yml": ("#fb923c", "Y"),
    "md": ("#60a5fa", "M"),
    "txt": ("#9ca3af", "T"),
    "pdf": ("#f87171", "PDF"),
    "png": ("#c084fc", "IMG"),
    "jpg": ("#c084fc", "IMG"),
    "jpeg": ("#c084fc", "IMG"),
    "svg": ("#e879f9", "SVG"),
    "mp4": ("#fb7185", "VID"),
    "mov": ("#fb7185", "VID"),
    "mkv": ("#fb7185", "VID"),
    "mp3": ("#34d399", "AUD"),
    "wav": ("#34d399", "AUD"),
    "zip": ("#94a3b8", "ZIP"),
    "tar": ("#94a3b8", "TAR"),
    "gz": ("#94a3b8", "GZ"),
    "dmg": ("#f59e0b", "DMG"),
    "csv": ("#4ade80", "CSV"),
    "ipynb": ("#fb923c", "NB"),
}


@lru_cache(maxsize=128)
def file_icon(ext: str) -> QIcon:
    low = (ext or "").lower().lstrip(".")
    color_hex, tag = _EXT_COLORS.get(low, ("#9ca3af", (low[:3].upper() if low else "")))
    pm, p = _canvas(18)
    try:
        col = QColor(color_hex)
        p.setPen(QPen(col, 1.3))
        p.setBrush(QColor(col.red(), col.green(), col.blue(), 32))
        doc = QPainterPath()
        doc.moveTo(3, 1.5)
        doc.lineTo(11.5, 1.5)
        doc.lineTo(15, 5)
        doc.lineTo(15, 16.5)
        doc.lineTo(3, 16.5)
        doc.closeSubpath()
        p.drawPath(doc)
        p.drawLine(QPointF(11.5, 1.5), QPointF(11.5, 5))
        p.drawLine(QPointF(11.5, 5), QPointF(15, 5))
        if tag:
            font = QFont()
            font.setPointSize(6 if len(tag) >= 3 else 7)
            font.setBold(True)
            p.setFont(font)
            p.setPen(col)
            p.drawText(QRectF(3, 6.5, 12, 9), Qt.AlignmentFlag.AlignCenter, tag[:3])
    finally:
        p.end()
    return QIcon(pm)
