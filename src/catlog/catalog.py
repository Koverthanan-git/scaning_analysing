"""Facade used by the CLI and the GUI. Orchestrates the stages; holds no business rules itself."""
from __future__ import annotations

import json
import mimetypes
import os
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Mapping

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


def effective_proposed_path(row: Mapping[str, Any]) -> str:
    """Single source of truth for a file's proposed relative destination path."""
    if row["dest_overridden"] and row["proposed_rel_path"]:
        return row["proposed_rel_path"]
    if row["classified_by_user"]:
        cls = row["classification"] or "unverified"
        return f"{cls.capitalize()}/{row['name']}"
    return row["rel_path"]


def validate_folder_name(name: str) -> str:
    """Validate a single folder name (no separators, traversal, or empty names)."""
    cleaned = name.strip()
    if not cleaned or cleaned in (".", ".."):
        raise ValueError("Folder name cannot be empty, '.', or '..'.")
    if any(sep in cleaned for sep in ("/", "\\", "\x00", ":")):
        raise ValueError("Folder name cannot contain path separators or ':' characters.")
    return cleaned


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
        d["proposed_path"] = effective_proposed_path(d)
        d["breakdown"] = json.loads(d["breakdown"]) if d["breakdown"] else None
        d["abs_path"] = str(self.db.file_abs_path(file_id))
        return d

    # -- classification engine -------------------------------------------

    CLASSIFICATIONS = ("important", "unimportant", "unverified")
    REVIEW_STATUSES = ("not_viewed", "currently_viewing", "viewed")

    def set_file_classification(
        self,
        file_id: int,
        classification: str,
        review_status: str | None = None,
        *,
        reset_override: bool = False,
    ) -> dict[str, Any]:
        """Persist a file's classification and update its proposed destination unless manually overridden."""
        if classification not in self.CLASSIFICATIONS:
            raise ValueError(f"bad classification: {classification}")
        if review_status is not None and review_status not in self.REVIEW_STATUSES:
            raise ValueError(f"bad review status: {review_status}")
        row = self.db.one(
            "SELECT id, name, dest_overridden, proposed_rel_path, review_status FROM files WHERE id = ?",
            (file_id,),
        )
        if row is None:
            raise KeyError(f"unknown file id {file_id}")
        now = utcnow()
        keep_override = bool(row["dest_overridden"]) and not reset_override
        new_proposed = row["proposed_rel_path"] if keep_override else f"{classification.capitalize()}/{row['name']}"
        new_overridden = 1 if keep_override else 0
        next_review = review_status if review_status is not None else row["review_status"]

        self.db.execute(
            "UPDATE files SET classification = ?, classified_by_user = 1, review_status = ?, "
            "proposed_rel_path = ?, dest_overridden = ?, last_updated = ? WHERE id = ?",
            (classification, next_review, new_proposed, new_overridden, now, file_id),
        )
        self.db.commit()
        return self.get_file_classification(file_id)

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
        """Return classification, review status, proposed path, override state, and timestamp."""
        row = self.db.one(
            "SELECT name, rel_path, classification, classified_by_user, review_status, "
            "proposed_rel_path, dest_overridden, last_updated FROM files WHERE id = ?",
            (file_id,),
        )
        if row is None:
            raise KeyError(f"unknown file id {file_id}")
        d = dict(row)
        d["proposed_path"] = effective_proposed_path(d)
        return d

    # -- proposed destination structure (virtual until confirmed) --------

    def get_proposed_structure(self, project_id: int) -> dict[str, Any]:
        """Return the editable proposed folder hierarchy and file mappings for ``project_id``."""
        proj = self.project(project_id)
        rows = self.db.query("SELECT * FROM files WHERE project_id = ?", (project_id,))
        folder_rows = self.db.query(
            "SELECT rel_path, origin_rel, created_at FROM proposed_folders WHERE project_id = ? ORDER BY rel_path",
            (project_id,),
        )

        orig_dirs: set[str] = set()
        files: list[dict[str, Any]] = []
        path_counts: Counter[str] = Counter()
        for r in rows:
            d = dict(r)
            if "/" in d["rel_path"]:
                parts = d["rel_path"].split("/")[:-1]
                acc = ""
                for part in parts:
                    acc = f"{acc}/{part}" if acc else part
                    orig_dirs.add(acc)
            p_path = effective_proposed_path(d)
            d["proposed_path"] = p_path
            d["proposed_dir"] = p_path.rsplit("/", 1)[0] if "/" in p_path else ""
            d["proposed_name"] = p_path.rsplit("/", 1)[-1]
            path_counts[p_path] += 1
            files.append(d)

        conflicts = {p for p, c in path_counts.items() if c > 1}
        for f in files:
            f["conflict"] = f["proposed_path"] in conflicts
        files.sort(key=lambda f: (f["proposed_path"].lower(), f["id"]))

        folders_set: set[str] = set()
        explicit_folders: dict[str, dict[str, Any]] = {}
        renamed_folders: list[tuple[str, str]] = []
        created_folders: list[str] = []

        for fr in folder_rows:
            rp = fr["rel_path"].strip("/")
            if not rp:
                continue
            explicit_folders[rp] = dict(fr)
            acc = ""
            for part in rp.split("/"):
                acc = f"{acc}/{part}" if acc else part
                folders_set.add(acc)
            if fr["origin_rel"] and fr["origin_rel"] != rp:
                renamed_folders.append((fr["origin_rel"], rp))
            elif fr["origin_rel"] is None and rp not in orig_dirs:
                created_folders.append(rp)

        for f in files:
            pdir = f["proposed_dir"]
            if pdir:
                acc = ""
                for part in pdir.split("/"):
                    acc = f"{acc}/{part}" if acc else part
                    folders_set.add(acc)

        return {
            "project_id": project_id,
            "project_name": proj["name"],
            "folders": sorted(folders_set, key=lambda s: s.lower()),
            "explicit_folders": explicit_folders,
            "created_folders": sorted(set(created_folders), key=lambda s: s.lower()),
            "renamed_folders": sorted(set(renamed_folders)),
            "files": files,
            "conflicts": sorted(conflicts),
        }

    def create_proposed_folder(self, project_id: int, parent_rel: str, folder_name: str) -> str:
        """Create a virtual proposed folder (does not touch the filesystem)."""
        self.project(project_id)
        name = validate_folder_name(folder_name)
        parent = parent_rel.strip("/")
        new_rel = f"{parent}/{name}" if parent else name
        struct = self.get_proposed_structure(project_id)
        if any(f.lower() == new_rel.lower() for f in struct["folders"]):
            raise FileExistsError(f"Proposed folder '{new_rel}' already exists.")
        now = utcnow()
        if parent:
            acc = ""
            for part in parent.split("/"):
                acc = f"{acc}/{part}" if acc else part
                self.db.execute(
                    "INSERT OR IGNORE INTO proposed_folders(project_id, rel_path, origin_rel, created_at) VALUES(?,?,?,?)",
                    (project_id, acc, acc if acc in self._original_dirs(project_id) else None, now),
                )
        self.db.execute(
            "INSERT INTO proposed_folders(project_id, rel_path, origin_rel, created_at) VALUES(?,?,NULL,?)",
            (project_id, new_rel, now),
        )
        self.db.commit()
        return new_rel

    def _original_dirs(self, project_id: int) -> set[str]:
        dirs: set[str] = set()
        for r in self.db.query("SELECT rel_path FROM files WHERE project_id = ?", (project_id,)):
            if "/" in r["rel_path"]:
                acc = ""
                for part in r["rel_path"].split("/")[:-1]:
                    acc = f"{acc}/{part}" if acc else part
                    dirs.add(acc)
        return dirs

    def _ensure_proposed_folder_record(self, project_id: int, rel_dir: str, origin_map: dict[str, str] | None = None) -> None:
        rel_dir = rel_dir.strip("/")
        if not rel_dir:
            return
        now = utcnow()
        orig_dirs = self._original_dirs(project_id)
        acc = ""
        for part in rel_dir.split("/"):
            acc = f"{acc}/{part}" if acc else part
            origin = (origin_map or {}).get(acc, acc if acc in orig_dirs else None)
            self.db.execute(
                "INSERT OR IGNORE INTO proposed_folders(project_id, rel_path, origin_rel, created_at) VALUES(?,?,?,?)",
                (project_id, acc, origin, now),
            )

    def rename_proposed_folder(self, project_id: int, folder_rel: str, new_name: str) -> str:
        """Rename a virtual proposed folder and update all nested folders and file destinations."""
        src = folder_rel.strip("/")
        if not src:
            raise ValueError("Cannot rename the project root folder.")
        name = validate_folder_name(new_name)
        parent = src.rsplit("/", 1)[0] if "/" in src else ""
        new_rel = f"{parent}/{name}" if parent else name
        if new_rel == src:
            return src
        struct = self.get_proposed_structure(project_id)
        if src not in struct["folders"]:
            raise KeyError(f"unknown proposed folder: {src}")
        if any(f.lower() == new_rel.lower() for f in struct["folders"]):
            raise FileExistsError(f"Proposed folder '{new_rel}' already exists.")

        self._relocate_folder_prefix(project_id, src, new_rel, struct)
        return new_rel

    def move_proposed_directory(self, project_id: int, src_folder_rel: str, dest_parent_rel: str) -> str:
        """Move an entire virtual proposed directory (and its contents) under ``dest_parent_rel``."""
        src = src_folder_rel.strip("/")
        dest_parent = dest_parent_rel.strip("/")
        if not src:
            raise ValueError("Cannot move the project root folder.")
        if dest_parent == src or dest_parent.startswith(f"{src}/"):
            raise ValueError("Cannot move a folder into itself or one of its subfolders.")
        base = src.rsplit("/", 1)[-1]
        new_rel = f"{dest_parent}/{base}" if dest_parent else base
        if new_rel == src:
            return src
        struct = self.get_proposed_structure(project_id)
        if src not in struct["folders"]:
            raise KeyError(f"unknown proposed folder: {src}")
        if any(f.lower() == new_rel.lower() for f in struct["folders"]):
            raise FileExistsError(f"Target folder '{new_rel}' already exists.")

        if dest_parent:
            self._ensure_proposed_folder_record(project_id, dest_parent)
        self._relocate_folder_prefix(project_id, src, new_rel, struct)
        return new_rel

    def _relocate_folder_prefix(self, project_id: int, src: str, dst: str, struct: dict[str, Any]) -> None:
        now = utcnow()
        orig_dirs = self._original_dirs(project_id)
        explicit = struct["explicit_folders"]
        # Ensure all affected folders (src and its subfolders) have tracked records so origin_rel survives
        affected_folders = [f for f in struct["folders"] if f == src or f.startswith(f"{src}/")]
        new_records: list[tuple[str, str | None, str]] = []
        for frel in affected_folders:
            suffix = frel[len(src):]
            updated = dst + suffix
            prev = explicit.get(frel)
            if prev is not None:
                origin = prev["origin_rel"]
                created_at = prev["created_at"]
            else:
                origin = frel if frel in orig_dirs else (frel if frel in ("Important", "Unimportant", "Unverified") else None)
                created_at = now
            new_records.append((updated, origin, created_at))

        self.db.execute(
            "DELETE FROM proposed_folders WHERE project_id = ? AND (rel_path = ? OR rel_path LIKE ?)",
            (project_id, src, f"{src}/%"),
        )
        for updated, origin, created_at in new_records:
            self.db.execute(
                "INSERT OR REPLACE INTO proposed_folders(project_id, rel_path, origin_rel, created_at) VALUES(?,?,?,?)",
                (project_id, updated, origin, created_at),
            )

        for f in struct["files"]:
            pp = f["proposed_path"]
            if pp.startswith(f"{src}/"):
                updated_pp = dst + pp[len(src):]
                self.db.execute(
                    "UPDATE files SET proposed_rel_path = ?, dest_overridden = 1, last_updated = ? WHERE id = ?",
                    (updated_pp, now, f["id"]),
                )
        self.db.commit()

    def move_proposed_file(self, project_id: int, file_id: int, target_folder_rel: str) -> str:
        """Move a single file into ``target_folder_rel`` inside the proposed structure without changing classification."""
        row = self.db.one(
            "SELECT id, project_id, name FROM files WHERE id = ? AND project_id = ?",
            (file_id, project_id),
        )
        if row is None:
            raise KeyError(f"file {file_id} is not in project {project_id}")
        target = target_folder_rel.strip("/")
        if target:
            self._ensure_proposed_folder_record(project_id, target)
        new_rel = f"{target}/{row['name']}" if target else row["name"]
        self.db.execute(
            "UPDATE files SET proposed_rel_path = ?, dest_overridden = 1, last_updated = ? WHERE id = ?",
            (new_rel, utcnow(), file_id),
        )
        self.db.commit()
        return new_rel

    def snapshot_proposed_state(self, project_id: int) -> dict[str, Any]:
        """Capture proposed paths, overrides, and virtual folders for undo/reset."""
        f_rows = [
            dict(r)
            for r in self.db.query(
                "SELECT id, classification, classified_by_user, proposed_rel_path, dest_overridden, last_updated "
                "FROM files WHERE project_id = ?",
                (project_id,),
            )
        ]
        d_rows = [
            dict(r)
            for r in self.db.query(
                "SELECT rel_path, origin_rel, created_at FROM proposed_folders WHERE project_id = ?",
                (project_id,),
            )
        ]
        return {"project_id": project_id, "files": f_rows, "folders": d_rows}

    def restore_proposed_state(self, project_id: int, snapshot: dict[str, Any]) -> None:
        """Restore a previously captured proposed structure snapshot."""
        if snapshot.get("project_id") != project_id:
            raise ValueError("Snapshot project_id mismatch.")
        self.db.execute("DELETE FROM proposed_folders WHERE project_id = ?", (project_id,))
        for d in snapshot["folders"]:
            self.db.execute(
                "INSERT INTO proposed_folders(project_id, rel_path, origin_rel, created_at) VALUES(?,?,?,?)",
                (project_id, d["rel_path"], d["origin_rel"], d["created_at"]),
            )
        for f in snapshot["files"]:
            self.db.execute(
                "UPDATE files SET classification = ?, classified_by_user = ?, proposed_rel_path = ?, "
                "dest_overridden = ?, last_updated = ? WHERE id = ?",
                (
                    f["classification"],
                    f["classified_by_user"],
                    f["proposed_rel_path"],
                    f["dest_overridden"],
                    f["last_updated"],
                    f["id"],
                ),
            )
        self.db.commit()

    def set_destination_root(self, project_id: int, dest_root: str | None) -> None:
        """Persist the selected organization destination folder for a project's session."""
        proj = self.project(project_id)
        self.get_or_create_review_session(project_id, proj.get("rel_path", ""))
        self.db.execute(
            "UPDATE review_sessions SET destination_root = ?, updated_at = ? WHERE project_id = ?",
            (dest_root, utcnow(), project_id),
        )
        self.db.commit()

    def get_destination_root(self, project_id: int) -> str | None:
        row = self.db.one(
            "SELECT destination_root FROM review_sessions WHERE project_id = ?",
            (project_id,),
        )
        return row["destination_root"] if row is not None else None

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
