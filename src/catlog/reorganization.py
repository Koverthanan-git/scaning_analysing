"""Classification-based project reorganization engine.

Generates a proposed directory structure from file classifications:
    output_root/
        Important/
            main.py
            requirements.txt
        Unimportant/
            temporary.log
        Unverified/
            unknown_file.bin

Non-destructive: original files are never moved or deleted. Files are copied
to the new structure. Collisions are detected and reported before any copy.
The user must confirm before applying.
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .catalog import Catalog


@dataclass
class FileMapping:
    """A single source-to-destination mapping."""
    file_id: int
    source_path: Path
    dest_path: Path
    classification: str
    rel_path: str
    size: int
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
            "stats": self.stats,
            "mappings": [
                {
                    "file_id": m.file_id,
                    "source": str(m.source_path),
                    "destination": str(m.dest_path),
                    "classification": m.classification,
                    "rel_path": m.rel_path,
                    "size": m.size,
                    "collision": m.collision,
                    "collision_reason": m.collision_reason,
                }
                for m in self.mappings
            ],
        }

    def preview_text(self) -> str:
        """Human-readable preview of the plan."""
        lines = [
            f"Reorganization Plan: {self.project_name}",
            f"Output root: {self.output_root}",
            f"Mode: {'DRY RUN (no files will be copied)' if self.dry_run else 'LIVE'}",
            f"",
        ]
        for cls in ("important", "unimportant", "unverified"):
            cls_maps = [m for m in self.mappings if m.classification == cls]
            if not cls_maps:
                continue
            lines.append(f"  {cls.upper()} ({len(cls_maps)} file(s)):")
            dest_dir = self.output_root / cls.capitalize()
            for m in cls_maps:
                marker = "  [COLLISION] " if m.collision else "      "
                reason = f" ({m.collision_reason})" if m.collision_reason else ""
                lines.append(
                    f"{marker}{m.rel_path}  →  {dest_dir / m.source_path.name}{reason}"
                )
            lines.append("")
        if self.collisions:
            lines.append("COLLISIONS DETECTED:")
            for m in self.collisions:
                lines.append(f"  - {m.source_path.name}: {m.collision_reason}")
            lines.append("Resolve collisions before applying (rename or reclassify).")
        lines.append(f"Statistics: {self.stats}")
        return "\n".join(lines)


def _unique_destination(dest_dir: Path, filename: str, existing: set[str]) -> tuple[str, str | None]:
    """Return a non-colliding destination filename and a collision reason if renamed."""
    if filename not in existing:
        existing.add(filename)
        return filename, None
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    i = 1
    while True:
        candidate = f"{stem}_{i}{suffix}"
        if candidate not in existing:
            existing.add(candidate)
            return candidate, f"renamed to avoid collision with '{filename}'"
        i += 1


def generate_plan(
    catalog: Catalog,
    project_id: int,
    output_root: str | Path,
    dry_run: bool = True,
) -> ReorganizationPlan:
    """Generate a reorganization plan from a project's file classifications.

    Files are grouped by classification (important/unimportant/unverified)
    under the output root. Unclassified files remain in their original location
    and are not included in the plan.
    """
    output_root = Path(output_root).expanduser().resolve()
    project = catalog.project(project_id)
    project_name = project["name"]
    files = catalog.project_files(project_id)

    # Project root for resolving absolute source paths
    project_root = catalog.db.project_abs_path(project_id)

    mappings: list[FileMapping] = []
    used_names: dict[str, set[str]] = {cls: set() for cls in ("important", "unimportant", "unverified")}
    collisions: list[FileMapping] = []
    stats = {"important": 0, "unimportant": 0, "unverified": 0, "total": 0, "unclassified": 0}

    for f in files:
        classification = f.get("classification", "unverified")
        if classification not in ("important", "unimportant", "unverified"):
            stats["unclassified"] += 1
            continue

        source_path = project_root / f["rel_path"]
        dest_dir = output_root / classification.capitalize()
        filename = f["name"]

        dest_name, reason = _unique_destination(dest_dir, filename, used_names[classification])
        is_collision = reason is not None

        mapping = FileMapping(
            file_id=f["id"],
            source_path=source_path,
            dest_path=dest_dir / dest_name,
            classification=classification,
            rel_path=f["rel_path"],
            size=f["size"],
            collision=is_collision,
            collision_reason=reason,
        )
        mappings.append(mapping)
        if is_collision:
            collisions.append(mapping)
        stats[classification] += 1
        stats["total"] += 1

    mappings.sort(key=lambda m: (m.classification, m.rel_path))

    return ReorganizationPlan(
        project_id=project_id,
        project_name=project_name,
        output_root=output_root,
        mappings=mappings,
        collisions=collisions,
        stats=stats,
        dry_run=dry_run,
    )


def apply_plan(plan: ReorganizationPlan, confirm: bool = True) -> dict[str, Any]:
    """Apply a reorganization plan by copying files to the new structure.

    Original files are never moved or deleted. Existing destination files are
    never overwritten. Returns a result summary.
    """
    if plan.dry_run and not confirm:
        return {"applied": 0, "skipped": len(plan.mappings), "reason": "dry run"}

    applied = 0
    skipped = 0
    errors: list[str] = []

    for m in plan.mappings:
        if m.collision:
            skipped += 1
            errors.append(f"Skipped {m.source_path.name}: collision unresolved")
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
            # Copy with metadata preservation (mtime, etc.)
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
    """Create a validated new folder inside ``parent_dir`` without overwriting existing items."""
    parent = Path(parent_dir).expanduser().resolve()
    if not parent.is_dir():
        raise FileNotFoundError(f"parent folder not found: {parent}")
    name = folder_name.strip()
    if not name or name in (".", ".."):
        raise ValueError("Folder name cannot be empty, '.', or '..'.")
    if any(sep in name for sep in ("/", "\\", "\x00", ":")):
        raise ValueError("Folder name cannot contain path separators or ':' characters.")
    target = (parent / name).resolve()
    if target.parent != parent:
        raise ValueError("Invalid folder name.")
    if target.exists():
        raise FileExistsError(f"'{name}' already exists in {parent}.")
    target.mkdir(parents=False, exist_ok=False)
    return target
