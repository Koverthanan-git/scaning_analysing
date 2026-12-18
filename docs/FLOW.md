# catlog Architecture & Flow History

This document tracks the architecture and flow evolution of `catlog`, from the original baseline (`v0.1.0`), through the 3-pane preview workspace (`v0.2.0`), to the current Explorer-based file review and destination organization workspace (`v0.3.0`).

---

## Old Flow (Baseline v0.1.0)

### 1. End-to-End Pipeline

1. **Depth Discovery (`catlog probe <root>`)** — `scanner.py`
   - Walks folders up to `--max-depth` (default `8`), counting subfolders and project-marker matches (`.git`, `*.prproj`, `package.json`, `pyproject.toml`, etc.) per level and suggesting `project_depth`.
2. **Stage 1: Scan (`catlog scan`)** — `scanner.py`
   - Walks each configured `[[archive]]` down to its fixed `project_depth`.
   - Counts `loose_files` above `project_depth` without cataloging them.
   - Inside each project folder, walks recursively (skipping symlinks and `skip_dirs`), collecting metadata only (`rel_path`, `name`, `ext`, `size`, `mtime`) and `markers`.
   - On rescan, keeps `projects.status` and `projects.description`, clears cached project scores, and replaces `files` rows for that project.
3. **Stage 2: Rules (`rules.py`, `default_rules.toml`)**
   - Classifies every file into format class `A`–`F` or `U` (unknown extension).
   - Tokenizes paths/names (`tokens`) to produce `Claims` (`positive`, `version`, `negative`, `resource_dir`, `junk_dir`).
   - Assigns an initial `bucket_auto`: `outputs`, `resources`, `docs`, or `ignored`.
4. **Stage 3: Score (`catlog score`)** — `scoring.py`, `scorer.py`
   - Pure weighted average over answered signals in `[0, 1]`; unknown signals (`Signal(None, ...)`) are dropped and remaining enabled weights are renormalised.
   - **File signals:** `keywords` (0.30), `format` (0.25), `completeness` (0.15), `uniqueness` (0.10), `recency` (0.10), `size` (0.10), multiplied by `bucket_factor` (`outputs: 1.0`, `docs: 0.8`, `resources: 0.5`, `ignored: 0.0`).
   - **Confidence:** `coverage >= 0.8` -> `high`, `>= 0.5` -> `medium`, `< 0.5` -> `low` (stepped down one band when weak evidence is flagged, e.g. bulk-copied timestamps).
   - **Project score:** `best_file` (0.6), `output_count` (0.2), `completeness` (0.2), `ai_importance` (0.0 by default); project confidence is `min(project_band, best_file_band)`.
5. **Stage 4: Lazy Gap-Filling (`catlog enrich`, `catlog describe`)** — `enrich.py`, `ai.py`
   - Filters to projects where `confidence IS NULL OR confidence != 'high'` (unless `--all`).
   - Computes quick SHA1 (`q:` using size + first/last 1 MiB, or full SHA1 `f:` with `--full`) **only** on files whose `size >= min_hash_size` collides with another file, then rescores affected projects (including collision partners across archives).
   - `peek()` provides minimal on-demand inspection (first characters of text/README, `.zip` entry list, `.ipynb` cell counts; binary files return size only).
   - Optional AI description (`CATLOG_AI=ollama|anthropic`) sends only folder file-size listings and up to 500 chars of `README`.
6. **Stage 5: Rank & Keep-Copy Rule (`ranking.py`, `review.py`)**
   - `pick_keeper()` keeps the newest duplicate unless an older copy is strictly > 10% larger.
   - `build_batch()` filters by `archive`, `band`, `status` (default `unverified`), `size`, and orders either by uncertainty (lowest confidence -> closest to band edge 50 or 75 -> largest size) or highest score first.
