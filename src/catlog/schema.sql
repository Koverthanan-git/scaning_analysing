-- catlog catalog schema (SQLite). Metadata only: file contents are never stored.
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS archives (
  id            INTEGER PRIMARY KEY,
  name          TEXT NOT NULL UNIQUE,
  root_path     TEXT NOT NULL,
  project_depth INTEGER NOT NULL,          -- folder depth (below root) where project folders sit
  scanned_at    TEXT,
  loose_files   INTEGER NOT NULL DEFAULT 0 -- files found above project depth (not cataloged)
);

CREATE TABLE IF NOT EXISTS projects (
  id          INTEGER PRIMARY KEY,
  archive_id  INTEGER NOT NULL REFERENCES archives(id) ON DELETE CASCADE,
  rel_path    TEXT NOT NULL,               -- relative to archive root, '/' separators
  name        TEXT NOT NULL,
  total_size  INTEGER NOT NULL DEFAULT 0,
  file_count  INTEGER NOT NULL DEFAULT 0,
  markers     TEXT NOT NULL DEFAULT '[]',  -- JSON list: project-file markers found (e.g. .git, *.prproj)
  score       REAL,                        -- 0-100, NULL = not scored yet
  coverage    REAL,                        -- share of enabled weight that could be answered (0-1)
  confidence  TEXT,                        -- low | medium | high
  breakdown   TEXT,                        -- JSON: components, missing signals, best file
  status      TEXT NOT NULL DEFAULT 'unverified'
              CHECK (status IN ('unverified','verified','rejected')),
  description TEXT NOT NULL DEFAULT '',
  ai_json     TEXT,                        -- JSON from optional AI description
  reviewed_at TEXT,
  UNIQUE (archive_id, rel_path)
);

CREATE TABLE IF NOT EXISTS files (
  id          INTEGER PRIMARY KEY,
  project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  rel_path    TEXT NOT NULL,               -- relative to project root
  name        TEXT NOT NULL,
  ext         TEXT NOT NULL,
  size        INTEGER NOT NULL,
  mtime       INTEGER,
  klass       TEXT NOT NULL,               -- format class A-F, or U (unknown extension)
  bucket_auto TEXT NOT NULL,               -- rule suggestion: outputs|resources|docs|ignored
  bucket_user TEXT,                        -- human override (drag and drop), NULL = accept suggestion
  hash        TEXT,                        -- lazy: 'q:' quick hash or 'f:' full sha1
  score       REAL,
  coverage    REAL,
  confidence  TEXT,
  breakdown   TEXT,
  classification TEXT NOT NULL DEFAULT 'unverified',  -- important|unimportant|unverified
  classified_by_user INTEGER NOT NULL DEFAULT 0,      -- 1 once explicitly classified by user
  review_status  TEXT NOT NULL DEFAULT 'not_viewed',  -- not_viewed|currently_viewing|viewed
  proposed_rel_path TEXT,                             -- NULL = auto path, else explicit relative destination
  dest_overridden INTEGER NOT NULL DEFAULT 0,         -- 1 when manually customized in proposed structure
  last_updated   TEXT,                                -- ISO timestamp of last classification/review change
  UNIQUE (project_id, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_files_project ON files(project_id);
CREATE INDEX IF NOT EXISTS idx_files_size    ON files(size);
CREATE INDEX IF NOT EXISTS idx_files_hash    ON files(hash);

CREATE TABLE IF NOT EXISTS reviews (        -- audit trail of human decisions
  id         INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  action     TEXT NOT NULL,
  at         TEXT NOT NULL,
  note       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS signal_stats (   -- learning: how often each signal agreed with the human
  signal TEXT PRIMARY KEY,
  fired  INTEGER NOT NULL DEFAULT 0,
  agreed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS review_sessions (   -- persistent review session per project
  id               INTEGER PRIMARY KEY,
  project_id       INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  root_path        TEXT NOT NULL,
  destination_root TEXT,                         -- optional saved output folder for reorganization
  sort_order       TEXT NOT NULL DEFAULT 'ascending',
  current_position INTEGER NOT NULL DEFAULT 0,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL,
  UNIQUE (project_id)
);

CREATE TABLE IF NOT EXISTS proposed_folders (  -- virtual proposed folders (not created on disk until Apply)
  id         INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  rel_path   TEXT NOT NULL,
  origin_rel TEXT,                             -- original directory rel_path if renamed/moved, else NULL
  created_at TEXT NOT NULL,
  UNIQUE (project_id, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_proposed_folders_project ON proposed_folders(project_id);

