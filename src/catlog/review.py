"""Stages 5-7: build review batches, record human decisions, track what is still unverified."""
from __future__ import annotations

from typing import Any

from .db import Database, utcnow
from .learning import record_review
from .models import BUCKETS, STATUSES, score_band
from .ranking import rank_key

CONF_RANK = {"low": 0, "medium": 1, "high": 2}


def _uncertainty_key(r: dict[str, Any], high: float = 75.0, medium: float = 50.0) -> tuple:
    """Least certain first: unscored, then low confidence, then scores close to a band edge."""
    score = r["score"]
    edge = -1.0 if score is None else min(abs(score - medium), abs(score - high))
    return (CONF_RANK.get(r["confidence"] or "low", 0), edge, -r["total_size"], r["rel_path"])


def build_batch(
    db: Database,
    archive: str | None = None,
    size: int = 20,
    band: str | None = None,       # high | medium | low | unscored
    status: str | None = "unverified",
    order: str = "uncertain",      # uncertain | score
) -> list[dict[str, Any]]:
    sql = (
        "SELECT p.*, a.name AS archive FROM projects p JOIN archives a ON a.id = p.archive_id WHERE 1=1"
    )
    params: list[Any] = []
    if archive:
        sql += " AND a.name = ?"
        params.append(archive)
    if status:
        sql += " AND p.status = ?"
        params.append(status)
    rows = [dict(r) for r in db.query(sql, params)]
    if band:
        rows = [r for r in rows if score_band(r["score"]) == band]
    if order == "score":
        rows.sort(key=lambda r: rank_key(r["score"], r["total_size"], r["rel_path"]))
    else:
        rows.sort(key=_uncertainty_key)
    return rows[: max(0, size)]


def set_status(db: Database, project_id: int, status: str, note: str = "") -> bool:
    """Record a human decision. Returns False if nothing changed. Feeds the learning loop once per change."""
    if status not in STATUSES:
        raise ValueError(f"bad status: {status}")
    row = db.one("SELECT status FROM projects WHERE id = ?", (project_id,))
    if row is None:
        raise KeyError(f"unknown project id {project_id}")
    if row["status"] == status:
        return False
    now = utcnow()
    db.execute(
        "UPDATE projects SET status = ?, reviewed_at = ? WHERE id = ?",
        (status, now, project_id),
    )
    db.execute(
        "INSERT INTO reviews(project_id, action, at, note) VALUES(?,?,?,?)", (project_id, status, now, note)
    )
    db.commit()
    if status in ("verified", "rejected"):
        record_review(db, project_id, important=(status == "verified"))
    return True


def set_description(db: Database, project_id: int, text: str) -> None:
    db.execute("UPDATE projects SET description = ? WHERE id = ?", (text, project_id))
    db.commit()


def set_buckets(db: Database, project_id: int, mapping: dict[int, str]) -> int:
    """Human drag and drop: move files between Outputs / Resources / Docs / Ignored."""
    changed = 0
    for file_id, bucket in mapping.items():
        if bucket not in BUCKETS:
            raise ValueError(f"bad bucket: {bucket}")
        row = db.one("SELECT bucket_auto, bucket_user FROM files WHERE id = ? AND project_id = ?", (file_id, project_id))
        if row is None:
            raise KeyError(f"file {file_id} is not in project {project_id}")
        new_user = None if bucket == row["bucket_auto"] else bucket
        if new_user != row["bucket_user"]:
            db.execute("UPDATE files SET bucket_user = ? WHERE id = ?", (new_user, file_id))
            changed += 1
    db.commit()
    return changed


def progress(db: Database) -> list[dict[str, Any]]:
    """Per archive: how many projects a human has actually checked."""
    rows = db.query(
        """SELECT a.name AS archive, COUNT(p.id) AS total,
                  COALESCE(SUM(p.status = 'verified'), 0) AS verified,
                  COALESCE(SUM(p.status = 'rejected'), 0) AS rejected,
                  COALESCE(SUM(p.status = 'unverified'), 0) AS unverified
           FROM archives a LEFT JOIN projects p ON p.archive_id = a.id
           GROUP BY a.id ORDER BY a.name"""
    )
    return [dict(r) for r in rows]