7. **Stage 6 & 7: Human Review (`catlog gui`, `verify`, `reject`, `progress`)** — `review.py`, `gui/main_window.py`, `gui/treemap_widget.py`
   - **2-Pane GUI Layout:**
     - Left pane: single `QTableWidget` batch list (`Project`, `Score`, `Confidence`, `Status`, `Size`).
     - Right pane: project summary label + `QTabWidget` with 3 tabs:
       1. `Files (drag between buckets)`: 4 `QListWidget` columns (`Outputs`, `Resources`, `Docs`, `Ignored`) listing `name [score]`. Dragging items updates `bucket_user` and rescores the project. Double-clicking opens a plain `QMessageBox` showing the raw `peek()` dict.
       2. `Project map`: `TreemapWidget` sized by file bytes, colored by score (red->green) and confidence (dashed border = low). Click signal not connected.
       3. `Archive map`: `TreemapWidget` over up to 400 archive projects; clicking selects the project only if it is present in the currently loaded batch.
     - Bottom actions: `Save description`, `Describe with AI`, `Verify (important)`, `Reject`, plus per-archive progress summary.
   - All projects begin `unverified`; only human confirmation sets `verified` or `rejected` and logs to `reviews`.
8. **Stage 8: Learn (`learning.py`)**
   - `set_status()` updates `signal_stats` (`fired`, `agreed`) from the `best_file` signal values vs human decision.
   - Once a signal reaches `MIN_SAMPLES = 10`, `adjusted_weights()` scales weights by `base * (0.5 + agreed / fired)` (clamped at `1.0`) whenever `Catalog.rescore()` runs.
9. **Stage 9: Catalog (`schema.sql`, `catalog.py`)**
   - Everything stays untouched on disk; all metadata, buckets, descriptions, and review history persist in one SQLite database.

### 2. Known UX & Flow Limitations in the Old Flow

- **Crushed left batch table:** `QSplitter` lacks initial sizes, clipping `Score`, `Confidence`, `Status`, and `Size` on initial launch.
- **No inline file viewer:** Users cannot watch videos, view images/PDFs, read formatted docs/code, or browse `.zip`/`.dmg` contents inside the center of the app before verifying.
- **No native application launcher:** Users cannot open high-priority files in their installed desktop application (or check whether a required app is installed on the machine).
- **Sparse bucket UI:** Buckets display only `filename [score]` with no inline file metadata, score reason chips, or 1-click move buttons.
- **Disconnected `Project map`:** Clicking blocks in `Project map` does nothing.
- **Manual rescoring after learning:** Updating `signal_stats` during verification does not automatically rescore remaining unverified projects until `catlog score` is invoked again.

---

## New Flow (Redesigned Workspace v0.2.0)

The core scanning, rules, scoring, lazy enrichment, ranking, status, and learning pipeline (`Stages 1–5, 7–9`) remains unchanged, while **Stage 6 (Review & File Verification)** is upgraded into a 3-pane studio workspace with safe in-app viewing, container extraction, and native application launching.

### 1. 3-Pane GUI Workspace (`gui/main_window.py`, `gui/preview_widget.py`)

```text
Filter Bar (Archive, Batch size, Band, Order, Unverified only, Load batch)
├── Left Pane: Review Queue (`QTableWidget`)
│     Project path, Score, Confidence, Status, Size (resizable columns, status colors)
├── Center Pane: Live File Preview & App Launcher (`FilePreviewWidget`)
│     • Auto-loads `best_file_id` when a project is selected (or any clicked file)
│     • File header + score signal breakdown + 1-click Bucket move buttons
│     • Stacked inline viewer (media / image / PDF / text / CSV / container tree)
│     • Launcher bar: `Open in <DetectedApp>`, `Quick Look` (macOS), `Show in Finder`
└── Right Pane: File Buckets & Interactive Maps
      • Stacked `Outputs`, `Resources`, `Docs`, `Ignored` `BucketList`s
        (item counts, size metadata, pointing cursor, drag-target border highlight,
         single-click center preview, double-click app open, right-click menu)
      • Interactive `Project map` (`itemClicked` -> center preview, hover highlight)
      • Interactive `Archive map` (selects batch row or loads project directly)
Bottom Bar: Description + `Save description` + `Describe with AI` + `Reject (R)` + `Verify (V)` + Archive Progress
```

### 2. Tiered File Viewing, Safe Extraction & App Launch Flow (`preview.py`, `catalog.py`)

All inspection flows run **read-only** through `Catalog` so original archive files are never modified, moved, or silently executed:

