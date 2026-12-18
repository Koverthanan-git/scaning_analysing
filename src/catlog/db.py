"""SQLite access layer. The only module that knows connection details."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = "1"


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: str | Path):
        path = str(path)
        if path != ":memory:":
            path = str(Path(path).expanduser())
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA_PATH.read_text())
        self._migrate()
        self.conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)", (SCHEMA_VERSION,)
        )
        self.conn.commit()

    def _table_columns(self, table: str) -> set[str]:
        rows = self.query(f"PRAGMA table_info({table})")
        return {r["name"] for r in rows}

    def _migrate(self) -> None:
        """Add new columns to existing tables for databases created before schema upgrades."""
        file_cols = self._table_columns("files")
        if "classification" not in file_cols:
            self.execute(
                "ALTER TABLE files ADD COLUMN classification TEXT NOT NULL DEFAULT 'unverified'"
            )
        if "classified_by_user" not in file_cols:
            self.execute(
                "ALTER TABLE files ADD COLUMN classified_by_user INTEGER NOT NULL DEFAULT 0"
            )
            self.execute(
                "UPDATE files SET classified_by_user = 1 WHERE classification IN ('important', 'unimportant')"
            )
        if "review_status" not in file_cols:
            self.execute(
                "ALTER TABLE files ADD COLUMN review_status TEXT NOT NULL DEFAULT 'not_viewed'"
            )
        if "proposed_rel_path" not in file_cols:
            self.execute("ALTER TABLE files ADD COLUMN proposed_rel_path TEXT")
        if "dest_overridden" not in file_cols:
            self.execute(
                "ALTER TABLE files ADD COLUMN dest_overridden INTEGER NOT NULL DEFAULT 0"
            )
        if "last_updated" not in file_cols:
            self.execute("ALTER TABLE files ADD COLUMN last_updated TEXT")
        sess_cols = self._table_columns("review_sessions")
        if "destination_root" not in sess_cols:
            self.execute("ALTER TABLE review_sessions ADD COLUMN destination_root TEXT")
        self.execute("CREATE INDEX IF NOT EXISTS idx_files_classification ON files(classification)")
        self.execute("CREATE INDEX IF NOT EXISTS idx_files_review_status ON files(review_status)")


    # -- basic helpers -------------------------------------------------
    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, tuple(params))

    def executemany(self, sql: str, rows: Iterable[Iterable[Any]]) -> None:
        self.conn.executemany(sql, rows)

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, tuple(params)).fetchall()

    def one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, tuple(params)).fetchone()

    def commit(self) -> None:
        self.conn.commit()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        try:
            yield
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def close(self) -> None:
        self.conn.close()

    # -- domain helpers ------------------------------------------------
    def upsert_archive(self, name: str, root: str, depth: int) -> int:
        self.execute(
            """INSERT INTO archives(name, root_path, project_depth) VALUES(?,?,?)
               ON CONFLICT(name) DO UPDATE SET
                 root_path = excluded.root_path, project_depth = excluded.project_depth""",
            (name, root, depth),
        )
        self.commit()
        return self.one("SELECT id FROM archives WHERE name = ?", (name,))["id"]

    def file_abs_path(self, file_id: int) -> Path:
        row = self.one(
            """SELECT a.root_path, p.rel_path AS prel, f.rel_path AS frel
               FROM files f JOIN projects p ON p.id = f.project_id
               JOIN archives a ON a.id = p.archive_id WHERE f.id = ?""",
            (file_id,),
        )
        if row is None:
            raise KeyError(f"unknown file id {file_id}")
        return Path(row["root_path"]) / row["prel"] / row["frel"]

    def project_abs_path(self, project_id: int) -> Path:
        row = self.one(
            """SELECT a.root_path, p.rel_path FROM projects p
               JOIN archives a ON a.id = p.archive_id WHERE p.id = ?""",
            (project_id,),
        )
        if row is None:
            raise KeyError(f"unknown project id {project_id}")
        return Path(row["root_path"]) / row["rel_path"]
