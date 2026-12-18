"""Facade used by the CLI and the GUI. Orchestrates the stages; holds no business rules itself."""
from __future__ import annotations

import json
import mimetypes
import os
from pathlib import Path
from typing import Any, Callable

from . import preview as preview_mod
from . import review as review_mod
from .ai import Provider, describe_project
from .config import ArchiveConfig, load_rules_dict
from .db import Database, utcnow
from .enrich import enrich_hashes, peek
from .learning import adjusted_weights
from .rules import Rules
from .scanner import _scan_project, probe, scan_archive
from .scorer import effective_bucket, score_project


class Catalog:
    def __init__(self, db_path: str, archives: list[ArchiveConfig]):
        self.db = Database(db_path)
        self.archives = {a.name: a for a in archives}
        self._rules = {a.name: Rules.from_dict(a.rules) for a in archives}
        for a in archives:
            self.db.upsert_archive(a.name, str(a.root), a.project_depth)
        # Restore any previously imported archives stored in SQLite so rescore/scan stay safe
        default_rules: dict[str, Any] | None = None
        for row in self.db.query("SELECT name, root_path, project_depth FROM archives"):
            if row["name"] not in self.archives:
                if default_rules is None:
                    default_rules = load_rules_dict()
                self.archives[row["name"]] = ArchiveConfig(
                    name=row["name"],
                    root=Path(row["root_path"]),
                    project_depth=int(row["project_depth"]),
                    rules=default_rules,
                )
                self._rules[row["name"]] = Rules.from_dict(default_rules)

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

    # -- classification engine -------------------------------------------

    CLASSIFICATIONS = ("important", "unimportant", "unverified")
    REVIEW_STATUSES = ("not_viewed", "currently_viewing", "viewed")

    def set_file_classification(
        self, file_id: int, classification: str, review_status: str | None = None
    ) -> None:
        """Persist a file's classification and optional review status with a timestamp."""
        if classification not in self.CLASSIFICATIONS:
            raise ValueError(f"bad classification: {classification}")
        if review_status is not None and review_status not in self.REVIEW_STATUSES:
            raise ValueError(f"bad review status: {review_status}")
        row = self.db.one("SELECT id FROM files WHERE id = ?", (file_id,))
        if row is None:
            raise KeyError(f"unknown file id {file_id}")
        now = utcnow()
        if review_status is not None:
            self.db.execute(
                "UPDATE files SET classification = ?, review_status = ?, last_updated = ? WHERE id = ?",
                (classification, review_status, now, file_id),
            )
        else:
            self.db.execute(
                "UPDATE files SET classification = ?, last_updated = ? WHERE id = ?",
                (classification, now, file_id),
            )
        self.db.commit()

    def set_file_review_status(self, file_id: int, review_status: str) -> None:
        """Update only the review status (Not Viewed / Currently Viewing / Viewed)."""
        if review_status not in self.REVIEW_STATUSES:
            raise ValueError(f"bad review status: {review_status}")
        row = self.db.one("SELECT id FROM files WHERE id = ?", (file_id,))
        if row is None:
            raise KeyError(f"unknown file id {file_id}")
        self.db.execute(
            "UPDATE files SET review_status = ?, last_updated = ? WHERE id = ?",
            (review_status, utcnow(), file_id),
        )
        self.db.commit()

    def get_file_classification(self, file_id: int) -> dict[str, Any]:
        """Return classification, review status, and last-updated timestamp for a file."""
        row = self.db.one(
            "SELECT classification, review_status, last_updated FROM files WHERE id = ?",
            (file_id,),
        )
        if row is None:
            raise KeyError(f"unknown file id {file_id}")
        return dict(row)

    def get_project_files_sorted(
        self, project_id: int, sort_order: str = "ascending"
    ) -> list[dict[str, Any]]:
        """Return all files in a project in deterministic order for sequential review.

        Default ascending sort is by rel_path (case-insensitive), then by id for stability.
        """
        rows = self.db.query(
            "SELECT * FROM files WHERE project_id = ?", (project_id,)
        )
        files = [dict(r) for r in rows]
        files.sort(key=lambda f: (f["rel_path"].lower(), f["id"]))
        if sort_order != "ascending":
            files.reverse()
        for f in files:
            f["bucket"] = effective_bucket(f)
            f["abs_path"] = str(self.db.file_abs_path(f["id"]))
        return files

    def get_review_progress(self, project_id: int) -> dict[str, Any]:
        """Return classification and review-status counts for a project."""
        rows = self.db.query(
            "SELECT classification, review_status, COUNT(*) AS c FROM files WHERE project_id = ? "
            "GROUP BY classification, review_status",
            (project_id,),
        )
        total = 0
        by_classification = {c: 0 for c in self.CLASSIFICATIONS}
        by_review = {s: 0 for s in self.REVIEW_STATUSES}
        for r in rows:
            total += r["c"]
            by_classification[r["classification"]] = by_classification.get(r["classification"], 0) + r["c"]
            by_review[r["review_status"]] = by_review.get(r["review_status"], 0) + r["c"]
        viewed = by_review["viewed"]
        remaining = total - viewed
        return {
            "total": total,
            "viewed": viewed,
            "remaining": remaining,
            "important": by_classification["important"],
            "unimportant": by_classification["unimportant"],
            "unverified": by_classification["unverified"],
            "not_viewed": by_review["not_viewed"],
            "currently_viewing": by_review["currently_viewing"],
        }

    def get_or_create_review_session(
        self, project_id: int, root_path: str
    ) -> int:
        """Return an existing review session id for the project, or create one."""
        row = self.db.one(
            "SELECT id FROM review_sessions WHERE project_id = ?", (project_id,)
        )
        if row is not None:
            return row["id"]
        now = utcnow()
        cur = self.db.execute(
            "INSERT INTO review_sessions(project_id, root_path, sort_order, current_position, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?)",
            (project_id, root_path, "ascending", 0, now, now),
        )
        self.db.commit()
        return cur.lastrowid

    def update_review_session(self, project_id: int, current_position: int) -> None:
        """Update the current review position and timestamp for a project's session."""
        self.db.execute(
            "UPDATE review_sessions SET current_position = ?, updated_at = ? WHERE project_id = ?",
            (current_position, utcnow(), project_id),
        )
        self.db.commit()

    def get_next_unviewed_file(
        self, project_id: int, from_position: int = 0
    ) -> dict[str, Any] | None:
        """Return the next file with review_status 'not_viewed' at or after from_position.

        Files are ordered ascending by rel_path. Returns None if none remain.
        """
        files = self.get_project_files_sorted(project_id, "ascending")
        for idx in range(max(0, from_position), len(files)):
            if files[idx]["review_status"] == "not_viewed":
                files[idx]["position"] = idx
                return files[idx]
        return None

    def get_file_at_position(self, project_id: int, position: int) -> dict[str, Any] | None:
        """Return the file at the given position in ascending order, with its position index."""
        files = self.get_project_files_sorted(project_id, "ascending")
        if 0 <= position < len(files):
            files[position]["position"] = position
            return files[position]
        return None

    # -- end classification engine ---------------------------------------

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

    def list_projects(self, archive: str | None = None) -> list[dict[str, Any]]:
        """Return all cataloged projects ordered deterministically by archive and path."""
        sql = (
            "SELECT p.*, a.name AS archive, a.root_path AS archive_root "
            "FROM projects p JOIN archives a ON a.id = p.archive_id"
        )
        rows = self.db.query(
            sql + (" WHERE a.name = ?" if archive else "") + " ORDER BY a.name, lower(p.rel_path), p.id",
            (archive,) if archive else (),
        )
        out = []
        for r in rows:
            d = dict(r)
            d["breakdown"] = json.loads(d["breakdown"]) if d["breakdown"] else None
            out.append(d)
        return out

    def import_directory(
        self,
        root_path: str | Path,
        project_paths: list[str | Path] | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Register and scan a directory or discovered project roots into the catalog, then score them."""
        root = Path(root_path).expanduser().resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"not a directory: {root}")

        rules_dict = load_rules_dict()
        rules = Rules.from_dict(rules_dict)

        targets = [Path(p).expanduser().resolve() for p in (project_paths or [])]
        if not targets:
            # If no explicit roots given, pick suggested depth when sub-projects exist, else scan root itself
            probed = probe(root, max_depth=6)
            suggested = probed.get("suggested_depth")
            if suggested and suggested >= 1:
                arc_name = self._unique_archive_name(name or root.name, root, suggested)
                self.archives[arc_name] = ArchiveConfig(name=arc_name, root=root, project_depth=suggested, rules=rules_dict)
                self._rules[arc_name] = rules
                res = self.scan(arc_name)
                self.score(arc_name)
                projs = self.list_projects(arc_name)
                return {
                    "archive": arc_name,
                    "projects": res[arc_name]["projects"],
                    "files": res[arc_name]["files"],
                    "project_ids": [p["id"] for p in projs],
                }
            targets = [root]

        # Direct project scan(s) for arbitrary selected or discovered project roots
        scan_root = root.parent if any(p == root for p in targets) else root
        arc_name = self._unique_archive_name(name or root.name, scan_root, 1)
        archive_id = self.db.upsert_archive(arc_name, str(scan_root), 1)
        self.archives[arc_name] = ArchiveConfig(name=arc_name, root=scan_root, project_depth=1, rules=rules_dict)
        self._rules[arc_name] = rules

        total_files = 0
        scanned_ids: list[int] = []
        for pdir in targets:
            if not pdir.is_dir():
                continue
            total_files += _scan_project(self.db, rules, archive_id, scan_root, pdir)
            rel = pdir.relative_to(scan_root).as_posix()
            prow = self.db.one(
                "SELECT id FROM projects WHERE archive_id = ? AND rel_path = ?",
                (archive_id, rel),
            )
            if prow is not None:
                scanned_ids.append(prow["id"])
        self.db.execute(
            "UPDATE archives SET scanned_at = ? WHERE id = ?",
            (utcnow(), archive_id),
        )
        self.db.commit()
        if scanned_ids:
            self.rescore(scanned_ids)
        return {
            "archive": arc_name,
            "projects": len(scanned_ids),
            "files": total_files,
            "project_ids": scanned_ids,
        }

    def _unique_archive_name(self, base_name: str, root: Path, depth: int) -> str:
        """Reuse matching root archive name or generate a unique name when roots differ."""
        existing = self.db.one("SELECT name, root_path FROM archives WHERE name = ?", (base_name,))
        if existing is None or Path(existing["root_path"]).resolve() == root.resolve():
            return base_name
        idx = 2
        while True:
            cand = f"{base_name}-{idx}"
            row = self.db.one("SELECT name, root_path FROM archives WHERE name = ?", (cand,))
            if row is None or Path(row["root_path"]).resolve() == root.resolve():
                return cand
            idx += 1

    def file_full_metadata(self, file_id: int) -> dict[str, Any]:
        """Return detailed file metadata including OS timestamps and MIME type without reading content."""
        rec = self.file_record(file_id)
        path = Path(rec["abs_path"])
        mime_type, _ = mimetypes.guess_type(str(path))
        created_at = modified_at = accessed_at = None
        exists = path.exists()
        if exists:
            try:
                st = path.stat(follow_symlinks=False)
                created_at = int(getattr(st, "st_birthtime", st.st_ctime))
                modified_at = int(st.st_mtime)
                accessed_at = int(st.st_atime)
            except OSError:
                pass
        else:
            modified_at = rec.get("mtime")
        return {
            "kind": "file",
            "id": rec["id"],
            "name": rec["name"],
            "ext": rec["ext"],
            "size": rec["size"],
            "created_at": created_at,
            "modified_at": modified_at,
            "accessed_at": accessed_at,
            "mime_type": mime_type or f"application/octet-stream" if not rec["ext"] else f".{rec['ext']} file",
            "rel_path": rec["rel_path"],
            "abs_path": rec["abs_path"],
            "classification": rec.get("classification", "unverified"),
            "review_status": rec.get("review_status", "not_viewed"),
            "last_updated": rec.get("last_updated"),
            "klass": rec["klass"],
            "bucket": rec["bucket"],
            "score": rec.get("score"),
            "confidence": rec.get("confidence"),
            "exists": exists,
        }

    def directory_metadata(self, project_id: int, dir_rel_path: str = "") -> dict[str, Any]:
        """Return aggregate directory metadata from cached project file records + single folder stat."""
        proj = self.project(project_id)
        proj_root = self.db.project_abs_path(project_id)
        prefix = dir_rel_path.strip("/")
        target_dir = proj_root / prefix if prefix else proj_root

        rows = self.db.query(
            "SELECT rel_path, size, classification FROM files WHERE project_id = ?",
            (project_id,),
        )
        prefix_slash = f"{prefix}/" if prefix else ""
        total_files = 0
        total_size = 0
        subdirs: set[str] = set()
        counts = {"important": 0, "unimportant": 0, "unverified": 0}
        for r in rows:
            rel = r["rel_path"]
            if prefix and not rel.startswith(prefix_slash):
                continue
            rest = rel[len(prefix_slash) :] if prefix else rel
            if "/" in rest:
                subdirs.add(rest.split("/", 1)[0])
            total_files += 1
            total_size += int(r["size"])
            cls = r["classification"] or "unverified"
            counts[cls] = counts.get(cls, 0) + 1

        created_at = modified_at = None
        if target_dir.is_dir():
            try:
                st = target_dir.stat(follow_symlinks=False)
                created_at = int(getattr(st, "st_birthtime", st.st_ctime))
                modified_at = int(st.st_mtime)
            except OSError:
                pass

        return {
            "kind": "directory",
            "name": target_dir.name or proj["name"],
            "rel_path": prefix or ".",
            "abs_path": str(target_dir),
            "total_files": total_files,
            "total_subdirs": len(subdirs),
            "total_size": total_size,
            "created_at": created_at,
            "modified_at": modified_at,
            "important_count": counts["important"],
            "unimportant_count": counts["unimportant"],
            "unverified_count": counts["unverified"],
        }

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
