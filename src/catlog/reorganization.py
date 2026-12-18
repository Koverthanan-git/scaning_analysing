"""Classification and proposed-structure reorganization engine.

Generates an organization plan from a project's proposed structure:
- Initial scan preserves the original project directory hierarchy.
- Classifying files maps them automatically into Important/, Unimportant/, or Unverified/.
- Manual proposed edits (new/renamed folders, moved files/directories) override the
  destination path without mutating file classifications or touching disk.

Non-destructive: original files are never moved or deleted. Files are copied
only after explicit confirmation, preserving file metadata via ``shutil.copy2``.
"""
from __future__ import annotations

import shutil
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .catalog import Catalog, validate_folder_name


@dataclass
class FileMapping:
    """A single source-to-destination mapping."""
    file_id: int
    source_path: Path
    dest_path: Path
    classification: str
    rel_path: str
    size: int
    proposed_rel_path: str = ""
    dest_overridden: bool = False
    collision: bool = False
    collision_reason: str | None = None


@dataclass
class ReorganizationPlan:
    """Complete reorganization plan for a project."""
    project_id: int
    project_name: str
    output_root: Path
    mappings: list[FileMapping] = field(default_factory=list)
    collisions: list[FileMapping] = field(default_factory=list)
    created_folders: list[str] = field(default_factory=list)
    renamed_folders: list[tuple[str, str]] = field(default_factory=list)
    unresolved_count: int = 0
    stats: dict[str, int] = field(default_factory=dict)
    dry_run: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "project_name": self.project_name,
            "output_root": str(self.output_root),
            "dry_run": self.dry_run,
            "total_files": len(self.mappings),
            "collisions": len(self.collisions),
            "created_folders": self.created_folders,
            "renamed_folders": [{"from": a, "to": b} for a, b in self.renamed_folders],
            "unresolved_count": self.unresolved_count,
            "stats": self.stats,
            "mappings": [
                {
                    "file_id": m.file_id,
                    "source": str(m.source_path),
                    "destination": str(m.dest_path),
                    "classification": m.classification,
                    "rel_path": m.rel_path,
                    "proposed_rel_path": m.proposed_rel_path,
                    "dest_overridden": m.dest_overridden,
                    "size": m.size,
                    "collision": m.collision,
                    "collision_reason": m.collision_reason,
                }
                for m in self.mappings
            ],
        }

    def preview_text(self) -> str:
        """Human-readable preview showing original paths, proposed destinations, folders, conflicts, and unresolved counts."""
        lines = [
            f"Reorganization Plan: {self.project_name}",
            f"Output root: {self.output_root}",
            f"Mode: {'DRY RUN (no files will be copied)' if self.dry_run else 'LIVE'}",
            "",
        ]
        if self.created_folders:
            lines.append(f"NEWLY CREATED FOLDERS ({len(self.created_folders)}):")
            for folder in self.created_folders:
                lines.append(f"  + {self.output_root / folder}")
            lines.append("")
        if self.renamed_folders:
            lines.append(f"RENAMED / MOVED FOLDERS ({len(self.renamed_folders)}):")
            for orig, new in self.renamed_folders:
                lines.append(f"  {orig}/  ->  {new}/")
            lines.append("")

        for cls in ("important", "unimportant", "unverified"):
            cls_maps = [m for m in self.mappings if m.classification == cls]
            if not cls_maps:
                continue
            lines.append(f"{cls.capitalize()} ({len(cls_maps)} file(s)):")
            for m in cls_maps:
                marker = "  [CONFLICT] " if m.collision else ("  [CUSTOM] " if m.dest_overridden else "      ")
                reason = f" ({m.collision_reason})" if m.collision_reason else ""
                lines.append(f"{marker}{m.rel_path}  ->  {m.dest_path}{reason}")
            lines.append("")

        if self.collisions:
            lines.append("FILENAME CONFLICTS DETECTED:")
            for m in self.collisions:
                lines.append(f"  - {m.rel_path} -> {m.dest_path}: {m.collision_reason}")
            lines.append("Resolve conflicts in the Proposed Structure tree before applying.")
            lines.append("")
        if self.unresolved_count:
            lines.append(f"UNRESOLVED CLASSIFICATIONS: {self.unresolved_count} unverified file(s) remaining.")
        lines.append(f"Statistics: {self.stats}")
        return "\n".join(lines)


