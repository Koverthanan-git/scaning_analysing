"""Tests for intelligent project discovery."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from catlog.discovery import discover_projects, discover_archive, ProjectCandidate


class TestDiscovery:
    def _write(self, path: Path, content: str = "x") -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def test_detects_project_with_manifest(self, tmp_path):
        """A directory with a manifest file is detected as a project."""
        proj = tmp_path / "myproject"
        self._write(proj / "package.json", '{"name": "myproject"}')
        self._write(proj / "src" / "main.js", "console.log('hi');")

        cands = discover_projects(tmp_path, threshold=0.1)
        rels = {c.rel_path for c in cands}
        assert "myproject/" in rels or "myproject" in rels

    def test_detects_git_repo(self, tmp_path):
        """A directory with a .git subdir is detected as a project."""
        proj = tmp_path / "repo"
        (proj / ".git").mkdir(parents=True)
        self._write(proj / "README.md", "# hello")

        cands = discover_projects(tmp_path, threshold=0.1)
        assert any(c.rel_path == "repo/" and c.has_git for c in cands)

    def test_threshold_filters_low_confidence(self, tmp_path):
        """Directories below the threshold are excluded."""
        plain = tmp_path / "just_a_folder"
        self._write(plain / "random.txt", "stuff")

        proj = tmp_path / "realproj"
        self._write(proj / "package.json", '{}')

        cands = discover_projects(tmp_path, threshold=0.5)
        # Real project with manifest should be above threshold, plain folder below
        assert any(c.rel_path == "realproj/" for c in cands)
        assert not any(c.rel_path == "just_a_folder/" for c in cands)

    def test_root_included_when_no_candidates_pass_threshold(self, tmp_path):
        """If nothing passes threshold, the highest-scoring candidate is returned."""
        plain = tmp_path / "folder"
        self._write(plain / "file.txt", "x")
        cands = discover_projects(tmp_path, threshold=0.99)
        assert len(cands) >= 1

    def test_confidence_score_range(self, tmp_path):
        """Confidence scores are always between 0 and 1."""
        proj = tmp_path / "proj"
        self._write(proj / "package.json", '{}')
        cands = discover_projects(tmp_path, threshold=0.0)
        for c in cands:
            assert 0.0 <= c.confidence <= 1.0

    def test_candidate_has_required_fields(self, tmp_path):
        """ProjectCandidate exposes all required fields."""
        proj = tmp_path / "proj"
        self._write(proj / "package.json", '{}')
        cands = discover_projects(tmp_path, threshold=0.0)
        c = cands[0]
        assert isinstance(c, ProjectCandidate)
        assert c.path is not None
        assert isinstance(c.rel_path, str)
        assert isinstance(c.depth, int)
        assert isinstance(c.file_count, int)
        assert isinstance(c.indicators, list)

    def test_discover_archive_zip(self, tmp_path):
        """discover_archive lists entries of a zip file."""
        import zipfile

        zip_path = tmp_path / "test.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("file1.txt", "hello")
            zf.writestr("subdir/file2.txt", "world")

        res = discover_archive(zip_path)
        assert res["format"] == "zip"
        assert res["total_entries"] == 2
        names = {e["name"] for e in res["entries"]}
        assert "file1.txt" in names
        assert "subdir/file2.txt" in names

    def test_discover_archive_unsupported(self, tmp_path):
        """Unsupported archive format returns an error."""
        txt = tmp_path / "not_archive.xyz"
        txt.write_text("not an archive")
        res = discover_archive(txt)
        assert "error" in res

    def test_discover_nonexistent_path_raises(self, tmp_path):
        """Scanning a nonexistent path raises FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            discover_projects(tmp_path / "does_not_exist")

    def test_list_mounted_volumes_returns_usage(self):
        from catlog.discovery import list_mounted_volumes

        vols = list_mounted_volumes()
        assert len(vols) >= 1
        assert all({"name", "path", "total_bytes", "free_bytes"}.issubset(v) for v in vols)

    def test_detects_csproj_and_sln_patterns(self, tmp_path):
        proj = tmp_path / "DotNetApp"
        self._write(proj / "MyApp.sln", "Microsoft Visual Studio Solution File")
        cands = discover_projects(tmp_path, threshold=0.1)
        assert any(c.rel_path == "DotNetApp/" and "MyApp.sln" in c.manifest_files for c in cands)
