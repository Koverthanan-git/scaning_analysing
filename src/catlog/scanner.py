"""Stage 1: scan. Walks an archive and stores metadata only. File contents are never read.

Project roots are folders at a fixed depth below the archive root (``project_depth``).
Different archives use different depths, so each archive has its own setting.
Use ``probe`` to find the right number.
"""
from __future__ import annotations

import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Callable

from .config import ArchiveConfig, load_rules_dict
from .db import Database, utcnow
from .rules import Rules

CHUNK = 20_000
Progress = Callable[[int, int], None]


def _safe(text: str) -> str:
    """SQLite needs valid UTF-8; replace undecodable bytes from odd file names."""
    return text.encode("utf-8", "replace").decode("utf-8")


def scan_archive(db: Database, cfg: ArchiveConfig, progress: Progress | None = None) -> dict[str, int]:
    rules = Rules.from_dict(cfg.rules)
    root = cfg.root
    if not root.is_dir():
        raise FileNotFoundError(f"archive root not found: {root}")
    archive_id = db.upsert_archive(cfg.name, str(root), cfg.project_depth)
    loose = projects = files = 0
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        folder, depth = stack.pop()
        if depth == cfg.project_depth:
            n = _scan_project(db, rules, archive_id, root, folder)
            projects += 1
            files += n
            if progress:
                progress(projects, files)
            continue
        try:
            with os.scandir(folder) as it:
                for e in it:
                    try:
                        if e.is_symlink():
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append((Path(e.path), depth + 1))
                        elif e.is_file(follow_symlinks=False):
                            loose += 1
                    except OSError:
                        continue
        except OSError:
            continue
    db.execute(
        "UPDATE archives SET scanned_at = ?, loose_files = ? WHERE id = ?", (utcnow(), loose, archive_id)
    )
    db.commit()
    return {"projects": projects, "files": files, "loose_files": loose}


def _scan_project(db: Database, rules: Rules, archive_id: int, root: Path, pdir: Path) -> int:
    rel = _safe(pdir.relative_to(root).as_posix())
    existing = db.one("SELECT id FROM projects WHERE archive_id = ? AND rel_path = ?", (archive_id, rel))
    if existing:
        project_id = existing["id"]
        db.execute("DELETE FROM files WHERE project_id = ?", (project_id,))   # rescan: files replaced, review status kept
    else:
        cur = db.execute(
            "INSERT INTO projects(archive_id, rel_path, name) VALUES(?,?,?)",
            (archive_id, rel, _safe(pdir.name)),
        )
        project_id = cur.lastrowid

    sql = (
        "INSERT INTO files(project_id, rel_path, name, ext, size, mtime, klass, bucket_auto) "
        "VALUES (?,?,?,?,?,?,?,?)"
    )
    rows: list[tuple] = []
    markers: set[str] = set()
    total = count = 0
    stack: list[tuple[Path, str]] = [(pdir, "")]
    while stack:
        folder, prefix = stack.pop()
        try:
            it = os.scandir(folder)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    if e.is_symlink():
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if rules.is_marker_dir(e.name):
                            markers.add(e.name)
                        if e.name not in rules.skip_dirs:
                            stack.append((Path(e.path), f"{prefix}{e.name}/"))
                    elif e.is_file(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        name = _safe(e.name)
                        relf = _safe(prefix) + name
                        klass, ext = rules.classify(name)
                        bucket = rules.bucket(rules.claims(relf), klass, ext, name)
                        if rules.is_marker_file(name) and len(markers) < 20:
                            markers.add(name)
                        rows.append((project_id, relf, name, ext, st.st_size, int(st.st_mtime), klass, bucket))
                        total += st.st_size
                        count += 1
                        if len(rows) >= CHUNK:
                            db.executemany(sql, rows)
                            rows.clear()
                except OSError:
                    continue
    if rows:
        db.executemany(sql, rows)
    db.execute(
        "UPDATE projects SET total_size = ?, file_count = ?, markers = ?, "
        "score = NULL, coverage = NULL, confidence = NULL, breakdown = NULL WHERE id = ?",
        (total, count, json.dumps(sorted(markers)), project_id),
    )
    db.commit()
    return count


def probe(root: str | Path, max_depth: int = 8, rules_override: str | Path | None = None) -> dict:
    """Help choosing ``project_depth``: per depth, how many folders exist and how many look like projects."""
    rules = Rules.from_dict(load_rules_dict(rules_override))
    root = Path(root).expanduser()
    stats: dict[int, dict[str, int]] = defaultdict(lambda: {"dirs": 0, "marker_dirs": 0})
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        folder, depth = stack.pop()
        has_marker = False
        try:
            with os.scandir(folder) as it:
                for e in it:
                    try:
                        if e.is_symlink():
                            continue
                        if e.is_dir(follow_symlinks=False):
                            if rules.is_marker_dir(e.name):
                                has_marker = True
                            if depth < max_depth and e.name not in rules.skip_dirs:
                                stack.append((Path(e.path), depth + 1))
                        elif rules.is_marker_file(e.name):
                            has_marker = True
                    except OSError:
                        continue
        except OSError:
            continue
        s = stats[depth]
        s["dirs"] += 1
        s["marker_dirs"] += int(has_marker)
    levels = [{"depth": d, **stats[d]} for d in sorted(stats)]
    candidates = [lv for lv in levels if lv["depth"] >= 1 and lv["marker_dirs"] > 0]
    suggestion = None
    if candidates:
        suggestion = max(candidates, key=lambda lv: (lv["marker_dirs"], -lv["depth"]))["depth"]
    return {"levels": levels, "suggested_depth": suggestion}
