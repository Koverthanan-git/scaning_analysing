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
    return Catalog(args.db, load_archives(args.config))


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
    sub.add_parser("progress")
    for name in ("verify", "reject"):
        sub.add_parser(name).add_argument("project_id", type=int)
    p = sub.add_parser("describe", help="AI description (set CATLOG_AI=ollama|anthropic)")
    p.add_argument("project_id", type=int)
    sub.add_parser("demo", help="create a demo archive and config").add_argument("folder")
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
        elif args.cmd == "gui":
            from .gui.main_window import run

            return run(cat)
    finally:
        cat.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
