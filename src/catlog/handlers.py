"""Modular file-format handler architecture.

Handlers are registered by extension and MIME type. Each handler defines:
- Supported extensions
- MIME-type / signature checks
- Metadata extraction (without reading the whole file)
- Content preview capabilities
- Structural analysis
- Whether the file is supported for detailed inspection
- Safe fallback behavior

New handlers can be registered without modifying the core scanning or
classification logic.
"""
from __future__ import annotations

import mimetypes
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .preview import (
    EXECUTABLE_EXTS, IMAGE_EXTS, SVG_EXTS, HEIC_EXTS, VIDEO_EXTS, AUDIO_EXTS,
    PDF_EXTS, OFFICE_ZIP_EXTS, ZIP_EXTS, TAR_SUFFIXES, NOTEBOOK_EXTS,
    CSV_EXTS, JSON_EXTS, MARKDOWN_EXTS, TEXT_EXTS as PREVIEW_TEXT_EXTS,
    MAX_TEXT_BYTES, MAX_ARCHIVE_ENTRIES, MAX_CSV_ROWS,
    inspect_file_preview, read_archive_member, extract_archive_member,
    inspect_dmg_contents, generate_thumbnail, find_default_app,
    _read_text_sample, _safe_member_rel,
)
from .enrich import peek


@dataclass
class FileMetadata:
    """Extracted file metadata. Never reads the full file content."""
    path: str
    name: str
    ext: str
    size: int
    mtime: int | None
    mime_type: str | None
    category: str
    is_executable: bool
    is_archive: bool
    is_text: bool
    is_binary: bool
    can_preview: bool
    can_extract: bool
    relative_path: str | None = None
    absolute_path: str | None = None
    signature: str | None = None
    permissions: str | None = None


@dataclass
class PreviewResult:
    """Result of a file preview operation."""
    kind: str  # text, image, video, audio, pdf, archive, office, notebook, csv, json, markdown, binary, error, missing
    data: dict[str, Any] = field(default_factory=dict)
    truncated: bool = False
    error: str | None = None


class FileHandler(Protocol):
    """Protocol for file format handlers."""

    extensions: tuple[str, ...] = ()
    mime_types: tuple[str, ...] = ()
    category: str = "binary"

    def matches(self, path: Path) -> bool:
        """Return True if this handler can handle the given file."""
        ...

    def extract_metadata(self, path: Path) -> FileMetadata:
        """Extract metadata without reading the full file."""
        ...

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        """Generate a preview of the file contents."""
        ...

    def can_extract(self, path: Path) -> bool:
        """Return True if the file supports safe entry extraction."""
        ...


class BaseHandler:
    """Base implementation with shared utilities."""

    extensions: tuple[str, ...] = ()
    mime_types: tuple[str, ...] = ()
    category: str = "binary"

    def matches(self, path: Path) -> bool:
        ext = path.suffix.lower().lstrip(".")
        return ext in self.extensions

    def extract_metadata(self, path: Path) -> FileMetadata:
        try:
            st = path.stat(follow_symlinks=False)
            size = st.st_size
            mtime = int(st.st_mtime)
            perms = oct(st.st_mode & 0o777)
        except OSError:
            size = 0
            mtime = None
            perms = None
        ext = path.suffix.lower().lstrip(".")
        mime_type, _ = mimetypes.guess_type(str(path))
        return FileMetadata(
            path=str(path),
            name=path.name,
            ext=ext,
            size=size,
            mtime=mtime,
            mime_type=mime_type,
            category=self.category,
            is_executable=ext in EXECUTABLE_EXTS,
            is_archive=ext in (ZIP_EXTS | OFFICE_ZIP_EXTS) or _is_tar_suffix(path),
            is_text=ext in PREVIEW_TEXT_EXTS or ext in MARKDOWN_EXTS,
            is_binary=ext not in PREVIEW_TEXT_EXTS and ext not in MARKDOWN_EXTS and ext not in IMAGE_EXTS,
            can_preview=True,
            can_extract=ext in (ZIP_EXTS | OFFICE_ZIP_EXTS) or _is_tar_suffix(path),
            absolute_path=str(path.resolve()),
            permissions=perms,
        )

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        info = inspect_file_preview(path)
        return PreviewResult(
            kind=info.get("kind", "binary"),
            data={k: v for k, v in info.items() if k not in ("path", "name", "ext", "size", "mtime", "is_executable", "can_extract")},
            truncated=info.get("truncated", False),
            error=info.get("error"),
        )

    def can_extract(self, path: Path) -> bool:
        ext = path.suffix.lower().lstrip(".")
        return ext in (ZIP_EXTS | OFFICE_ZIP_EXTS) or _is_tar_suffix(path)


