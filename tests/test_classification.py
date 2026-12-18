"""Tests for the classification engine (classification + review status)."""
from __future__ import annotations

import pytest

from catlog.catalog import Catalog


class TestClassification:
    def test_default_classification_is_unverified(self, catalog):
        """All files start with classification='unverified' and review_status='not_viewed'."""
        files = catalog.project_files(1)
        for f in files:
            assert f["classification"] == "unverified"
            assert f["review_status"] == "not_viewed"

    def test_set_file_classification(self, catalog):
        """Setting a classification persists and is retrievable."""
        fid = catalog.db.one(
            "SELECT id FROM files WHERE project_id = 1 LIMIT 1"
        )["id"]
        catalog.set_file_classification(fid, "important", review_status="viewed")
        cls = catalog.get_file_classification(fid)
        assert cls["classification"] == "important"
        assert cls["review_status"] == "viewed"
        assert cls["last_updated"] is not None

    def test_set_classification_invalid_raises(self, catalog):
        """Invalid classification value raises ValueError."""
        fid = catalog.db.one("SELECT id FROM files WHERE project_id = 1 LIMIT 1")["id"]
        with pytest.raises(ValueError):
            catalog.set_file_classification(fid, "not-a-real-classification")

    def test_set_file_review_status(self, catalog):
        """Setting review status persists independently of classification."""
        fid = catalog.db.one(
            "SELECT id FROM files WHERE project_id = 1 LIMIT 1"
        )["id"]
        catalog.set_file_classification(fid, "unimportant")
        catalog.set_file_review_status(fid, "currently_viewing")
        cls = catalog.get_file_classification(fid)
        assert cls["review_status"] == "currently_viewing"
        assert cls["classification"] == "unimportant"

    def test_review_progress_counts(self, catalog):
        """Progress counts reflect classification and review status."""
        # Classify a couple of files
        files = catalog.project_files(1)
        fids = [f["id"] for f in files[:2]]
        catalog.set_file_classification(fids[0], "important", review_status="viewed")
        catalog.set_file_classification(fids[1], "unimportant", review_status="viewed")

        prog = catalog.get_review_progress(1)
        assert prog["total"] == len(files)
        assert prog["important"] >= 1
        assert prog["unimportant"] >= 1
        assert prog["viewed"] >= 2
        assert prog["remaining"] == prog["total"] - prog["viewed"]

    def test_get_project_files_sorted_ascending(self, catalog):
        """Files are returned in deterministic ascending order by rel_path."""
        files = catalog.get_project_files_sorted(1, "ascending")
        paths = [f["rel_path"] for f in files]
        assert paths == sorted(paths, key=lambda p: p.lower())

    def test_get_next_unviewed_file(self, catalog):
        """get_next_unviewed_file returns the next not_viewed file."""
        files = catalog.get_project_files_sorted(1, "ascending")
        # All start as not_viewed
        nf = catalog.get_next_unviewed_file(1, 0)
        assert nf is not None
        assert nf["review_status"] == "not_viewed"

        # Mark it as viewed
        catalog.set_file_review_status(nf["id"], "viewed")
        nf2 = catalog.get_next_unviewed_file(1, 0)
        assert nf2 is not None
        assert nf2["id"] != nf["id"]

    def test_get_next_unviewed_file_none_when_all_viewed(self, catalog):
        """Returns None when all files are viewed."""
        files = catalog.get_project_files_sorted(1, "ascending")
        for f in files:
            catalog.set_file_review_status(f["id"], "viewed")
        assert catalog.get_next_unviewed_file(1, 0) is None

    def test_classification_persists_in_db(self, catalog):
        """Classification is stored in the DB and persists for the session."""
        fid = catalog.db.one(
            "SELECT id FROM files WHERE project_id = 1 LIMIT 1"
        )["id"]
        catalog.set_file_classification(fid, "important", review_status="viewed")
        # Re-query from the same DB (simulates reopening)
        row = catalog.db.one(
            "SELECT classification, review_status FROM files WHERE id = ?", (fid,)
        )
        assert row["classification"] == "important"
        assert row["review_status"] == "viewed"

    def test_review_session_created(self, catalog):
        """A review session exists or can be created for a project."""
        from catlog.demo import make_demo
        import pathlib
        sid = catalog.get_or_create_review_session(1, "/tmp/test")
        assert sid is not None
        # Calling again returns the same session
        sid2 = catalog.get_or_create_review_session(1, "/tmp/test")
        assert sid == sid2

    def test_update_review_session_position(self, catalog):
        """Review session position can be updated."""
        catalog.get_or_create_review_session(1, "/tmp/test")
        catalog.update_review_session(1, 5)
        row = catalog.db.one(
            "SELECT current_position FROM review_sessions WHERE project_id = 1"
        )
        assert row["current_position"] == 5

    def test_get_file_at_position(self, catalog):
        """get_file_at_position returns the file at the given index."""
        files = catalog.get_project_files_sorted(1, "ascending")
        f0 = catalog.get_file_at_position(1, 0)
        assert f0 is not None
        assert f0["position"] == 0
        assert f0["id"] == files[0]["id"]

        # Out of range returns None
        assert catalog.get_file_at_position(1, 99999) is None

    def test_migrates_legacy_database_without_classification_columns(self, tmp_path):
        """Opening a legacy DB missing classification/review_status migrates cleanly."""
        import sqlite3
        from catlog.db import Database

        db_path = tmp_path / "legacy.db"
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE archives (id INTEGER PRIMARY KEY, name TEXT UNIQUE, root_path TEXT, project_depth INTEGER, scanned_at TEXT, loose_files INTEGER DEFAULT 0);
            CREATE TABLE projects (id INTEGER PRIMARY KEY, archive_id INTEGER, rel_path TEXT, name TEXT, total_size INTEGER DEFAULT 0, file_count INTEGER DEFAULT 0, markers TEXT DEFAULT '[]', score REAL, coverage REAL, confidence TEXT, breakdown TEXT, status TEXT DEFAULT 'unverified', description TEXT DEFAULT '', ai_json TEXT, reviewed_at TEXT);
            CREATE TABLE files (id INTEGER PRIMARY KEY, project_id INTEGER, rel_path TEXT, name TEXT, ext TEXT, size INTEGER, mtime INTEGER, klass TEXT, bucket_auto TEXT, bucket_user TEXT, hash TEXT, score REAL, coverage REAL, confidence TEXT, breakdown TEXT);
            """
        )
        conn.close()

        db = Database(db_path)
        cols = {r["name"] for r in db.query("PRAGMA table_info(files)")}
        assert {"classification", "review_status", "last_updated"}.issubset(cols)
        db.close()

    def test_file_and_directory_metadata_and_import_directory(self, catalog, tmp_path):
        fid = catalog.project_files(1)[0]["id"]
        fmeta = catalog.file_full_metadata(fid)
        assert fmeta["kind"] == "file" and fmeta["mime_type"]
        dmeta = catalog.directory_metadata(1, "")
        assert dmeta["kind"] == "directory" and dmeta["total_files"] == len(catalog.project_files(1))

        # Import standalone folder directly
        proj = tmp_path / "SoloProj"
        proj.mkdir()
        (proj / "main.py").write_text("print(1)\n")
        res = catalog.import_directory(proj)
        assert res["projects"] == 1 and res["files"] == 1
