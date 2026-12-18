# catlog

Finds the important projects and their final output files inside huge, messy archives.
It reads **metadata only** (names, sizes, dates), scores every project with a transparent rule book,
and lets you confirm the results in batches. Nothing is moved, changed or deleted.

## Install and try (macOS or Linux)

Needs Python 3.11 or newer. On a Mac, `python3 --version` shows 3.9 by default, so first run `brew install python@3.12`
and use `python3.12` below.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[gui,dev]"        # core needs nothing; [gui] adds PySide6; [dev] adds pytest
pytest                             # 133 tests, ~2.5 seconds

catlog demo ~/catlog-demo          # makes two small fake archives + config
catlog --db ~/catlog-demo/demo.db --config ~/catlog-demo/archives.toml scan
catlog --db ~/catlog-demo/demo.db --config ~/catlog-demo/archives.toml score
catlog --db ~/catlog-demo/demo.db --config ~/catlog-demo/archives.toml enrich
catlog --db ~/catlog-demo/demo.db --config ~/catlog-demo/archives.toml gui
```

## Use on your real archives

1. `cp config/archives.example.toml ~/.catlog/archives.toml` and edit the paths.
2. `catlog probe /path/to/archive` prints folders and "project-like" folders per depth and suggests `project_depth`.
   Archives with different layouts get their own `[[archive]]` block (or one block per sub-tree).
3. `catlog scan` then `catlog score` then `catlog enrich` then `catlog gui`.
4. Review in batches. Whatever you do not check stays **unverified** and is counted per archive.

Other commands: `discover`, `import`, `batch`, `progress`, `review-next`, `review-classify`, `review-viewed`, `review-progress`, `verify ID`, `reject ID`, `describe ID` (AI, see below).

## The flow and where it lives

| Stage | What happens | File |
|---|---|---|
| 1 Scan | Walk each project folder, store metadata (no contents, no hashes) | `scanner.py` |
| 2 Rules | Produce claims: keywords, format class, resource or junk folder, bucket | `rules.py`, `default_rules.toml` |
| 3 Score | Pure math over six signals, unknown signals dropped, confidence from coverage | `scoring.py`, `scorer.py` |
| 4 Fill gaps | Hash only files whose size collides; inspect content & preview metadata on demand; optional AI | `enrich.py`, `preview.py`, `ai.py` |
| 5 Rank | Highest score first, unscored last; keep-newest-copy rule | `ranking.py` |
| 6 Review | Explorer tree + metadata inspector, center live preview/classification with implicit auto-advance, destination organization & treemaps | `review.py`, `reorganization.py`, `gui/` |
| 7 Status | unverified / verified / rejected, audit trail, progress per archive | `review.py` |
| 8 Learn | Signals that agree with your decisions gain weight | `learning.py` |
| 9 Catalog | One record per project in a fixed structure (SQLite) | `schema.sql`, `catalog.py` |

## Score math

`score = round(100 * sum(w_i * v_i) / W_answered)` over the signals that could be answered.
`coverage = W_answered / W_enabled`. Confidence: coverage 0.8 or more is high, 0.5 or more is medium, below is low
(one step lower when a signal used weak evidence, for example copied file dates).

File signals: keywords, format, completeness, uniqueness, recency, size (weights in `default_rules.toml`, 0 = off).
A file's score is multiplied by its bucket factor (outputs 1.0, docs 0.8, resources 0.5, ignored 0.0).
Project score: best output file 0.6, number of outputs 0.2, completeness 0.2 (and `ai_importance`, off by default).
Project confidence is the lower of the project coverage band and the best file's confidence.

Confidence says how much evidence there is, not whether the project matters. The review order therefore also
puts scores close to a band edge (50 or 75) first.

See [docs/FLOW.md](docs/FLOW.md) for the detailed architecture and flow history across `v0.1.0`, `v0.2.0`, and the `v0.3.0` Explorer workspace.

## Folder structure

```
config/                  archives.example.toml, rules_example.toml (per-archive override)
src/catlog/
  schema.sql             database schema (portable SQL)
  default_rules.toml     the rule book: formats, keywords, weights, thresholds
  models.py config.py db.py
  scanner.py discovery.py rules.py scoring.py scorer.py enrich.py preview.py handlers.py ranking.py review.py reorganization.py learning.py ai.py
  catalog.py             facade used by CLI and GUI
  layout.py              squarified treemap layout (no Qt)
  gui/                   Storage browser, Explorer/Metadata panel, Center previewer, Destination organizer, Treemaps
  cli.py demo.py
tests/                   133 tests across core, discovery, handlers, classification, reorganization, preview, and GUI
```

## Database (SQLite, one file)

`archives` (root, project_depth) -> `projects` (path, size, score, coverage, confidence, status, description)
-> `files` (path, size, mtime, format class, bucket_auto, bucket_user, hash, score, classification, classified_by_user, review_status, proposed_rel_path, dest_overridden, last_updated) ; `reviews` (audit),
`proposed_folders`, `review_sessions`, `signal_stats` (learning), `meta`. Full definitions with comments are in `schema.sql`.

## AI (optional)

Only a folder listing (and the first 500 characters of a README) is sent.
`CATLOG_AI=ollama` uses a local model (default `gemma3:4b`, override with `CATLOG_OLLAMA_MODEL`).
`CATLOG_AI=anthropic` uses `ANTHROPIC_API_KEY` (model via `CATLOG_ANTHROPIC_MODEL`).
Then `catlog describe ID` or the "Describe with AI" button. To let it influence the score, set
`weights.project.ai_importance` above 0.

## Migrating or changing parts

- The core is standard library only. The database is plain SQLite, so any other tool can read it.
- The GUI only talks to `Catalog`. A React or web front end can use the same class behind a small HTTP API.
- The scanner is the only heavy I/O. If it becomes too slow, rewrite it in Rust or Go and write the same
  `projects` and `files` rows; nothing else changes.
- Rules and weights live in TOML. Change them per archive without touching code.

## Tested and not tested

Tested (macOS arm64, Python 3.11.15 `cicat` conda env, PySide6 6.12.1, Qt offscreen): all 133 tests (`pytest -v`, 2.54s), live GUI launch against `~/catlog-demo`, CLI pipeline (`demo`/`scan`/`score`/`enrich`/`discover`/`import`/`review-*`), and legacy SQLite DB auto-migration. Earlier Linux x86_64 validation covered a 60,000-file run (scan 1.3 s, score 1.5 s, database 12 MB). Not tested: a real 500 GB archive, live Ollama or Anthropic calls (request and reply handling are tested with fakes).

## Known limits

- Project folders are found by fixed depth per archive, not guessed.
- Quick hash reads the first and last MiB of big files. Use `enrich --full` for exact matching.
- Symlinks are skipped. File names that are not valid UTF-8 are stored with replacement characters.
- A rescan keeps review status but does not remove projects that disappeared from disk.
