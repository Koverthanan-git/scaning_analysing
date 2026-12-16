import json

from catlog.scorer import score_project
from catlog.rules import Rules
from conftest import fid, pid


def comp(cat, file_id):
    return {c["id"]: c["value"] for c in json.loads(cat.db.one("SELECT breakdown FROM files WHERE id=?", (file_id,))["breakdown"])["components"]}


def test_everything_scored_in_range(catalog):
    for r in catalog.db.query("SELECT score FROM projects"):
        assert r["score"] is not None and 0 <= r["score"] <= 100
    for r in catalog.db.query("SELECT score FROM files"):
        assert r["score"] is not None and 0 <= r["score"] <= 100


def test_best_output_is_found(catalog):
    assert catalog.project(pid(catalog, "WeddingEdit"))["breakdown"]["best_file_name"] == "final_v3.mp4"
    assert catalog.project(pid(catalog, "DDoS_Detect"))["breakdown"]["best_file_name"] == "report_final.pdf"
    assert catalog.project(pid(catalog, "Calc_App"))["breakdown"]["best_file_name"] == "Calc.dmg"


def test_junk_scores_zero_and_resources_score_lower_than_outputs(catalog):
    assert catalog.db.one("SELECT score FROM files WHERE id=?", (fid(catalog, "New folder (3)", "~tmp123.tmp"),))["score"] == 0.0
    out = catalog.db.one("SELECT score FROM files WHERE id=?", (fid(catalog, "WeddingEdit", "Render/final_v3.mp4"),))["score"]
    raw = catalog.db.one("SELECT score FROM files WHERE id=?", (fid(catalog, "WeddingEdit", "Footage/clip001.mov"),))["score"]
    assert out > 90 and raw <= 50


def test_project_ranking_is_sensible(catalog):
    s = {r["name"]: r["score"] for r in catalog.db.query("SELECT name, score FROM projects")}
    assert s["DDoS_Detect"] > s["WeddingEdit"] > s["New folder (3)"]
    assert s["New folder (3)"] < 75                      # messy folder is not "high"


def test_duplicates_need_hashing_then_older_copy_loses(catalog):
    newest = fid(catalog, "WeddingEdit", "Render/final_v3.mp4")
    older = fid(catalog, "WeddingEdit_copy", "Render/final_v3.mp4")
    assert "uniqueness" not in comp(catalog, newest)                       # same size elsewhere, not hashed yet
    assert catalog.project(pid(catalog, "WeddingEdit_copy"))["confidence"] == "medium"
    res = catalog.enrich()
    assert res["hashed"] == 2                                              # only the size-colliding pair was read
    assert comp(catalog, newest)["uniqueness"] == 1.0
    assert comp(catalog, older)["uniqueness"] == 0.0
    assert catalog.project(pid(catalog, "WeddingEdit_copy"))["confidence"] == "high"
    assert catalog.project(pid(catalog, "WeddingEdit_copy"))["score"] < catalog.project(pid(catalog, "WeddingEdit"))["score"]


def test_enrich_twice_hashes_nothing_new(catalog):
    catalog.enrich()
    assert catalog.enrich()["hashed"] == 0


def test_moving_a_file_rescores_the_project(catalog):
    wedding = pid(catalog, "WeddingEdit")
    before = catalog.project(wedding)
    catalog.set_buckets(wedding, {fid(catalog, "WeddingEdit", "Render/final_v3.mp4"): "ignored"})
    after = catalog.project(wedding)
    assert after["breakdown"]["best_file_name"] == "test.mp4"
    assert after["score"] < before["score"]
    catalog.set_buckets(wedding, {fid(catalog, "WeddingEdit", "Render/final_v3.mp4"): "outputs"})
    assert catalog.project(wedding)["score"] == before["score"]            # moving back restores it


def test_ai_importance_is_off_by_default_and_used_when_weighted(catalog):
    p = pid(catalog, "Brochure")
    base = catalog.project(p)["score"]
    catalog.db.execute("UPDATE projects SET ai_json=? WHERE id=?", (json.dumps({"importance": 0.0}), p))
    catalog.rescore([p])
    assert catalog.project(p)["score"] == base                              # weight 0: ignored
    rules = Rules.from_dict(catalog.archives["Archive1"].rules)
    pw = dict(rules.project_weights, ai_importance=0.5)
    score_project(catalog.db, p, rules, project_weights=pw)
    assert catalog.project(p)["score"] < base                               # AI says "not important"
    assert any(c["id"] == "ai_importance" for c in catalog.project(p)["breakdown"]["components"])


def test_weak_dates_step_confidence_down(tmp_path):
    # every file has the same modified day (as after a bulk copy): recency is used but flagged weak
    import os
    from catlog.catalog import Catalog
    from catlog.config import ArchiveConfig, load_rules_dict

    root = tmp_path / "A" / "proj"
    for name, size in (("final.mp4", 9000), ("clip.mov", 8000), ("notes.txt", 5000)):
        (root).mkdir(parents=True, exist_ok=True)
        f = root / name
        f.write_bytes(b"x" * size)
        os.utime(f, (1_600_000_000 + size, 1_600_000_000 + size))        # same day, different seconds
    cat = Catalog(str(tmp_path / "w.db"), [ArchiveConfig("A", tmp_path / "A", 1, load_rules_dict())])
    cat.scan(); cat.score()
    row = cat.db.one("SELECT confidence, breakdown FROM files WHERE name='final.mp4'")
    assert row["confidence"] in ("medium", "low")
    cat.close()


def test_breakdown_is_kept_only_for_top_files(tmp_path):
    from catlog.catalog import Catalog
    from catlog.config import ArchiveConfig, load_rules_dict
    from catlog.scorer import KEEP_BREAKDOWN

    root = tmp_path / "A" / "proj"
    root.mkdir(parents=True)
    for i in range(KEEP_BREAKDOWN + 15):
        (root / f"file{i:02d}.txt").write_bytes(b"x" * (5000 + i))
    (root / "final.mp4").write_bytes(b"x" * 9000)
    cat = Catalog(str(tmp_path / "k.db"), [ArchiveConfig("A", tmp_path / "A", 1, load_rules_dict())])
    cat.scan(); cat.score()
    kept = cat.db.one("SELECT COUNT(*) c FROM files WHERE breakdown IS NOT NULL")["c"]
    assert kept <= KEEP_BREAKDOWN + 1
    best = cat.project(1)["breakdown"]["best_file_id"]
    assert cat.db.one("SELECT breakdown FROM files WHERE id=?", (best,))["breakdown"] is not None
    cat.close()
