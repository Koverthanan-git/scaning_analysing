"""Stage 8: learn from human decisions.

When a project is verified (important) or rejected (not important), every signal of its best output
file is checked: did it point the same way as the human? Signals that keep agreeing get more weight;
signals that keep disagreeing get less:  new_weight = base_weight * (0.5 + hit_rate)
"""
from __future__ import annotations

import json
from typing import Mapping

from .db import Database

MIN_SAMPLES = 10


def record_review(db: Database, project_id: int, important: bool) -> int:
    """Update signal statistics from one human decision. Returns number of signals recorded."""
    row = db.one("SELECT breakdown FROM projects WHERE id = ?", (project_id,))
    if row is None or not row["breakdown"]:
        return 0
    best_id = json.loads(row["breakdown"]).get("best_file_id")
    if best_id is None:
        return 0
    frow = db.one("SELECT breakdown FROM files WHERE id = ?", (best_id,))
    if frow is None or not frow["breakdown"]:
        return 0
    comps = json.loads(frow["breakdown"]).get("components", [])
    for comp in comps:
        agreed = int((comp["value"] >= 0.5) == important)
        db.execute(
            """INSERT INTO signal_stats(signal, fired, agreed) VALUES(?, 1, ?)
               ON CONFLICT(signal) DO UPDATE SET fired = fired + 1, agreed = agreed + ?""",
            (comp["id"], agreed, agreed),
        )
    db.commit()
    return len(comps)


def adjusted_weights(db: Database, base: Mapping[str, float]) -> dict[str, float]:
    stats = {r["signal"]: r for r in db.query("SELECT signal, fired, agreed FROM signal_stats")}
    out: dict[str, float] = {}
    for sid, w in base.items():
        st = stats.get(sid)
        if w > 0 and st is not None and st["fired"] >= MIN_SAMPLES:
            out[sid] = min(1.0, w * (0.5 + st["agreed"] / st["fired"]))
        else:
            out[sid] = w
    return out
