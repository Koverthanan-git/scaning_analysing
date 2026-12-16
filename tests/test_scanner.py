import json
import os

import pytest

from catlog.config import load_archives
from catlog.scanner import probe, scan_archive
from catlog.catalog import Catalog
from conftest import pid


def test_scan_counts_and_skip_dirs(catalog):
    p = {r["archive"]: r for r in catalog.progress()}
    assert p["Archive1"]["total"] == 3 and p["Archive2"]["total"] == 3
    files = catalog.db.one("SELECT COUNT(*) c FROM files")["c"]
    assert files == 15 + 12                       # .git and __pycache__ contents are not scanned
    assert catalog.db.one("SELECT COUNT(*) c FROM files WHERE rel_path LIKE '.git/%'")["c"] == 0


def test_markers_recorded(catalog):
    wedding = catalog.project(pid(catalog, "WeddingEdit"))
    assert "Project.prproj" in json.loads(catalog.db.one("SELECT markers FROM projects WHERE id=?", (wedding["id"],))["markers"])
    ddos = catalog.db.one("SELECT markers FROM projects WHERE name='DDoS_Detect'")["markers"]
    assert ".git" in json.loads(ddos)


def test_only_metadata_is_stored(catalog):
    cols = {r["name"] for r in catalog.db.query("PRAGMA table_info(files)")}
    assert not ({"content", "data", "blob"} & cols)


def test_loose_files_above_project_depth_are_counted_not_cataloged(demo_cfg, tmp_path):
    cfg = load_archives(demo_cfg)
    (cfg[1].root / "stray.txt").write_text("x")
    cat = Catalog(str(tmp_path / "l.db"), cfg)
    res = cat.scan("Archive2")["Archive2"]
    assert res["loose_files"] == 1 and res["projects"] == 3
    cat.close()


def test_rescan_is_idempotent_and_keeps_review_status(catalog):
    p = pid(catalog, "Brochure")
    catalog.set_status(p, "verified")
    before = catalog.db.one("SELECT COUNT(*) c FROM files")["c"]
    catalog.scan()
    assert catalog.db.one("SELECT COUNT(*) c FROM files")["c"] == before
    assert catalog.db.one("SELECT COUNT(*) c FROM projects")["c"] == 6
    assert catalog.project(p)["status"] == "verified"
    assert catalog.project(p)["score"] is None          # files changed hands: needs re-scoring


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlinks")
def test_symlinks_are_not_followed(demo_cfg, tmp_path):
    cfg = load_archives(demo_cfg)
    target = cfg[1].root / "Sem6" / "DDoS_Detect"
    try:
        os.symlink(target, cfg[1].root / "Sem6" / "link_to_ddos")
    except OSError:
        pytest.skip("cannot create symlink")
    cat = Catalog(str(tmp_path / "s.db"), cfg)
    assert cat.scan("Archive2")["Archive2"]["projects"] == 3
    cat.close()


def test_missing_root_raises(tmp_path):
    from catlog.config import ArchiveConfig, load_rules_dict
    from catlog.db import Database

    db = Database(":memory:")
    with pytest.raises(FileNotFoundError):
        scan_archive(db, ArchiveConfig("x", tmp_path / "nope", 1, load_rules_dict()))


def test_probe_suggests_the_right_depth(demo_cfg):
    cfg = load_archives(demo_cfg)
    assert probe(cfg[0].root)["suggested_depth"] == 3
    assert probe(cfg[1].root)["suggested_depth"] == 2
