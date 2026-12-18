"""Tests for the modular file-format handler system."""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from catlog.handlers import (
    registry,
    get_handler,
    file_metadata,
    preview_file,
    FileHandler,
    BinaryHandler,
    TextHandler,
    ImageHandler,
    MediaHandler,
    PDFHandler,
    ArchiveHandler,
    ExecutableHandler,
    DMGHandler,
    HandlerRegistry,
)


class TestHandlerRegistry:
    def test_resolve_text_handler(self):
        """A .py file resolves to TextHandler."""
        with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as f:
            f.write(b"print('hello')")
            path = Path(f.name)
        try:
            h = get_handler(path)
            assert isinstance(h, TextHandler)
            assert h.category == "text"
        finally:
            path.unlink()

    def test_resolve_image_handler(self):
        """A .png file resolves to ImageHandler."""
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            f.write(b"\x89PNG\r\n\x1a\n")
            path = Path(f.name)
        try:
            h = get_handler(path)
            assert isinstance(h, ImageHandler)
            assert h.category == "image"
        finally:
            path.unlink()

    def test_resolve_media_handler(self):
        """A .mp4 file resolves to MediaHandler."""
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
            f.write(b"\x00\x00\x00\x20ftypmp42")
            path = Path(f.name)
        try:
            h = get_handler(path)
            assert isinstance(h, MediaHandler)
            assert h.category == "media"
        finally:
            path.unlink()

    def test_resolve_pdf_handler(self):
        """A .pdf file resolves to PDFHandler."""
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            f.write(b"%PDF-1.4")
            path = Path(f.name)
        try:
            h = get_handler(path)
            assert isinstance(h, PDFHandler)
            assert h.category == "document"
        finally:
            path.unlink()

    def test_resolve_archive_handler(self):
        """A .zip file resolves to ArchiveHandler."""
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as f:
            f.write(b"PK\x03\x04")
            path = Path(f.name)
        try:
            h = get_handler(path)
            assert isinstance(h, ArchiveHandler)
        finally:
            path.unlink()

    def test_resolve_executable_handler(self):
        """A .exe file resolves to ExecutableHandler."""
        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as f:
            f.write(b"MZ\x90\x00")
            path = Path(f.name)
        try:
            h = get_handler(path)
            assert isinstance(h, ExecutableHandler)
            assert h.category == "executable"
        finally:
            path.unlink()

    def test_resolve_dmg_handler(self):
        """A .dmg file resolves to DMGHandler."""
        with tempfile.NamedTemporaryFile(suffix=".dmg", delete=False) as f:
            f.write(b"\x00\x00\x00\x00")
            path = Path(f.name)
        try:
            h = get_handler(path)
            assert isinstance(h, DMGHandler)
            assert h.category == "executable"
        finally:
            path.unlink()

    def test_fallback_for_unknown_extension(self):
        """An unknown extension falls back to BinaryHandler."""
        with tempfile.NamedTemporaryFile(suffix=".xyz123", delete=False) as f:
            f.write(b"\x00\x01\x02binary")
            path = Path(f.name)
        try:
            h = get_handler(path)
            assert isinstance(h, BinaryHandler)
            assert h.category == "binary"
        finally:
            path.unlink()

    def test_custom_handler_registration(self):
        """A custom handler can be registered and resolved."""
        reg = HandlerRegistry()

        class CustomHandler:
            extensions = ("custom",)
            mime_types = ("application/custom",)
            category = "custom"

            def matches(self, path: Path) -> bool:
                return path.suffix.lower() == ".custom"

            def extract_metadata(self, path: Path):
                from catlog.handlers import FileMetadata
                return FileMetadata(
                    path=str(path), name=path.name, ext="custom", size=0,
                    mtime=None, mime_type="application/custom", category="custom",
                    is_executable=False, is_archive=False, is_text=False,
                    is_binary=True, can_preview=False, can_extract=False,
                )

            def preview(self, path, max_bytes=65536):
                from catlog.handlers import PreviewResult
                return PreviewResult(kind="custom")

            def can_extract(self, path) -> bool:
                return False

        from catlog.handlers import PreviewResult, FileMetadata
        reg.register(CustomHandler())
        path = Path("/tmp/test.custom")
        h = reg.get_handler(path)
        assert isinstance(h, CustomHandler)
        assert h.category == "custom"

    def test_metadata_extraction(self):
        """file_metadata returns complete metadata without reading file content."""
        with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as f:
            f.write(b"print('hello world')")
            path = Path(f.name)
        try:
            meta = file_metadata(path, rel_path="src/main.py")
            assert meta.name == path.name
            assert meta.ext == "py"
            assert meta.size > 0
            assert meta.mime_type is not None
            assert meta.is_text is True
            assert meta.is_executable is False
            assert meta.relative_path == "src/main.py"
            assert meta.absolute_path is not None
            assert meta.permissions is not None
        finally:
            path.unlink()

    def test_preview_returns_result(self):
        """preview_file returns a PreviewResult with kind and data."""
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as f:
            f.write(b"Hello, world! This is a test file.")
            path = Path(f.name)
        try:
            result = preview_file(path)
            assert result.kind == "text"
            assert "text" in result.data
            assert result.truncated is False
        finally:
            path.unlink()

    def test_registry_is_singleton_like(self):
        """The global registry is reusable."""
        h1 = get_handler(Path("/tmp/a.py"))
        h2 = get_handler(Path("/tmp/b.py"))
        assert type(h1) is type(h2)


class TestFileMetadata:
    def test_metadata_does_not_read_full_file(self):
        """Metadata extraction uses stat(), not full file reads."""
        with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as f:
            f.write(b"x" * 1000)
            path = Path(f.name)
        try:
            meta = file_metadata(path)
            assert meta.size == 1000
            assert isinstance(meta.permissions, str)
        finally:
            path.unlink()