def generate_plan(
    catalog: Catalog,
    project_id: int,
    output_root: str | Path,
    dry_run: bool = True,
) -> ReorganizationPlan:
    """Generate a reorganization plan from the project's current proposed structure."""
    output_root = Path(output_root).expanduser().resolve()
    struct = catalog.get_proposed_structure(project_id)
    project_name = struct["project_name"]
    project_root = catalog.db.project_abs_path(project_id)

    files = struct["files"]
    target_counts = Counter(f["proposed_path"] for f in files)

    mappings: list[FileMapping] = []
    collisions: list[FileMapping] = []
    stats = {"important": 0, "unimportant": 0, "unverified": 0, "total": 0, "unclassified": 0}
    unresolved_count = 0

    for f in files:
        classification = f.get("classification", "unverified")
        if classification not in ("important", "unimportant", "unverified"):
            stats["unclassified"] += 1
            continue
        if classification == "unverified":
            unresolved_count += 1

        source_path = project_root / f["rel_path"]
        proposed_rel = f["proposed_path"]
        dest_path = output_root / proposed_rel

        reason: str | None = None
        if target_counts[proposed_rel] > 1:
            reason = f"multiple files map to '{proposed_rel}'"
        elif dest_path.exists():
            reason = f"destination file already exists on disk at '{dest_path.name}'"

        is_collision = reason is not None
        mapping = FileMapping(
            file_id=f["id"],
            source_path=source_path,
            dest_path=dest_path,
            classification=classification,
            rel_path=f["rel_path"],
            size=f["size"],
            proposed_rel_path=proposed_rel,
            dest_overridden=bool(f.get("dest_overridden")),
            collision=is_collision,
            collision_reason=reason,
        )
        mappings.append(mapping)
        if is_collision:
            collisions.append(mapping)
        stats[classification] += 1
        stats["total"] += 1

    mappings.sort(key=lambda m: (m.classification, m.proposed_rel_path.lower(), m.rel_path.lower()))

    return ReorganizationPlan(
        project_id=project_id,
        project_name=project_name,
        output_root=output_root,
        mappings=mappings,
        collisions=collisions,
        created_folders=struct["created_folders"],
        renamed_folders=struct["renamed_folders"],
        unresolved_count=unresolved_count,
        stats=stats,
        dry_run=dry_run,
    )


def apply_plan(plan: ReorganizationPlan, confirm: bool = True) -> dict[str, Any]:
    """Apply a reorganization plan by creating folders and copying files safely.

    Original files are never moved or deleted. Existing destination files are
    never overwritten. Returns a result summary.
    """
    if plan.dry_run and not confirm:
        return {"applied": 0, "skipped": len(plan.mappings), "reason": "dry run"}

    applied = 0
    skipped = 0
    errors: list[str] = []

    for folder_rel in plan.created_folders:
        try:
            (plan.output_root / folder_rel).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            errors.append(f"Error creating folder {folder_rel}: {exc}")

    for m in plan.mappings:
        if m.collision:
            skipped += 1
            errors.append(f"Skipped {m.source_path.name}: {m.collision_reason or 'collision unresolved'}")
            continue
        if not m.source_path.exists():
            skipped += 1
            errors.append(f"Skipped {m.source_path.name}: source file not found")
            continue
        if m.dest_path.exists():
            skipped += 1
            errors.append(f"Skipped {m.source_path.name}: destination already exists")
            continue
        try:
            m.dest_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(m.source_path), str(m.dest_path))
            applied += 1
        except OSError as exc:
            skipped += 1
            errors.append(f"Error copying {m.source_path.name}: {exc}")

    return {
        "applied": applied,
        "skipped": skipped,
        "errors": errors,
        "output_root": str(plan.output_root),
    }


def plan_preview(catalog: Catalog, project_id: int, output_root: str | Path) -> str:
    """Generate a plan and return its text preview."""
    plan = generate_plan(catalog, project_id, output_root, dry_run=True)
    return plan.preview_text()


def create_destination_folder(parent_dir: str | Path, folder_name: str) -> Path:
    """Create a validated folder inside ``parent_dir`` without overwriting existing items."""
    parent = Path(parent_dir).expanduser().resolve()
    if not parent.is_dir():
        raise FileNotFoundError(f"parent folder not found: {parent}")
    name = validate_folder_name(folder_name)
    target = (parent / name).resolve()
    if target.parent != parent:
        raise ValueError("Invalid folder name.")
    if target.exists():
        raise FileExistsError(f"'{name}' already exists in {parent}.")
    target.mkdir(parents=False, exist_ok=False)
    return target
