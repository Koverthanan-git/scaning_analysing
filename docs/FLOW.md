# catlog Architecture & Flow History

This document tracks the **Old (Baseline) Flow** before the 3-pane preview & native-app launcher redesign, and will be updated with the **New Flow** once the redesign is complete.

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

