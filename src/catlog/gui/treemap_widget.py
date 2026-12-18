"""Treemap drawing widget. Color = score, faded = unverified, dashed border = low confidence."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QTextOption
from PySide6.QtWidgets import QWidget

from ..layout import squarify

ALPHA = {"verified": 255, "unverified": 150, "rejected": 50}


def score_color(score: float | None, status: str = "unverified") -> QColor:
    if score is None:
        col = QColor(150, 150, 150)
    else:
        hue = int(max(0.0, min(100.0, score)) * 1.2)      # 0 = red ... 120 = green
        col = QColor.fromHsv(hue, 190, 215)
    col.setAlpha(ALPHA.get(status, 150))
    return col


class TreemapWidget(QWidget):
    itemClicked = Signal(object)          # emits the item's key

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._items: list[dict[str, Any]] = []
        self._rects: list[tuple[QRectF, dict[str, Any]]] = []
        self._hovered_key: Any = None
        self._selected_key: Any = None
        self.setMinimumSize(220, 160)
        self.setMouseTracking(True)

    def set_items(self, items: list[dict[str, Any]]) -> None:
        self._items = items
        self._relayout()
        self.update()

    def set_selected_key(self, key: Any) -> None:
        if self._selected_key != key:
            self._selected_key = key
            self.update()

    def rect_count(self) -> int:
        return len(self._rects)

    def _relayout(self) -> None:
        by_key = {i["key"]: i for i in self._items}
        sized = [(i["key"], max(i["size"], 1)) for i in self._items]
        self._rects = [
            (QRectF(x, y, w, h), by_key[k]) for k, x, y, w, h in squarify(sized, 0, 0, self.width(), self.height())
        ]

    def resizeEvent(self, event) -> None:      # noqa: N802 (Qt naming)
        self._relayout()
        super().resizeEvent(event)

    def item_at(self, pos) -> dict[str, Any] | None:
        for rect, item in self._rects:
            if rect.contains(pos):
                return item
        return None

    def mousePressEvent(self, event) -> None:  # noqa: N802
        item = self.item_at(event.position())
        if item is not None:
            self._selected_key = item["key"]
            self.update()
            self.itemClicked.emit(item["key"])

    def mouseMoveEvent(self, event) -> None:   # noqa: N802
        item = self.item_at(event.position())
        new_key = item["key"] if item is not None else None
        if new_key != self._hovered_key:
            self._hovered_key = new_key
            self.update()
        if item is None:
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.setToolTip("")
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            score = "unscored" if item["score"] is None else f"{item['score']:.1f}"
            self.setToolTip(f"{item['label']}\nscore {score}, {item.get('confidence') or '-'} confidence, {item['status']}\nClick to inspect")

    def leaveEvent(self, event) -> None:       # noqa: N802
        if self._hovered_key is not None:
            self._hovered_key = None
            self.update()
        self.setCursor(Qt.CursorShape.ArrowCursor)
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:       # noqa: N802
        p = QPainter(self)
        try:
            p.fillRect(self.rect(), self.palette().window())
            opt = QTextOption(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            opt.setWrapMode(QTextOption.WrapMode.NoWrap)
            fm = p.fontMetrics()
            for rect, item in self._rects:
                p.fillRect(rect, score_color(item["score"], item.get("status", "unverified")))
                is_active = item["key"] in (self._hovered_key, self._selected_key)
                if is_active:
                    pen = QPen(QColor(255, 255, 255, 230), 2.0)
                else:
                    pen = QPen(QColor(40, 40, 40))
                pen.setStyle(Qt.PenStyle.DashLine if item.get("confidence") == "low" else Qt.PenStyle.SolidLine)
                p.setPen(pen)
                p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))
                if rect.width() > 60 and rect.height() > 18:
                    p.setPen(QColor(20, 20, 20))
                    text = fm.elidedText(item["label"], Qt.TextElideMode.ElideRight, int(rect.width()) - 8)
                    p.drawText(rect.adjusted(4, 2, -4, -2), text, opt)
        finally:
            p.end()
