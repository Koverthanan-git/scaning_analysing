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

## New Flow (Redesigned Workspace)

_Pending implementation — will be documented here upon completion of the 3-pane preview & native-app launcher update._
