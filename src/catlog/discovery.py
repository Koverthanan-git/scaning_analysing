"""Intelligent project discovery: scan a folder or archive, detect potential
project roots using structural indicators and a configurable confidence score.

Never assumes the selected root is the project. Analyzes directory structure,
file extensions, recognized manifests, and source-code patterns to score each
directory as a candidate project root.
"""
from __future__ import annotations

import os
import shutil
import sys
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Recognized project manifest files (strong signal)
MANIFEST_FILES = {
    "package.json", "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt",
    "Pipfile", "poetry.lock", "Cargo.toml", "go.mod", "pom.xml", "build.gradle",
    "build.gradle.kts", "Makefile", "CMakeLists.txt",
    "composer.json", "Gemfile", "mix.exs", "pubspec.yaml", "Cargo.lock",
    "package-lock.json", "yarn.lock",
}
MANIFEST_PATTERNS = [
    "*.prproj", "*.aep", "*.blend", "*.psd", "*.indd", "*.fcpxml", "*.dwg",
    "*.sldprt", "*.sldasm", "*.ipynb", "*.unity", "*.uproject", "*.xcodeproj",
    "*.xcworkspace", "*.csproj", "*.sln",
]

# Source code extensions (medium signal)
SOURCE_EXTS = {
    "py", "js", "ts", "jsx", "tsx", "java", "c", "cpp", "cc", "cxx", "h", "hpp",
    "cs", "go", "rs", "swift", "kt", "rb", "php", "scala", "r", "m", "mm",
    "dart", "lua", "pl", "sh", "bash", "zsh",
}

# Configuration files (lower signal)
CONFIG_EXTS = {
    "json", "yaml", "yml", "toml", "ini", "cfg", "conf", "xml", "properties",
    "env", "ini",
}

# Documentation files (weak signal)
DOC_FILES = {"readme.md", "readme.txt", "readme.rst", "license", "license.txt", "changelog.md"}

# Strong negative signals: dependency/build output directories
SKIP_DIRS = {
    "node_modules", ".git", ".svn", "__pycache__", ".venv", "venv", ".idea",
    ".vscode", ".Trash", "dist", "build", "target", "bin", "obj",
    ".gradle", ".cargo",
}

# Weight contributions to project confidence
WEIGHT_MANIFEST = 0.40
WEIGHT_SOURCE_RATIO = 0.25
WEIGHT_CONFIG = 0.15
WEIGHT_GIT = 0.10
WEIGHT_DOC = 0.05
WEIGHT_DEPTH_PENALTY = 0.05

DEFAULT_CONFIDENCE_THRESHOLD = 0.45
MAX_DISCOVERY_DEPTH = 10


@dataclass
class ProjectCandidate:
    """A detected potential project root."""
    path: Path
    rel_path: str
    depth: int
    confidence: float
    file_count: int
    dir_count: int
    total_size: int
    manifest_files: list[str] = field(default_factory=list)
    source_files: list[str] = field(default_factory=list)
    config_files: list[str] = field(default_factory=list)
    has_git: bool = False
    indicators: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "rel_path": self.rel_path,
            "depth": self.depth,
            "confidence": round(self.confidence, 3),
            "file_count": self.file_count,
            "dir_count": self.dir_count,
            "total_size": self.total_size,
            "manifest_files": self.manifest_files,
            "source_file_count": len(self.source_files),
            "config_file_count": len(self.config_files),
            "has_git": self.has_git,
            "indicators": self.indicators,
        }


def _matches_pattern(name: str, patterns: list[str]) -> bool:
    import fnmatch
    low = name.lower()
    return any(fnmatch.fnmatch(low, p.lower()) for p in patterns)


def _score_directory(
    dir_path: Path,
    rel_path: str,
    depth: int,
    files: list[Path],
    dirs: list[Path],
    all_exts: set[str],
    has_vcs: bool = False,
) -> ProjectCandidate:
    """Compute a project-likelihood score for a single directory."""
    names = [f.name.lower() for f in files]
    manifest_files = [f.name for f in files if f.name.lower() in MANIFEST_FILES or _matches_pattern(f.name, MANIFEST_PATTERNS)]
    source_files = [f for f in files if f.suffix.lower().lstrip(".") in SOURCE_EXTS]
    config_files = [f for f in files if f.suffix.lower().lstrip(".") in CONFIG_EXTS]
    doc_files = [f for f in files if f.name.lower() in DOC_FILES]
    has_git = has_vcs

    total_files = len(files)
    source_count = len(source_files)

    # --- signal scores (0..1) ---
    manifest_score = min(1.0, len(manifest_files) / 2.0)       # 2+ manifests = saturated
    source_ratio = (source_count / total_files) if total_files else 0.0
    config_score = min(1.0, len(config_files) / 5.0)           # 5+ configs = saturated
    git_score = 1.0 if has_git else 0.0
    doc_score = min(1.0, len(doc_files) / 2.0)

    # Depth penalty: shallower directories are slightly more likely to be roots
    depth_penalty = max(0.0, 1.0 - (depth * 0.05))

    confidence = (
        WEIGHT_MANIFEST * manifest_score
        + WEIGHT_SOURCE_RATIO * source_ratio
        + WEIGHT_CONFIG * config_score
        + WEIGHT_GIT * git_score
        + WEIGHT_DOC * doc_score
    ) * depth_penalty

    confidence = max(0.0, min(1.0, confidence))

    indicators: list[str] = []
    if manifest_files:
        indicators.append(f"manifests: {', '.join(manifest_files[:3])}")
    if source_count:
        indicators.append(f"source files: {source_count}")
    if has_git:
        indicators.append("git repository")
    if config_files:
        indicators.append(f"config files: {len(config_files)}")
    if doc_files:
        indicators.append(f"docs: {len(doc_files)}")

    total_size = sum(f.stat(follow_symlinks=False).st_size for f in files if f.exists())

    return ProjectCandidate(
        path=dir_path,
        rel_path=rel_path,
        depth=depth,
        confidence=confidence,
        file_count=total_files,
        dir_count=len(dirs),
        total_size=total_size,
        manifest_files=manifest_files,
        source_files=[f.name for f in source_files],
        config_files=[f.name for f in config_files],
        has_git=has_git,
        indicators=indicators,
    )


