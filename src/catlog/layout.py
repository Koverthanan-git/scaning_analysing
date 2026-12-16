"""Squarified treemap layout. Pure Python, no Qt, so it is easy to test and to port."""
from __future__ import annotations

from typing import Hashable, Sequence


def _worst(row: Sequence[float], side: float) -> float:
    s = sum(row)
    return max(side * side * max(row) / (s * s), (s * s) / (side * side * min(row)))


def squarify(
    items: Sequence[tuple[Hashable, float]], x: float, y: float, w: float, h: float
) -> list[tuple[Hashable, float, float, float, float]]:
    """items: (key, size). Returns (key, x, y, w, h) with each area proportional to its size."""
    items = sorted(((k, float(s)) for k, s in items if s > 0), key=lambda t: -t[1])
    if not items or w <= 0 or h <= 0:
        return []
    scale = w * h / sum(s for _, s in items)
    areas = [(k, s * scale) for k, s in items]
    out: list[tuple[Hashable, float, float, float, float]] = []
    while areas:
        side = min(w, h)
        n = 1
        while n < len(areas) and _worst([a for _, a in areas[: n + 1]], side) <= _worst([a for _, a in areas[:n]], side):
            n += 1
        row, areas = areas[:n], areas[n:]
        row_area = sum(a for _, a in row)
        if w >= h:                     # column on the left
            rw = row_area / h
            cy = y
            for k, a in row:
                rh = a / rw
                out.append((k, x, cy, rw, rh))
                cy += rh
            x += rw
            w -= rw
        else:                          # row on top
            rh = row_area / w
            cx = x
            for k, a in row:
                rw2 = a / rh
                out.append((k, cx, y, rw2, rh))
                cx += rw2
            y += rh
            h -= rh
    return out
