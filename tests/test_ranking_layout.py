import math

from catlog.layout import squarify
from catlog.ranking import Copy, pick_keeper, rank_key, rank_projects


def test_keeper_is_newest():
    assert pick_keeper([Copy(1, 100, 1000), Copy(2, 200, 1000)]).id == 2


def test_older_copy_kept_only_if_more_than_10_percent_larger():
    assert pick_keeper([Copy(1, 100, 1101), Copy(2, 200, 1000)]).id == 1
    assert pick_keeper([Copy(1, 100, 1100), Copy(2, 200, 1000)]).id == 2   # exactly 10% is not enough


def test_keeper_tie_is_deterministic():
    assert pick_keeper([Copy(5, 100, 10), Copy(3, 100, 10)]).id == 3


def test_rank_order_unscored_last_then_size_then_path():
    rows = [
        {"score": None, "total_size": 999, "rel_path": "a"},
        {"score": 50.0, "total_size": 1, "rel_path": "b"},
        {"score": 50.0, "total_size": 9, "rel_path": "c"},
        {"score": 90.0, "total_size": 1, "rel_path": "d"},
    ]
    assert [r["rel_path"] for r in rank_projects(rows)] == ["d", "c", "b", "a"]
    assert rank_key(None, 5, "x") > rank_key(0.0, 5, "x")


def test_squarify_areas_are_proportional_and_fill_the_box():
    items = [("a", 6), ("b", 6), ("c", 4), ("d", 3), ("e", 2), ("f", 2), ("g", 1)]
    rects = squarify(items, 0, 0, 600, 400)
    assert len(rects) == 7
    assert math.isclose(sum(w * h for _, _, _, w, h in rects), 600 * 400, rel_tol=1e-9)
    total = sum(s for _, s in items)
    sizes = dict(items)
    for k, x, y, w, h in rects:
        assert x >= -1e-6 and y >= -1e-6 and x + w <= 600 + 1e-6 and y + h <= 400 + 1e-6
        assert math.isclose(w * h, 600 * 400 * sizes[k] / total, rel_tol=1e-9)


def test_squarify_ignores_empty_and_zero():
    assert squarify([], 0, 0, 10, 10) == []
    assert squarify([("a", 0)], 0, 0, 10, 10) == []
    assert squarify([("a", 1)], 0, 0, 0, 10) == []
    assert len(squarify([("a", 1), ("b", 0)], 0, 0, 10, 10)) == 1