def discover_projects(
    root: str | Path,
    max_depth: int = MAX_DISCOVERY_DEPTH,
    threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    skip_dirs: set[str] | None = None,
) -> list[ProjectCandidate]:
    """Scan ``root`` recursively and return candidate project roots sorted by confidence.

    Every directory below root is evaluated. Directories at or above ``threshold``
    are returned as likely project roots. The root itself is also evaluated.
    """
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"not a directory: {root}")
    skip_dirs = skip_dirs or SKIP_DIRS

    candidates: list[ProjectCandidate] = []
    stack: list[tuple[Path, str, int]] = [(root, "", 0)]

    while stack:
        dir_path, rel, depth = stack.pop()
        try:
            entries = list(os.scandir(dir_path))
        except OSError:
            continue

        files: list[Path] = []
        dirs: list[Path] = []
        has_vcs = False
        for e in entries:
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if e.name in (".git", ".svn"):
                        has_vcs = True
                    if e.name in skip_dirs:
                        continue
                    if depth < max_depth:
                        stack.append((Path(e.path), f"{rel}{e.name}/", depth + 1))
                    dirs.append(Path(e.path))
                elif e.is_file(follow_symlinks=False):
                    files.append(Path(e.path))
            except OSError:
                continue

        cand = _score_directory(dir_path, rel, depth, files, dirs, set(), has_vcs)
        candidates.append(cand)

    # Sort: highest confidence first, then by depth (shallower first), then by path
    candidates.sort(key=lambda c: (-c.confidence, c.depth, c.rel_path))

    # Filter by threshold but always include the root if no candidates pass
    above = [c for c in candidates if c.confidence >= threshold]
    if not above and candidates:
        above = [candidates[0]]
    return above


def discover_archive(path: str | Path) -> dict[str, Any]:
    """Inspect an archive file (.zip/.tar) and list its top-level structure
    without extracting. Returns entry tree and size info."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"archive not found: {path}")
    ext = path.suffix.lower().lstrip(".")
    result: dict[str, Any] = {"path": str(path), "format": ext, "entries": [], "total_entries": 0}
    if ext in ("zip", "jar", "apk", "ipa"):
        try:
            with zipfile.ZipFile(path) as zf:
                for info in zf.infolist():
                    result["entries"].append({
                        "name": info.filename,
                        "size": info.file_size,
                        "is_dir": info.is_dir(),
                    })
                result["total_entries"] = len(result["entries"])
        except (OSError, zipfile.BadZipFile) as exc:
            result["error"] = str(exc)
    elif ext in ("tar", "gz", "tgz", "tbz2", "txz", "tar.gz", "tar.bz2", "tar.xz"):
        try:
            with tarfile.open(path, "r:*") as tf:
                for m in tf:
                    result["entries"].append({
                        "name": m.name,
                        "size": m.size,
                        "is_dir": m.isdir(),
                    })
                result["total_entries"] = len(result["entries"])
        except (OSError, tarfile.TarError) as exc:
            result["error"] = str(exc)
    else:
        result["error"] = f"unsupported archive format: .{ext}"
    return result


def list_mounted_volumes() -> list[dict[str, Any]]:
    """Return available local and external mounted storage volumes with free/total capacity."""
    candidates: list[Path] = []
    if os.name == "nt":
        import string

        for letter in string.ascii_uppercase:
            drive = Path(f"{letter}:\\")
            if drive.exists():
                candidates.append(drive)
    else:
        candidates.append(Path("/"))
        for base in (Path("/Volumes"), Path("/mnt")):
            if base.is_dir():
                try:
                    candidates.extend(sorted(p for p in base.iterdir() if p.is_dir()))
                except OSError:
                    pass
        media = Path("/media")
        if media.is_dir():
            try:
                for sub in media.iterdir():
                    if sub.is_dir():
                        candidates.extend(sorted(p for p in sub.iterdir() if p.is_dir()))
            except OSError:
                pass

    volumes: list[dict[str, Any]] = []
    seen_real: set[str] = set()
    for p in candidates:
        try:
            real = os.path.realpath(p)
            if real in seen_real:
                continue
            seen_real.add(real)
            usage = shutil.disk_usage(p)
            label = "Root (/)" if str(p) == "/" else (p.name or str(p))
            volumes.append({
                "name": label,
                "path": str(p),
                "total_bytes": usage.total,
                "used_bytes": usage.used,
                "free_bytes": usage.free,
            })
        except OSError:
            continue
    return volumes