def _is_tar_suffix(path: Path) -> bool:
    low = path.name.lower()
    return any(low.endswith(suf) for suf in TAR_SUFFIXES)


# ----------------------------------------------------------------------
# Concrete handlers
# ----------------------------------------------------------------------

class TextHandler(BaseHandler):
    extensions = tuple(sorted(PREVIEW_TEXT_EXTS | MARKDOWN_EXTS | {"log", "ini", "cfg", "conf", "xml", "html", "css", "scss", "sql", "toml", "yaml", "yml", "r", "tex"}))
    mime_types = ("text/", "application/json", "application/xml", "application/javascript")
    category = "text"

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        txt, truncated, is_bin = _read_text_sample(path, max_bytes)
        if is_bin:
            return PreviewResult(kind="binary", error="File contains null bytes; treated as binary.", truncated=truncated)
        return PreviewResult(kind="text", data={"text": txt, "charset": "utf-8"}, truncated=truncated)


class ImageHandler(BaseHandler):
    extensions = tuple(sorted(IMAGE_EXTS | SVG_EXTS | HEIC_EXTS))
    mime_types = ("image/",)
    category = "image"

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        info = inspect_file_preview(path)
        kind = info.get("kind", "image")
        return PreviewResult(kind=kind, data=info, truncated=False)


class MediaHandler(BaseHandler):
    extensions = tuple(sorted(VIDEO_EXTS | AUDIO_EXTS))
    mime_types = ("video/", "audio/")
    category = "media"

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        info = inspect_file_preview(path)
        kind = info.get("kind", "media")
        return PreviewResult(kind=kind, data=info, truncated=False)


class PDFHandler(BaseHandler):
    extensions = tuple(sorted(PDF_EXTS))
    mime_types = ("application/pdf",)
    category = "document"

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        info = inspect_file_preview(path)
        return PreviewResult(kind="pdf", data=info, truncated=False)


class ArchiveHandler(BaseHandler):
    extensions = tuple(sorted(ZIP_EXTS | OFFICE_ZIP_EXTS))
    mime_types = ("application/zip", "application/x-tar", "application/gzip")
    category = "archive"

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        info = inspect_file_preview(path)
        return PreviewResult(kind="archive", data=info, truncated=False)

    def can_extract(self, path: Path) -> bool:
        return True

    def extract_member(self, path: Path, member_name: str, dest_dir: Path) -> Path:
        return extract_archive_member(path, member_name, dest_dir)

    def read_member(self, path: Path, member_name: str, max_bytes: int = MAX_TEXT_BYTES) -> dict[str, Any]:
        return read_archive_member(path, member_name, max_bytes)


class TarHandler(BaseHandler):
    extensions = tuple()
    mime_types = ("application/x-tar", "application/gzip")
    category = "archive"

    def matches(self, path: Path) -> bool:
        return _is_tar_suffix(path)

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        info = inspect_file_preview(path)
        return PreviewResult(kind="archive", data=info, truncated=False)

    def can_extract(self, path: Path) -> bool:
        return True

    def extract_member(self, path: Path, member_name: str, dest_dir: Path) -> Path:
        return extract_archive_member(path, member_name, dest_dir)

    def read_member(self, path: Path, member_name: str, max_bytes: int = MAX_TEXT_BYTES) -> dict[str, Any]:
        return read_archive_member(path, member_name, max_bytes)


class OfficeHandler(BaseHandler):
    extensions = tuple(sorted(OFFICE_ZIP_EXTS))
    mime_types = (
        "application/vnd.openxmlformats-officedocument.",
        "application/vnd.ms-",
    )
    category = "document"

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        info = inspect_file_preview(path)
        return PreviewResult(kind="office", data=info, truncated=False)


class NotebookHandler(BaseHandler):
    extensions = tuple(sorted(NOTEBOOK_EXTS))
    mime_types = ("application/x-ipynb+json", "application/json")
    category = "notebook"

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        info = inspect_file_preview(path)
        return PreviewResult(kind="notebook", data=info, truncated=False)


class CSVHandler(BaseHandler):
    extensions = tuple(sorted(CSV_EXTS))
    mime_types = ("text/csv", "text/tab-separated-values")
    category = "data"

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        info = inspect_file_preview(path)
        return PreviewResult(kind="csv", data=info, truncated=info.get("truncated", False))


class JSONHandler(BaseHandler):
    extensions = tuple(sorted(JSON_EXTS))
    mime_types = ("application/json",)
    category = "data"

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        info = inspect_file_preview(path)
        return PreviewResult(kind="json", data=info, truncated=info.get("truncated", False))


