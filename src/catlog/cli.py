"""Command line: catlog probe | scan | score | enrich | batch | progress | verify | reject | describe | demo | gui"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .ai import provider_from_env
from .catalog import Catalog
from .config import load_archives
from .scanner import probe

DEFAULT_DB = "~/.catlog/catalog.db"
DEFAULT_CFG = "~/.catlog/archives.toml"


def _fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def _open(args) -> Catalog:
    cfg_path = Path(args.config).expanduser()
    if args.cmd in ("gui", "import") and not cfg_path.exists():
        return Catalog(args.db, [])
    return Catalog(args.db, load_archives(cfg_path))


def _print_batch(rows) -> None:
    print(f"{'id':>5}  {'score':>5}  {'conf':<6}  {'status':<10}  {'size':>9}  archive / project")
    for r in rows:
        score = "-" if r["score"] is None else f"{r['score']:.1f}"
        print(f"{r['id']:>5}  {score:>5}  {(r['confidence'] or '-'):<6}  {r['status']:<10}  {_fmt_size(r['total_size']):>9}  {r['archive']} / {r['rel_path']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="catlog")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--config", default=DEFAULT_CFG)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe", help="find the right project_depth for an archive")
    p.add_argument("root")
    p.add_argument("--max-depth", type=int, default=8)
    sub.add_parser("scan").add_argument("--archive")
    sub.add_parser("score").add_argument("--archive")
    p = sub.add_parser("enrich", help="hash duplicate candidates where confidence is not high")
    p.add_argument("--all", action="store_true")
    p.add_argument("--full", action="store_true")
    p = sub.add_parser("batch", help="list the next review batch")
    p.add_argument("--archive")
    p.add_argument("--size", type=int, default=20)
    p.add_argument("--band", choices=["high", "medium", "low", "unscored"])
    p.add_argument("--status", default="unverified")
    p.add_argument("--order", choices=["uncertain", "score"], default="uncertain")
    p = sub.add_parser("review-next", help="get the next unviewed file for sequential review")
    p.add_argument("project_id", type=int)
    p.add_argument("--position", type=int, default=0, help="position to start searching from")
    p = sub.add_parser("review-classify", help="classify a file as important/unimportant/unverified")
    p.add_argument("file_id", type=int)
    p.add_argument("classification", choices=["important", "unimportant", "unverified"])
    p.add_argument("--viewed", action="store_true", help="also mark the file as viewed after classifying")
    p = sub.add_parser("review-viewed", help="mark a file as viewed")
    p.add_argument("file_id", type=int)
    p = sub.add_parser("review-progress", help="show review progress for a project")
    p.add_argument("project_id", type=int)
    sub.add_parser("progress")
    for name in ("verify", "reject"):
        sub.add_parser(name).add_argument("project_id", type=int)
    p = sub.add_parser("describe", help="AI description (set CATLOG_AI=ollama|anthropic)")
    p.add_argument("project_id", type=int)
    sub.add_parser("demo", help="create a demo archive and config").add_argument("folder")
    p = sub.add_parser("discover", help="scan a folder/archive and detect potential project roots")
    p.add_argument("path")
    p.add_argument("--max-depth", type=int, default=10)
    p.add_argument("--threshold", type=float, default=0.45, help="confidence threshold for project detection")
    p = sub.add_parser("import", help="import a folder/archive as a catalog archive")
    p.add_argument("path")
    p.add_argument("--name", help="archive name (defaults to folder name)")
    p.add_argument("--project-depth", type=int, default=1, help="depth at which project folders sit")
    sub.add_parser("gui")
    args = ap.parse_args(argv)

    if args.cmd == "probe":
        res = probe(args.root, args.max_depth)
        print("depth  folders  project-like")
        for lv in res["levels"]:
            print(f"{lv['depth']:>5}  {lv['dirs']:>7}  {lv['marker_dirs']:>12}")
        print(f"suggested project_depth: {res['suggested_depth']}")
        return 0
    if args.cmd == "demo":
        from .demo import make_demo

        folder = Path(args.folder).expanduser().resolve()
        cfg = make_demo(folder)
        print(f"demo created. Try:\n  catlog --db {folder}/demo.db --config {cfg} scan\n  catlog --db {folder}/demo.db --config {cfg} score")
        return 0
    if args.cmd == "discover":
        from .discovery import discover_projects, discover_archive

        p = Path(args.path).expanduser().resolve()
        if p.is_file() and p.suffix.lower().lstrip(".") in ("zip", "jar", "apk", "ipa", "tar", "gz", "tgz", "tbz2", "txz"):
            res = discover_archive(p)
            print(f"Archive: {res['path']}  format: {res['format']}  entries: {res.get('total_entries', '?')}")
            if "error" in res:
                print(f"  Error: {res['error']}")
            else:
                dirs = [e for e in res["entries"] if e["is_dir"]]
                files = [e for e in res["entries"] if not e["is_dir"]]
                print(f"  Top-level: {len(dirs)} directories, {len(files)} files")
                for e in res["entries"][:20]:
                    mark = "/" if e["is_dir"] else ""
                    print(f"    {e['name']}{mark}  ({_fmt_size(e.get('size', 0))})")
            return 0
        cands = discover_projects(p, max_depth=args.max_depth, threshold=args.threshold)
        print(f"Scanning: {p}")
        print(f"Threshold: {args.threshold}  Candidates: {len(cands)}")
        for c in cands:
            print(f"  [{c.confidence:.2f}] {c.rel_path or '.'}  "
                  f"files={c.file_count} dirs={c.dir_count} size={_fmt_size(c.total_size)}")
            for ind in c.indicators:
                print(f"        - {ind}")
        return 0

    cat = _open(args)
    try:
        if args.cmd == "scan":
            for name, res in cat.scan(args.archive).items():
                print(f"{name}: {res['projects']} projects, {res['files']} files, {res['loose_files']} loose files above project depth")
        elif args.cmd == "score":
            print(f"scored {cat.score(args.archive)} projects")
        elif args.cmd == "enrich":
            print(cat.enrich(all_projects=args.all, full=args.full))
        elif args.cmd == "batch":
            _print_batch(cat.batch(archive=args.archive, size=args.size, band=args.band, status=args.status or None, order=args.order))
        elif args.cmd == "review-next":
            nf = cat.get_next_unviewed_file(args.project_id, args.position)
            if nf is None:
                print("No more unviewed files.")
            else:
                cat.set_file_review_status(nf["id"], "currently_viewing")
                cat.update_review_session(args.project_id, nf["position"])
                cls = cat.get_file_classification(nf["id"])
                print(f"position {nf['position']}  id {nf['id']}  {nf['name']}")
                print(f"  rel_path: {nf['rel_path']}")
                print(f"  size: {_fmt_size(nf['size'])}  klass: {nf['klass']}  bucket: {nf['bucket']}")
                print(f"  classification: {cls['classification']}  review_status: {cls['review_status']}")
                print(f"  abs_path: {nf['abs_path']}")
        elif args.cmd == "review-classify":
            cat.set_file_classification(args.file_id, args.classification, review_status="viewed" if args.viewed else None)
            cls = cat.get_file_classification(args.file_id)
            print(f"file {args.file_id}: classification={cls['classification']} review_status={cls['review_status']} updated={cls['last_updated']}")
        elif args.cmd == "review-viewed":
            cat.set_file_review_status(args.file_id, "viewed")
            cls = cat.get_file_classification(args.file_id)
            print(f"file {args.file_id}: review_status={cls['review_status']} updated={cls['last_updated']}")
        elif args.cmd == "review-progress":
            p = cat.get_review_progress(args.project_id)
            print(f"project {args.project_id}:")
            print(f"  total: {p['total']}  viewed: {p['viewed']}  remaining: {p['remaining']}")
            print(f"  important: {p['important']}  unimportant: {p['unimportant']}  unverified: {p['unverified']}")
            print(f"  not_viewed: {p['not_viewed']}  currently_viewing: {p['currently_viewing']}")
        elif args.cmd == "progress":
            for r in cat.progress():
                pct = 100 * (r["verified"] + r["rejected"]) / r["total"] if r["total"] else 0
                print(f"{r['archive']}: {r['verified']} verified, {r['rejected']} rejected, {r['unverified']} unverified of {r['total']} ({pct:.0f}% checked)")
        elif args.cmd in ("verify", "reject"):
            status = "verified" if args.cmd == "verify" else "rejected"
            print("updated" if cat.set_status(args.project_id, status) else "no change")
        elif args.cmd == "describe":
            provider = provider_from_env()
            if provider is None:
                print("set CATLOG_AI=ollama or CATLOG_AI=anthropic first", file=sys.stderr)
                return 2
            print(cat.describe(args.project_id, provider))
        elif args.cmd == "import":
            from .config import ArchiveConfig, load_rules_dict
            from .rules import Rules

            p = Path(args.path).expanduser().resolve()
            if not p.is_dir():
                print(f"not a directory: {p}", file=sys.stderr)
                return 1
            name = args.name or p.name
            rules_dict = load_rules_dict()
            cat.db.upsert_archive(name, str(p), args.project_depth)
            cat.archives[name] = ArchiveConfig(name=name, root=p, project_depth=args.project_depth, rules=rules_dict)
            cat._rules[name] = Rules.from_dict(rules_dict)
            res = cat.scan(name)
            print(f"imported '{name}': {res[name]['projects']} projects, {res[name]['files']} files")
            print(f"Use: catlog --db {args.db} --config {args.config} score --archive {name}")
        elif args.cmd == "gui":
            from .gui.main_window import run

            return run(cat)
    finally:
        cat.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
