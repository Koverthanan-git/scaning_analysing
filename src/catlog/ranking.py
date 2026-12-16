"""Stage 5: ranking and the keep-copy rule (both mirror TreeMap's behaviour)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

MEANINGFULLY_LARGER = 1.1   # an older copy is kept only if strictly more than 10% larger


@dataclass(frozen=True)
class Copy:
    id: int
    mtime: int | None
    size: int


def pick_keeper(copies: Iterable[Copy]) -> Copy:
    """Keep the newest copy unless an older one is strictly more than 10% larger."""
    items = list(copies)
    if not items:
        raise ValueError("no copies")
    newest = max(items, key=lambda c: (c.mtime or 0, -c.id))
    bigger = [c for c in items if c is not newest and c.size > newest.size * MEANINGFULLY_LARGER]
    if bigger:
        return max(bigger, key=lambda c: (c.size, c.mtime or 0, -c.id))
    return newest


def rank_key(score: float | None, size: int, path: str) -> tuple:
    """Highest score first; unscored last; ties by size (large first) then path."""
    return (score is None, -(score or 0.0), -size, path)


def rank_projects(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda r: rank_key(r.get("score"), r.get("total_size", 0), r.get("rel_path", "")))