class ExecutableHandler(BaseHandler):
    # dmg has its own DMGHandler; zip/jar/apk/ipa have ArchiveHandler
    extensions = tuple(sorted(EXECUTABLE_EXTS - ZIP_EXTS - OFFICE_ZIP_EXTS - {"dmg"}))
    mime_types = ("application/x-executable", "application/x-msdownload", "application/x-apple-diskimage")
    category = "executable"

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        info = inspect_file_preview(path)
        return PreviewResult(kind="executable", data=info, truncated=False)

    def can_extract(self, path: Path) -> bool:
        return False


class DMGHandler(BaseHandler):
    extensions = ("dmg",)
    mime_types = ("application/x-apple-diskimage",)
    category = "executable"

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        info = inspect_file_preview(path)
        return PreviewResult(kind="dmg", data=info, truncated=False)

    def inspect_contents(self, path: Path, timeout: int = 20) -> dict[str, Any]:
        return inspect_dmg_contents(path, timeout)


class BinaryHandler(BaseHandler):
    """Fallback handler for any unrecognized file type."""
    extensions = tuple()
    mime_types = ()
    category = "binary"

    def matches(self, path: Path) -> bool:
        return True  # matches everything as fallback

    def preview(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        info = inspect_file_preview(path)
        if info.get("kind") == "binary":
            return PreviewResult(kind="binary", data={"size": info.get("size", 0)}, truncated=False)
        return PreviewResult(kind="binary", data=info, truncated=False)


# ----------------------------------------------------------------------
# Registry
# ----------------------------------------------------------------------

class HandlerRegistry:
    """Registry of file format handlers. Resolves the best handler for a path."""

    def __init__(self) -> None:
        self._by_ext: dict[str, list[FileHandler]] = {}
        self._by_mime: dict[str, list[FileHandler]] = {}
        self._fallback: FileHandler | None = None
        self._register_defaults()

    def _register_defaults(self) -> None:
        handlers: list[FileHandler] = [
            TextHandler(),
            ImageHandler(),
            MediaHandler(),
            PDFHandler(),
            ArchiveHandler(),
            TarHandler(),
            OfficeHandler(),
            NotebookHandler(),
            CSVHandler(),
            JSONHandler(),
            ExecutableHandler(),
            DMGHandler(),
        ]
        for h in handlers:
            self.register(h)
        self._fallback = BinaryHandler()

    def register(self, handler: FileHandler) -> None:
        """Register a handler. Extensions are matched case-insensitively."""
        for ext in handler.extensions:
            self._by_ext.setdefault(ext.lower(), []).append(handler)
        for mime in handler.mime_types:
            self._by_mime.setdefault(mime.lower(), []).append(handler)

    def get_handler(self, path: Path) -> FileHandler:
        """Return the most specific handler for the given path."""
        ext = path.suffix.lower().lstrip(".")
        if ext in self._by_ext:
            # Prefer handlers that explicitly list this extension over catch-alls
            candidates = self._by_ext[ext]
            # Non-fallback handlers first
            for h in candidates:
                if not isinstance(h, BinaryHandler):
                    return h
            return candidates[0]
        # Try MIME type
        mime_type, _ = mimetypes.guess_type(str(path))
        if mime_type:
            mime_key = mime_type.split("/")[0].lower()
            for prefix, handlers in self._by_mime.items():
                if mime_key == prefix.split("/")[0].lower():
                    for h in handlers:
                        if not isinstance(h, BinaryHandler):
                            return h
        return self._fallback

    def metadata(self, path: Path, rel_path: str | None = None) -> FileMetadata:
        """Extract metadata for a file using its handler."""
        handler = self.get_handler(path)
        meta = handler.extract_metadata(path)
        if rel_path is not None:
            meta.relative_path = rel_path
        return meta

    def preview_file(self, path: Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
        """Preview a file using its handler."""
        handler = self.get_handler(path)
        return handler.preview(path, max_bytes)


# Global registry instance
registry = HandlerRegistry()


def get_handler(path: str | Path) -> FileHandler:
    """Convenience: resolve the handler for a path."""
    return registry.get_handler(Path(path))


def file_metadata(path: str | Path, rel_path: str | None = None) -> FileMetadata:
    """Convenience: extract metadata for a file."""
    return registry.metadata(Path(path), rel_path)


def preview_file(path: str | Path, max_bytes: int = MAX_TEXT_BYTES) -> PreviewResult:
    """Convenience: preview a file through its handler."""
    return registry.preview_file(Path(path), max_bytes)
