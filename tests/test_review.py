import pytest

from catlog.learning import MIN_SAMPLES, adjusted_weights
from catlog.review import build_batch
from conftest import fid, pid


def names(rows):
    return [r["name"] for r in rows]


def test_batch_defaults_to_unverified_and_respects_size(catalog):
    assert len(catalog.batch(size=4)) == 4
    assert len(catalog.batch(size=100)) == 6
    assert catalog.batch(size=0) == []


def test_least_certain_comes_first(catalog):
    rows = catalog.batch()
    assert rows[0]["name"] == "WeddingEdit_copy"            # the only project that is not high confidence yet
    rest = [r for r in rows[1:]]
    edges = [min(abs(r["score"] - 50), abs(r["score"] - 75)) for r in rest]
    assert edges == sorted(edges)                             # then closest to a band edge


def test_band_and_archive_filters(catalog):
    assert all(r["score"] >= 75 for r in catalog.batch(band="high"))
    assert names(catalog.batch(band="medium", order="score"))
    assert {r["archive"] for r in catalog.batch(archive="Archive2")} == {"Archive2"}
    scores = [r["score"] for r in catalog.batch(order="score")]
    assert scores == sorted(scores, reverse=True)


def test_status_flow_and_unverified_flagging(catalog):
    a, b = pid(catalog, "DDoS_Detect"), pid(catalog, "Brochure")
    assert catalog.set_status(a, "verified", "great") is True
    assert catalog.set_status(a, "verified") is False        # no change, no duplicate audit row
    assert catalog.set_status(b, "rejected") is True
    assert a not in [r["id"] for r in catalog.batch(size=100)]
    assert a in [r["id"] for r in catalog.batch(size=100, status=None)]
    prog = {p["archive"]: p for p in catalog.progress()}
    assert prog["Archive2"]["verified"] == 1 and prog["Archive1"]["rejected"] == 1
    assert prog["Archive1"]["unverified"] == 2 and prog["Archive2"]["unverified"] == 2
    audit = catalog.db.query("SELECT action, note FROM reviews WHERE project_id=?", (a,))
    assert [(r["action"], r["note"]) for r in audit] == [("verified", "great")]


def test_bad_inputs(catalog):
    with pytest.raises(ValueError):
        catalog.set_status(pid(catalog, "Brochure"), "maybe")
    with pytest.raises(KeyError):
        catalog.set_status(9999, "verified")
    with pytest.raises(ValueError):
        catalog.set_buckets(pid(catalog, "Brochure"), {fid(catalog, "Brochure", "brochure.indd"): "trash"})
    with pytest.raises(KeyError):                             # file of another project
        catalog.set_buckets(pid(catalog, "Brochure"), {fid(catalog, "DDoS_Detect", "model.h5"): "outputs"})


def test_bucket_override_and_reset(catalog):
    p = pid(catalog, "Brochure")
    f = fid(catalog, "Brochure", "brochure.indd")
    assert catalog.set_buckets(p, {f: "outputs"}) == 1
    assert catalog.db.one("SELECT bucket_user FROM files WHERE id=?", (f,))["bucket_user"] == "outputs"
    assert catalog.set_buckets(p, {f: "outputs"}) == 0       # same again: nothing to do
    assert catalog.set_buckets(p, {f: "resources"}) == 1     # back to the rule's suggestion
    assert catalog.db.one("SELECT bucket_user FROM files WHERE id=?", (f,))["bucket_user"] is None


def test_description_is_saved(catalog):
    p = pid(catalog, "Brochure")
    catalog.set_description(p, "Print brochure for client Y")
    assert catalog.project(p)["description"] == "Print brochure for client Y"


def test_learning_records_agreement_from_decisions(catalog):
    catalog.set_status(pid(catalog, "DDoS_Detect"), "verified")
    stats = {r["signal"]: (r["fired"], r["agreed"]) for r in catalog.db.query("SELECT * FROM signal_stats")}
    assert stats["format"] == (1, 1) and stats["keywords"] == (1, 1)
    catalog.set_status(pid(catalog, "New folder (3)"), "rejected")
    stats = {r["signal"]: (r["fired"], r["agreed"]) for r in catalog.db.query("SELECT * FROM signal_stats")}
    assert stats["format"][0] == 2                            # fired twice; the png's format value (0.6) disagreed with "rejected"
    assert stats["format"][1] == 1


def test_weights_change_only_after_enough_samples(catalog):
    base = {"keywords": 0.3, "format": 0.25}
    assert adjusted_weights(catalog.db, base) == base
    catalog.db.execute("INSERT INTO signal_stats VALUES('keywords', ?, ?)", (MIN_SAMPLES, MIN_SAMPLES // 2))
    catalog.db.execute("INSERT INTO signal_stats VALUES('format', ?, ?)", (MIN_SAMPLES - 1, 0))
    w = adjusted_weights(catalog.db, base)
    assert w["keywords"] == pytest.approx(0.3 * 1.0)          # 50% agreement -> factor 1.0
    assert w["format"] == 0.25                                # too few samples: unchanged
    catalog.db.execute("UPDATE signal_stats SET agreed = fired WHERE signal='keywords'")
    assert adjusted_weights(catalog.db, base)["keywords"] == pytest.approx(0.3 * 1.5)
    catalog.db.execute("UPDATE signal_stats SET agreed = 0 WHERE signal='keywords'")
    assert adjusted_weights(catalog.db, base)["keywords"] == pytest.approx(0.3 * 0.5)
