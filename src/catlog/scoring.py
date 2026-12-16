"""Stage 3: the score. Pure arithmetic, no I/O, no rules.

Same idea as TreeMap's reclaim score:
  * every signal is a value in [0, 1] or unknown;
  * unknown signals are dropped (never counted as zero);
  * the score is renormalised over the weights that were answered;
  * coverage (answered weight / enabled weight) drives the confidence band.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .models import BANDS


@dataclass(frozen=True)
class Signal:
    value: float | None          # None = unknown
    why: str = ""
    substituted: bool = False    # True when the value came from weaker evidence (steps confidence down)


@dataclass
class ScoreResult:
    score: float
    coverage: float
    confidence: str
    components: list[dict[str, Any]] = field(default_factory=list)
    missing: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "coverage": self.coverage,
            "confidence": self.confidence,
            "components": self.components,
            "missing": self.missing,
        }


def clamp01(x: float) -> float:
    if x != x:  # NaN
        return 0.0
    return 0.0 if x < 0 else 1.0 if x > 1 else float(x)


def round1(x: float) -> float:
    return round(x, 1)


def confidence_for(coverage: float, substituted: bool = False, high: float = 0.8, medium: float = 0.5) -> str:
    band = "high" if coverage >= high else "medium" if coverage >= medium else "low"
    if substituted:
        band = BANDS[max(0, BANDS.index(band) - 1)]
    return band


def min_band(*bands: str) -> str:
    return BANDS[min(BANDS.index(b) for b in bands)]


def compute_score(
    signals: Mapping[str, Signal | None],
    weights: Mapping[str, float],
    coverage_high: float = 0.8,
    coverage_medium: float = 0.5,
) -> ScoreResult | None:
    """score = round1(100 * sum(w*v) / answered_weight); None if nothing could be answered."""
    answered: list[tuple[str, float, float, str]] = []
    missing: list[dict[str, str]] = []
    enabled = 0.0
    answered_weight = 0.0
    substituted = False
    for sid, raw_w in weights.items():
        w = max(0.0, float(raw_w)) if raw_w == raw_w else 0.0
        if w == 0.0:
            continue                      # switched off: not part of this score at all
        enabled += w
        sig = signals.get(sid)
        if sig is None:
            missing.append({"id": sid, "reason": "not computed"})
            continue
        if sig.value is None:
            missing.append({"id": sid, "reason": sig.why or "unknown"})
            continue
        answered_weight += w
        substituted = substituted or sig.substituted
        answered.append((sid, w, clamp01(sig.value), sig.why))
    if answered_weight == 0.0:
        return None
    total = 0.0
    components = []
    for sid, w, v, why in answered:
        total += w * v
        components.append(
            {"id": sid, "weight": w, "value": round(v, 3), "contribution": round1(100 * w * v / answered_weight), "why": why}
        )
    coverage = answered_weight / enabled
    return ScoreResult(
        score=round1(100 * total / answered_weight),
        coverage=round(coverage, 2),
        confidence=confidence_for(coverage, substituted, coverage_high, coverage_medium),
        components=components,
        missing=missing,
    )