1. **Tier 1 — Built-in Center Preview**
   - **Images & SVG** (`.png`, `.jpg`, `.jpeg`, `.gif`, `.bmp`, `.webp`, `.tiff`, `.svg`): scaled inline preview (`ScaledImageLabel` / `QSvgWidget`).
   - **Video & Audio** (`.mp4`, `.mov`, `.m4v`, `.mkv`, `.webm`, `.mp3`, `.wav`, `.flac`, `.m4a`): embedded player (`QMediaPlayer` + `QVideoWidget` when `PySide6.QtMultimedia` is active) with play/pause, scrubbing, and mute; automatically falls back to a temp thumbnail frame (`qlmanage -t` / `ffmpeg`) when headless or when a codec isn't supported.
   - **PDF** (`.pdf`): embedded multi-page `QPdfView` when `PySide6.QtPdfWidgets` is present, else temp Quick Look page thumbnail.
   - **Text / Code / Markdown / JSON / CSV / Notebooks**: Markdown rendering, syntax-safe monospace preview (64 KB sample cap), structured `.csv`/`.tsv` tables (up to 100 rows), and formatted `.ipynb` cell + output summaries.
2. **Tier 2 — Safe Read-Only Container Inspection & Temp Extraction**
   - **Archives** (`.zip`, `.tar`, `.tgz`, `.tar.gz`, `.tar.bz2`, `.tar.xz`, `.jar`, `.apk`, `.ipa`): displays the entry tree in the center pane; clicking an entry previews text/image bytes in memory, and `Extract & Open Entry` safely extracts only that entry (rejecting `..` path traversal) into a managed temporary directory (`tempfile.TemporaryDirectory`) cleaned up on window close.
   - **Office & Premiere Project Files** (`.docx`, `.pptx`, `.xlsx`, `.prproj`): extracts embedded document thumbnails/XML text (`.docx`/`.pptx`/`.xlsx`) or gzipped XML sequence and media references (`.prproj`) in memory without launching external suites.
   - **macOS Disk Images (`.dmg`)**: flagged as executable (`is_executable = True`); `Inspect DMG (Read-Only)` attaches read-only (`hdiutil attach -readonly -nobrowse -plist`) to a temporary mount point, lists top-level entries, and detaches immediately in a `finally` block.
3. **Tier 3 — Installed Application Detection & Safe Launch**
   - **OS Handler Detection** (`find_default_app`): queries macOS LaunchServices (`LSCopyDefaultApplicationURLForURL` via `ctypes`) or Linux `xdg-mime` to check whether a desktop app is registered for the file and labels the button dynamically (e.g. `Open in QuickTime Player` or `No app installed`).
   - **Executable Safety Guard**: installers and binaries (`.dmg`, `.exe`, `.msi`, `.app`, `.pkg`, `.sh`, `.jar`, `.apk`, `.ipa`) are never launched automatically; `open_in_app` blocks them unless explicitly confirmed via a warning prompt and suggests `Show in Finder` or read-only inspection.
   - **Quick Look & Reveal**: macOS `Quick Look` (`Space` / `qlmanage -p`) and `Show in Finder` / `Show in Folder` provide non-destructive inspection at any time.

---

## Explorer-Based File Review & Organization Flow (v0.3.0)

Building on `preview.py` and the core scanning/scoring engine, `v0.3.0` upgrades the desktop GUI and supporting modules (`discovery.py`, `handlers.py`, `reorganization.py`, `db.py`, `catalog.py`, `cli.py`) into a native Explorer-style file review and project organization workspace—removing explicit batch and sequence controls in favor of implicit deterministic progression.

### 1. Workspace Layout (`gui/main_window.py`)

