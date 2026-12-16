from catlog.scoring import Signal, compute_score, confidence_for, min_band

W = {"a": 0.5, "b": 0.5}


def test_unknown_signal_is_dropped_not_zero():
    r = compute_score({"a": Signal(1.0), "b": Signal(None, "n/a")}, W)
    assert r.score == 100.0                    # renormalised over the answered weight
    assert r.coverage == 0.5 and r.confidence == "medium"
    assert r.missing == [{"id": "b", "reason": "n/a"}]


def test_all_answered():
    r = compute_score({"a": Signal(1.0), "b": Signal(0.0)}, W)
    assert r.score == 50.0 and r.coverage == 1.0 and r.confidence == "high"


def test_zero_weight_switches_signal_off():
    r = compute_score({"a": Signal(0.8)}, {"a": 0.5, "b": 0.0})
    assert r.coverage == 1.0 and r.missing == []


def test_nothing_answered_returns_none():
    assert compute_score({"a": Signal(None)}, W) is None
    assert compute_score({}, W) is None


def test_values_are_clamped():
    assert compute_score({"a": Signal(1.7), "b": Signal(-3)}, W).score == 50.0


def test_contributions_add_up_to_score():
    r = compute_score({"a": Signal(0.9), "b": Signal(0.3)}, W)
    assert abs(sum(c["contribution"] for c in r.components) - r.score) < 0.11


def test_confidence_bands_and_step_down():
    assert confidence_for(0.8) == "high" and confidence_for(0.79) == "medium"
    assert confidence_for(0.5) == "medium" and confidence_for(0.49) == "low"
    assert confidence_for(1.0, substituted=True) == "medium"
    assert confidence_for(0.5, substituted=True) == "low"
    assert confidence_for(0.1, substituted=True) == "low"


def test_substituted_signal_lowers_confidence():
    r = compute_score({"a": Signal(1.0, substituted=True), "b": Signal(1.0)}, W)
    assert r.confidence == "medium"


def test_min_band():
    assert min_band("high", "medium") == "medium"
    assert min_band("high", "high") == "high"
