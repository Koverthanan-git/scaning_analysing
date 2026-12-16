"""Stage 4: fill the gaps lazily. Hashing and content peeks run only where the score needs them."""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Callable, Iterable

from .db import Database

TEXT_EXTS = {"txt", "md", "rst", "csv", "tsv", "json", "py", "js", "ts", "html", "css", "log", "toml", "yaml", "yml"}
EDGE = 1 << 20  # 1 MiB


def file_hash(path: Path, full: bool = False) -> str | None:
    """Quick hash = size + first MiB + last MiB (fast on huge files). Full hash reads everything."""
    try:
        size = path.stat().st_size
        h = hashlib.sha1()
        with open(path, "rb") as fh:
            if full or size <= 2 * EDGE:
                for block in iter(lambda: fh.read(EDGE), b""):
                    h.update(block)
                return ("f:" if full else "q:") + h.hexdigest()
            h.update(str(size).encode())
            h.update(fh.read(EDGE))
            fh.seek(size - EDGE)
            h.update(fh.read(EDGE))
            return "q:" + h.hexdigest()
    except OSError:
        return None


def enrich_hashes(
    db: Database,
    project_ids: Iterable[int] | None = None,
    min_size: int = 4096,
    full: bool = False,
    progress: Callable[[int], None] | None = None,
) -> tuple[int, set[int]]:
    """Hash files whose size collides with another file. Returns (files hashed, affected project ids).

    Partners of a collision are hashed even when they live in other projects, because two
    files can only be compared when both have a hash.
    """
    colliding = "size IN (SELECT size FROM files WHERE size >= ? GROUP BY size HAVING COUNT(*) > 1)"
    if project_ids is None:
        rows = db.query(f"SELECT id, size FROM files WHERE hash IS NULL AND size >= ? AND {colliding}", (min_size, min_size))
        sizes = {r["size"] for r in rows}
    else:
        ids = list(project_ids)
        sizes = set()
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            q = ",".join("?" * len(chunk))
            sizes |= {
                r["size"]
                for r in db.query(
                    f"SELECT DISTINCT size FROM files WHERE project_id IN ({q}) AND size >= ? AND {colliding}",
                    (*chunk, min_size, min_size),
                )
            }
    todo: list = []
    size_list = sorted(sizes)
    for i in range(0, len(size_list), 500):
        chunk = size_list[i : i + 500]
        q = ",".join("?" * len(chunk))
        todo += db.query(f"SELECT id, project_id FROM files WHERE hash IS NULL AND size IN ({q})", chunk)
    affected: set[int] = set()
    hashed = 0
    for r in todo:
        digest = file_hash(db.file_abs_path(r["id"]), full)
        if digest is None:
            continue
        db.execute("UPDATE files SET hash = ? WHERE id = ?", (digest, r["id"]))
        affected.add(r["project_id"])
        hashed += 1
        if progress:
            progress(hashed)
    db.commit()
    if project_ids is not None:
        affected |= set(project_ids)   # affected already holds collision partners in other projects
    return hashed, affected


def peek(path: Path, max_chars: int = 800, max_items: int = 40) -> dict:
    """Read a little real content on demand (never stored in the catalog)."""
    ext = path.suffix.lower().lstrip(".")
    try:
        if ext in TEXT_EXTS or path.name.lower().startswith("readme"):
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                return {"kind": "text", "text": fh.read(max_chars)}
        if ext == "zip":
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
            return {"kind": "zip", "items": names[:max_items], "total": len(names)}
        if ext == "ipynb":
            nb = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            cells = nb.get("cells", [])
            with_out = sum(1 for c in cells if c.get("outputs"))
            return {"kind": "notebook", "cells": len(cells), "cells_with_output": with_out}
        st = path.stat()
        return {"kind": "binary", "size": st.st_size}
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        return {"kind": "error", "error": str(exc)}