```text
Top: StorageBrowserBar (gui/storage_browser.py)
  [Browse]  [File / Archive...]  [Storage: Mounted Volumes]  [Selected Path]  [Discover & Scan]
  [Project Selector]  [Live Review Progress]

Main 3-Pane Splitter:
├── Left: ExplorerPanel (gui/explorer_panel.py)
│     • Lazy-loaded hierarchical tree (Project -> Folders -> Files)
│     • Search filenames, filter by extension, filter by classification
│     • File-type icons, classification badges (I / U / ?), review indicators (● / ✓)
│     • Bottom: MetadataPanel (File timestamps/MIME/status or Directory aggregate stats)
├── Center: FilePreviewWidget (gui/preview_widget.py)
│     • File title, classification & review status badges, score signal summary
│     • Classification actions: Important (1), Unimportant (2), Unverified (3)
│     • Implicit sequential navigation: ◀ Prev, Mark Viewed & Next ▶
│     • Stacked inline viewer + Open in App / Quick Look / Show in Finder
└── Right: QTabWidget
      ├── Tab 1 (default): Proposed Structure (gui/destination_panel.py)
      │     • Output Folder picker + virtual New Folder (folder-plus), Rename Folder, Move To, Undo
      │     • Editable tree (`ProposedTreeWidget`) with drag-and-drop for files and folders
      │     • Starts with original project hierarchy; classified files map to Important/Unimportant/Unverified unless overridden
      │     • Preview Plan (dry run) & Apply Organization (non-destructive copy on confirmation)
      └── Tab 2: Disk Map (gui/treemap_widget.py)
            • Project & Archive squarified treemaps linked to Explorer & Center Preview
```

### 2. Core Behavioral Flow (`v0.3.0` / `v0.3.1`)

1. **Storage Browsing & Project Discovery (`discovery.py`, `catalog.py`)**
   - `list_mounted_volumes()` enumerates local and external mounted disks with capacity/free space.
   - `discover_projects()` scores candidate roots via manifests (`package.json`, `pyproject.toml`, `*.csproj`, `*.sln`, `*.prproj`, etc.), source ratios, `.git`, config files, docs, and depth; `ProjectDiscoveryDialog` displays the nested hierarchy for automatic or manual root selection, and `Catalog.import_directory()` indexes/scores chosen roots without requiring `archives.toml`.
   - `discover_archive()` and `FilePreviewWidget.show_standalone_file()` support browsing individual files or archives directly.
2. **Implicit Deterministic Sequential Review (`catalog.py`, `db.py`)**
   - Selecting a project generates an ascending sorted list (`get_project_files_sorted`, ordered by lowercase `rel_path`, `id`), resumes from `review_sessions` at the first unviewed file, and previews it automatically.
   - Manually clicking a file in the Explorer tree or `Disk Map` loads its preview and metadata **without** marking it `viewed`.
   - Classifying a file (`Important`, `Unimportant`, `Unverified`) or clicking **Mark Viewed & Next** persists `classification`, `classified_by_user = 1`, `review_status = 'viewed'`, and `last_updated`, refreshes the Explorer (even under active classification filters) and Proposed Structure panels immediately, and advances automatically to the next unviewed file.
   - `Database._migrate()` cleanly adds `classification`, `classified_by_user`, `review_status`, `proposed_rel_path`, `dest_overridden`, `last_updated`, `destination_root`, indexes, and `proposed_folders` / `review_sessions` when opening pre-migration `.db` files.
3. **Editable Virtual Proposed Structure & Safe Organization (`reorganization.py`, `gui/destination_panel.py`)**
   - **Initial State:** On scan, `classified_by_user = 0` and `dest_overridden = 0`, so the Proposed Structure preserves the original detected directory hierarchy rather than forcing files into classification folders immediately.
   - **Classification Mapping & Manual Overrides:** Explicitly classifying a file maps it to `Important/<name>`, `Unimportant/<name>`, or `Unverified/<name>` via `effective_proposed_path()`. Manual edits in the right panel (creating virtual nested folders in `proposed_folders`, renaming folders, dragging/moving files or directories) set `dest_overridden = 1` without altering `classification`, and are reversible via multi-step **Undo** snapshots. Reclassifying a manually overridden file prompts the user rather than silently overwriting the custom destination.
   - **Preview & Confirmed Apply:** `generate_plan()` builds a complete `ReorganizationPlan` showing original -> proposed destination paths, created folders, renamed/moved folders, filename conflicts, and unresolved `unverified` counts. Nothing is created or copied on disk until the user confirms **Apply Organization**, which runs `apply_plan(plan, confirm=True)` using `shutil.copy2` and skips existing destination files or unresolved conflicts.


