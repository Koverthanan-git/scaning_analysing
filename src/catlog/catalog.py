"""Facade used by the CLI and the GUI. Orchestrates the stages; holds no business rules itself."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from . import preview as preview_mod
from . import review as review_mod
from .ai import Provider, describe_project
from .config import ArchiveConfig
from .db import Database
from .enrich import enrich_hashes, peek
from .learning import adjusted_weights
from .rules import Rules
from .scanner import scan_archive
from .scorer import effective_bucket, score_project


class Catalog:
    def __init__(self, db_path: str, archives: list[ArchiveConfig]):
        self.db = Database(db_path)
        self.archives = {a.name: a for a in archives}
        self._rules = {a.name: Rules.from_dict(a.rules) for a in archives}
        for a in archives:
            self.db.upsert_archive(a.name, str(a.root), a.project_depth)

    def close(self) -> None:
        self.db.close()

    # -- stages 1-4 ------------------------------------------------------
    def scan(self, name: str | None = None, progress: Callable[[int, int], None] | None = None) -> dict[str, dict]:
        names = [name] if name else list(self.archives)
        return {n: scan_archive(self.db, self.archives[n], progress) for n in names}

    def _rules_for_project(self, project_id: int) -> Rules:
        row = self.db.one(
            "SELECT a.name FROM projects p JOIN archives a ON a.id = p.archive_id WHERE p.id = ?", (project_id,)
        )
        return self._rules[row["name"]]

    def rescore(self, project_ids: list[int]) -> None:
        for pid in project_ids:
            rules = self._rules_for_project(pid)
            fw = adjusted_weights(self.db, rules.file_weights)
            score_project(self.db, pid, rules, file_weights=fw)

    def score(self, archive: str | None = None) -> int:
        sql = "SELECT p.id FROM projects p JOIN archives a ON a.id = p.archive_id"
        rows = self.db.query(sql + (" WHERE a.name = ?" if archive else ""), (archive,) if archive else ())
        ids = [r["id"] for r in rows]
        self.rescore(ids)
        return len(ids)

    def enrich(self, all_projects: bool = False, full: bool = False) -> dict[str, int]:
        """Hash duplicates candidates for projects that are not yet confident, then re-score them."""
        if all_projects:
            ids = None
        else:
            ids = [r["id"] for r in self.db.query("SELECT id FROM projects WHERE confidence IS NULL OR confidence != 'high'")]
        min_size = min(r.min_hash_size for r in self._rules.values()) if self._rules else 4096
        hashed, affected = enrich_hashes(self.db, ids, min_size=min_size, full=full)
        self.rescore(sorted(affected if ids is not None else [r["id"] for r in self.db.query("SELECT id FROM projects")]))
        return {"hashed": hashed, "rescored": len(affected)}

    # -- stages 5-7 ------------------------------------------------------
    def batch(self, **kw: Any) -> list[dict[str, Any]]:
        return review_mod.build_batch(self.db, **kw)

    def set_status(self, project_id: int, status: str, note: str = "") -> bool:
        return review_mod.set_status(self.db, project_id, status, note)

    def set_description(self, project_id: int, text: str) -> None:
        review_mod.set_description(self.db, project_id, text)

    def set_buckets(self, project_id: int, mapping: dict[int, str]) -> int:
        changed = review_mod.set_buckets(self.db, project_id, mapping)
        if changed:
            self.rescore([project_id])
        return changed

    def progress(self) -> list[dict[str, Any]]:
        return review_mod.progress(self.db)

    def describe(self, project_id: int, provider: Provider) -> dict[str, Any]:
        result = describe_project(self.db, project_id, provider)
        self.rescore([project_id])
        return result

    def inspect_file(self, file_id: int) -> dict[str, Any]:
        return peek(self.db.file_abs_path(file_id))

    def file_record(self, file_id: int) -> dict[str, Any]:
        row = self.db.one("SELECT * FROM files WHERE id = ?", (file_id,))
        if row is None:
            raise KeyError(f"unknown file id {file_id}")
        d = dict(row)
        d["bucket"] = effective_bucket(d)
        d["breakdown"] = json.loads(d["breakdown"]) if d["breakdown"] else None
        d["abs_path"] = str(self.db.file_abs_path(file_id))
        return d

    def preview_file(self, file_id: int) -> dict[str, Any]:
        info = preview_mod.inspect_file_preview(self.db.file_abs_path(file_id))
        rec = self.file_record(file_id)
        info["file"] = rec
        app = preview_mod.find_default_app(Path(rec["abs_path"]))
        info["default_app"] = {"name": app.name, "path": app.path} if app else None
        return info

    def preview_archive_member(self, file_id: int, member_name: str) -> dict[str, Any]:
        return preview_mod.read_archive_member(self.db.file_abs_path(file_id), member_name)

    def extract_archive_member(self, file_id: int, member_name: str, dest_dir: Path) -> Path:
        return preview_mod.extract_archive_member(self.db.file_abs_path(file_id), member_name, dest_dir)

    def inspect_dmg(self, file_id: int) -> dict[str, Any]:
        return preview_mod.inspect_dmg_contents(self.db.file_abs_path(file_id))

    def file_thumbnail(self, file_id: int, out_dir: Path) -> Path | None:
        return preview_mod.generate_thumbnail(self.db.file_abs_path(file_id), out_dir)

    def default_app_for_path(self, path: str | Path) -> dict[str, str | None] | None:
        app = preview_mod.find_default_app(Path(path))
        return {"name": app.name, "path": app.path} if app else None

    def open_path_in_app(self, path: str | Path, allow_executable: bool = False) -> tuple[bool, str]:
        return preview_mod.open_in_app(Path(path), allow_executable=allow_executable)

    def quick_look_path(self, path: str | Path) -> tuple[bool, str]:
        return preview_mod.quick_look(Path(path))

    def reveal_path(self, path: str | Path) -> tuple[bool, str]:
        return preview_mod.reveal_in_folder(Path(path))

    # -- views -----------------------------------------------------------
    def project(self, project_id: int) -> dict[str, Any]:
        row = self.db.one(
            "SELECT p.*, a.name AS archive FROM projects p JOIN archives a ON a.id = p.archive_id WHERE p.id = ?",
            (project_id,),
        )
        if row is None:
            raise KeyError(f"unknown project id {project_id}")
        d = dict(row)
        d["breakdown"] = json.loads(d["breakdown"]) if d["breakdown"] else None
        return d

    def project_files(self, project_id: int) -> list[dict[str, Any]]:
        rows = [dict(r) for r in self.db.query("SELECT * FROM files WHERE project_id = ?", (project_id,))]
        for r in rows:
            r["bucket"] = effective_bucket(r)
        rows.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0), -r["size"], r["rel_path"]))
        return rows

    def archive_map_items(self, archive: str | None = None, limit: int = 400) -> list[dict[str, Any]]:
        sql = "SELECT p.id, p.name, p.total_size, p.score, p.confidence, p.status FROM projects p JOIN archives a ON a.id = p.archive_id"
        rows = self.db.query(sql + (" WHERE a.name = ?" if archive else "") + " ORDER BY p.total_size DESC LIMIT ?",
                             ((archive, limit) if archive else (limit,)))
        return [{"key": r["id"], "label": r["name"], "size": r["total_size"], "score": r["score"],
                 "confidence": r["confidence"], "status": r["status"]} for r in rows]

    def project_map_items(self, project_id: int) -> list[dict[str, Any]]:
        proj_status = self.project(project_id)["status"]
        return [{"key": f["id"], "label": f["name"], "size": f["size"], "score": f["score"],
                 "confidence": f["confidence"], "status": proj_status}
                for f in self.project_files(project_id) if f["bucket"] != "ignored"]
