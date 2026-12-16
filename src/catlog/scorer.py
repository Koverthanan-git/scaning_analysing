"""Stage 3 glue: gathers the evidence for each signal from the database and calls the pure math.

File level:    keywords, format, completeness, uniqueness, recency, size
Project level: best_file, output_count, completeness, ai_importance
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from typing import Any, Mapping

from .db import Database
from .ranking import Copy, pick_keeper
from .rules import Rules
from .scoring import Signal, compute_score, min_band

KEEP_BREAKDOWN = 10   # files per project that keep their score explanation


def effective_bucket(row: Mapping[str, Any]) -> str:
    return row["bucket_user"] or row["bucket_auto"]


def _chunks(items: list, n: int = 500):
    for i in range(0, len(items), n):
        yield items[i : i + n]


def size_counts(db: Database, sizes: list[int]) -> dict[int, int]:
    out: dict[int, int] = {}
    for chunk in _chunks(sorted(set(sizes))):
        q = ",".join("?" * len(chunk))
        for r in db.query(f"SELECT size, COUNT(*) AS c FROM files WHERE size IN ({q}) GROUP BY size", chunk):
            out[r["size"]] = r["c"]
    return out


def hash_copies(db: Database, hashes: list[str]) -> dict[str, list[Copy]]:
    out: dict[str, list[Copy]] = {}
    for chunk in _chunks(sorted(set(hashes))):
        q = ",".join("?" * len(chunk))
        for r in db.query(f"SELECT id, mtime, size, hash FROM files WHERE hash IN ({q})", chunk):
            out.setdefault(r["hash"], []).append(Copy(r["id"], r["mtime"], r["size"]))
    return out


@dataclass
class _Ctx:
    completeness: float
    lo: int | None
    hi: int | None
    weak_dates: bool
    max_size: dict[str, int]
    count: dict[str, int]
    size_counts: dict[int, int]
    copies: dict[str, list[Copy]]


def _context(db: Database, proj: Mapping[str, Any], files: list[Mapping[str, Any]], rules: Rules) -> _Ctx:
    markers = json.loads(proj["markers"] or "[]")
    has_output = any(effective_bucket(f) == "outputs" for f in files)
    has_source = bool(markers) or any(f["klass"] == "E" for f in files)
    has_docs = any(effective_bucket(f) == "docs" for f in files)
    completeness = 0.4 * has_output + 0.4 * has_source + 0.2 * has_docs
    mtimes = [f["mtime"] for f in files if f["mtime"] is not None]
    weak = False
    if mtimes:
        days = Counter(m // 86400 for m in mtimes)
        weak = max(days.values()) / len(mtimes) >= rules.weak_dates_share
    max_size: dict[str, int] = {}
    count: Counter = Counter()
    for f in files:
        if effective_bucket(f) == "ignored":
            continue
        count[f["klass"]] += 1
        max_size[f["klass"]] = max(max_size.get(f["klass"], 0), f["size"])
    return _Ctx(
        completeness=completeness,
        lo=min(mtimes) if mtimes else None,
        hi=max(mtimes) if mtimes else None,
        weak_dates=weak,
        max_size=max_size,
        count=dict(count),
        size_counts=size_counts(db, [f["size"] for f in files if f["size"] >= rules.min_hash_size]),
        copies=hash_copies(db, [f["hash"] for f in files if f["hash"]]),
    )


def file_signals(f: Mapping[str, Any], ctx: _Ctx, rules: Rules) -> dict[str, Signal]:
    sig: dict[str, Signal] = {}
    value, why = rules.keyword_value(rules.claims(f["rel_path"]))
    sig["keywords"] = Signal(value, why)

    fv = rules.format_value(f["klass"])
    sig["format"] = Signal(fv, f"format class {f['klass']}") if fv is not None else Signal(None, "unknown extension")

    sig["completeness"] = Signal(ctx.completeness, "output / source / docs present in project")

    # uniqueness: cheap check first (size), expensive check (hash) only when sizes collide
    if f["size"] < rules.min_hash_size:
        sig["uniqueness"] = Signal(None, "too small to judge duplicates")
    elif ctx.size_counts.get(f["size"], 1) <= 1:
        sig["uniqueness"] = Signal(1.0, "no other file has this size")
    elif not f["hash"]:
        sig["uniqueness"] = Signal(None, "same size exists elsewhere; not hashed yet")
    else:
        group = ctx.copies.get(f["hash"], [])
        if len(group) <= 1:
            sig["uniqueness"] = Signal(1.0, "unique content")
        else:
            keeper = pick_keeper(group)
            is_keeper = keeper.id == f["id"]
            sig["uniqueness"] = Signal(1.0 if is_keeper else 0.0, "newest copy" if is_keeper else "older duplicate copy")

    if f["mtime"] is None or ctx.lo is None or ctx.hi == ctx.lo:
        sig["recency"] = Signal(None, "no date spread in this project")
    else:
        sig["recency"] = Signal((f["mtime"] - ctx.lo) / (ctx.hi - ctx.lo), "newer than others in project", ctx.weak_dates)

    peers = ctx.count.get(f["klass"], 0)
    biggest = ctx.max_size.get(f["klass"], 0)
    if effective_bucket(f) == "ignored" or peers < 2 or biggest <= 0:
        sig["size"] = Signal(None, "no same-type files to compare with")
    else:
        sig["size"] = Signal(f["size"] / biggest, "size versus largest file of same type")
    return sig


def score_project(
    db: Database,
    project_id: int,
    rules: Rules,
    file_weights: Mapping[str, float] | None = None,
    project_weights: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    fw = dict(file_weights or rules.file_weights)
    pw = dict(project_weights or rules.project_weights)
    proj = db.one("SELECT * FROM projects WHERE id = ?", (project_id,))
    if proj is None:
        raise KeyError(f"unknown project id {project_id}")
    files = [dict(r) for r in db.query("SELECT * FROM files WHERE project_id = ?", (project_id,))]
    ctx = _context(db, proj, files, rules)

    for f in files:
        res = compute_score(file_signals(f, ctx, rules), fw, rules.coverage_high, rules.coverage_medium)
        f["_res"] = res
        if res is not None:
            factor = rules.bucket_factor.get(effective_bucket(f), 1.0)
            raw = res.score
            res.score = round(raw * factor, 1)      # outside Outputs a file is worth less as an output
            f["_json"] = dict(res.to_dict(), raw_score=raw, bucket_factor=factor)
            f["score"], f["confidence"] = res.score, res.confidence

    scored_outputs = [f for f in files if effective_bucket(f) == "outputs" and f["_res"] is not None]
    best = max(scored_outputs, key=lambda f: (f["_res"].score, f["size"]), default=None)
    n_outputs = sum(1 for f in scored_outputs if f["_res"].score >= rules.output_score_min)

    # keep the explanation (breakdown) only for the top files: it is the bulk of the database size
    ranked = sorted((f for f in files if f["_res"] is not None), key=lambda f: -f["_res"].score)
    keep = {f["id"] for f in ranked[:KEEP_BREAKDOWN]} | ({best["id"]} if best else set())
    updates = []
    for f in files:
        res = f["_res"]
        if res is None:
            updates.append((None, None, None, None, f["id"]))
        else:
            updates.append((res.score, res.coverage, res.confidence, json.dumps(f["_json"]) if f["id"] in keep else None, f["id"]))
    db.executemany("UPDATE files SET score=?, coverage=?, confidence=?, breakdown=? WHERE id=?", updates)

    ai = json.loads(proj["ai_json"]) if proj["ai_json"] else None
    psig = {
        "best_file": Signal(best["_res"].score / 100, f"best output: {best['name']}") if best else Signal(None, "no scored output file"),
        "output_count": Signal(min(n_outputs / 3, 1.0), f"{n_outputs} output file(s) at or above {rules.output_score_min:g}"),
        "completeness": Signal(ctx.completeness, "output / source / docs present"),
        "ai_importance": Signal(ai["importance"], "AI description") if ai and "importance" in ai else Signal(None, "no AI description"),
    }
    res = compute_score(psig, pw, rules.coverage_high, rules.coverage_medium)
    if res is None:
        db.execute(
            "UPDATE projects SET score=NULL, coverage=NULL, confidence=NULL, breakdown=NULL WHERE id=?", (project_id,)
        )
        db.commit()
        return {"score": None}
    confidence = min_band(res.confidence, best["_res"].confidence) if best else "low"
    breakdown = res.to_dict()
    breakdown.update(
        confidence=confidence,
        best_file_id=best["id"] if best else None,
        best_file_name=best["name"] if best else None,
        output_files=n_outputs,
    )
    db.execute(
        "UPDATE projects SET score=?, coverage=?, confidence=?, breakdown=? WHERE id=?",
        (res.score, res.coverage, confidence, json.dumps(breakdown), project_id),
    )
    db.commit()
    return {"score": res.score, "confidence": confidence, "coverage": res.coverage}
