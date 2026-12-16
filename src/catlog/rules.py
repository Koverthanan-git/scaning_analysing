"""Stage 2: rules. They only produce *claims* about a file; they never score.

The math lives in scoring.py. Keeping them apart (as TreeMap does) means weights can be
tuned without touching rule logic, and rules can be tested without any arithmetic.
"""
from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass
from typing import Any

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SPLIT = re.compile(r"[^a-z0-9]+")
_VERSION = re.compile(r"^(v|ver|rev|r)\d+$")
_JUNK_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}


def tokens(text: str) -> list[str]:
    """'WeddingEdit_v3' -> ['wedding', 'edit', 'v3']"""
    text = _CAMEL.sub(" ", text).lower()
    return [t for t in _SPLIT.split(text) if t]


@dataclass(frozen=True)
class Claims:
    positive: tuple[str, ...] = ()
    version: tuple[str, ...] = ()
    negative: tuple[str, ...] = ()
    resource_dir: str | None = None
    junk_dir: str | None = None


class Rules:
    def __init__(self, d: dict[str, Any]):
        self.raw = d
        self.ext_to_class: dict[str, str] = {}
        for klass, exts in d["classes"].items():
            for ext in exts:
                self.ext_to_class[ext.lower()] = klass
        self.class_values: dict[str, float] = {k: float(v) for k, v in d["class_values"].items()}
        kw = d["keywords"]
        self.positive = set(kw["positive"])
        self.version_words = set(kw["version"])
        self.negative = set(kw["negative"])
        self.resource_dirs = set(kw["resource_dirs"])
        self.junk_dirs = set(kw["junk_dirs"])
        self.junk_dir_contains = [s.lower() for s in kw["junk_dir_contains"]]
        self.doc_exts = set(kw["doc_exts"])
        self.doc_names = tuple(kw["doc_names"])
        self.skip_dirs = set(d["skip_dirs"]["names"])
        self.marker_files = [p.lower() for p in d["markers"]["files"]]
        self.marker_dirs = set(d["markers"]["dirs"])
        self.file_weights: dict[str, float] = {k: float(v) for k, v in d["weights"]["file"].items()}
        self.project_weights: dict[str, float] = {k: float(v) for k, v in d["weights"]["project"].items()}
        self.bucket_factor: dict[str, float] = {k: float(v) for k, v in d["bucket_factor"].items()}
        th = d["thresholds"]
        self.high = float(th["high"])
        self.medium = float(th["medium"])
        self.coverage_high = float(th["coverage_high"])
        self.coverage_medium = float(th["coverage_medium"])
        self.min_hash_size = int(th["min_hash_size"])
        self.output_score_min = float(th["output_score_min"])
        self.weak_dates_share = float(th["weak_dates_share"])

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Rules":
        return cls(d)

    # -- classification ------------------------------------------------
    def classify(self, name: str) -> tuple[str, str]:
        """Return (format class, extension). Class U means unknown extension."""
        lower = name.lower()
        _, ext = os.path.splitext(lower)
        ext = ext.lstrip(".")
        if (
            lower in _JUNK_NAMES
            or lower.startswith("~")
            or lower.endswith("~")
            or lower.startswith(".#")
            or (lower.startswith(".") and not ext)
        ):
            return "F", ext
        return self.ext_to_class.get(ext, "U"), ext

    def claims(self, rel_path: str) -> Claims:
        parts = rel_path.split("/")
        dirs, name = parts[:-1], parts[-1]
        junk = resource = None
        toks: list[str] = []
        for d in dirs:
            low = d.lower()
            if junk is None and (
                low.startswith(".") or low in self.junk_dirs or any(s in low for s in self.junk_dir_contains)
            ):
                junk = d
            dtoks = tokens(d)
            if resource is None and any(t in self.resource_dirs for t in dtoks):
                resource = d
            elif not any(t in self.resource_dirs for t in dtoks):
                toks += dtoks
        toks += tokens(os.path.splitext(name)[0])
        pos, ver, neg = [], [], []
        for t in toks:
            base = t.rstrip("0123456789")
            if t in self.positive or base in self.positive:
                pos.append(t)
            if _VERSION.match(t) or t in self.version_words:
                ver.append(t)
            if t in self.negative or base in self.negative:
                neg.append(t)
        return Claims(tuple(pos), tuple(ver), tuple(neg), resource, junk)

    def bucket(self, claims: Claims, klass: str, ext: str, name: str) -> str:
        if klass == "F" or claims.junk_dir:
            return "ignored"
        if claims.resource_dir or klass in ("E", "U"):
            return "resources"
        stem = os.path.splitext(name.lower())[0]
        if ext in self.doc_exts or stem.startswith(self.doc_names):
            return "docs"
        return "outputs"

    # -- signal helpers (value in 0..1) -------------------------------
    def keyword_value(self, c: Claims) -> tuple[float, str]:
        if c.resource_dir:
            return 0.0, f"inside resource folder '{c.resource_dir}'"
        v = 0.2
        why = ["no output keywords"]
        if c.positive:
            v += 0.6
            why = [f"output keyword: {', '.join(sorted(set(c.positive)))}"]
        if c.version:
            v += 0.15
            why.append(f"version word: {', '.join(sorted(set(c.version)))}")
        if c.negative:
            v -= 0.3
            why.append(f"weak keyword: {', '.join(sorted(set(c.negative)))}")
        return round(max(0.0, min(1.0, v)), 2), "; ".join(why)

    def format_value(self, klass: str) -> float | None:
        return self.class_values.get(klass)

    def is_marker_file(self, name: str) -> bool:
        low = name.lower()
        return any(fnmatch.fnmatch(low, pat) for pat in self.marker_files)

    def is_marker_dir(self, name: str) -> bool:
        return name in self.marker_dirs
