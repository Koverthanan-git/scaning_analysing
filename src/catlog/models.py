"""Shared constants. One place to change vocabulary."""
from __future__ import annotations

BUCKETS = ("outputs", "resources", "docs", "ignored")
BUCKET_TITLES = {"outputs": "Outputs", "resources": "Resources", "docs": "Docs", "ignored": "Ignored"}
STATUSES = ("unverified", "verified", "rejected")
BANDS = ("low", "medium", "high")          # confidence bands, ordered weakest to strongest
FILE_SIGNALS = ("keywords", "format", "completeness", "uniqueness", "recency", "size")
PROJECT_SIGNALS = ("best_file", "output_count", "completeness", "ai_importance")


def score_band(score: float | None, high: float = 75.0, medium: float = 50.0) -> str:
    """Priority band of a score: high / medium / low / unscored."""
    if score is None:
        return "unscored"
    if score >= high:
        return "high"
    if score >= medium:
        return "medium"
    return "low"
