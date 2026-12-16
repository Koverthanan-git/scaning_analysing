import pytest

from catlog.catalog import Catalog
from catlog.config import load_archives, load_rules_dict
from catlog.rules import Rules


def test_default_rules_load_and_are_complete():
    r = Rules.from_dict(load_rules_dict())
    assert abs(sum(r.file_weights.values()) - 1.0) < 1e-9
    assert set(r.bucket_factor) == {"outputs", "resources", "docs", "ignored"}


def test_archive_override_merges_tables_and_replaces_lists(tmp_path):
    (tmp_path / "ov.toml").write_text('[keywords]\npositive = ["master"]\n[weights.file]\nkeywords = 0.5\n')
    (tmp_path / "a.toml").write_text(f'[[archive]]\nname="A"\nroot="{tmp_path}"\nproject_depth=2\nrules="ov.toml"\n')
    a = load_archives(tmp_path / "a.toml")[0]
    r = Rules.from_dict(a.rules)
    assert r.positive == {"master"}                       # list replaced
    assert r.file_weights["keywords"] == 0.5 and r.file_weights["format"] == 0.25   # table merged
    assert "unknown_ext" not in r.ext_to_class and r.ext_to_class["mp4"] == "A"     # untouched parts survive


def test_override_changes_scoring_per_archive(demo_cfg, tmp_path):
    cfgs = load_archives(demo_cfg)
    cfgs[0].rules["keywords"]["positive"] = []             # Archive1 no longer knows "final"/"render"
    cat = Catalog(str(tmp_path / "o.db"), cfgs)
    cat.scan(); cat.score()
    a1 = cat.db.one("SELECT score FROM projects WHERE name='WeddingEdit'")["score"]
    cat.close()
    cat2 = Catalog(str(tmp_path / "o2.db"), load_archives(demo_cfg))
    cat2.scan(); cat2.score()
    assert a1 < cat2.db.one("SELECT score FROM projects WHERE name='WeddingEdit'")["score"]
    cat2.close()


def test_bad_config_is_rejected(tmp_path):
    (tmp_path / "d.toml").write_text(f'[[archive]]\nname="A"\nroot="{tmp_path}"\n[[archive]]\nname="A"\nroot="{tmp_path}"\n')
    with pytest.raises(ValueError):
        load_archives(tmp_path / "d.toml")
    (tmp_path / "z.toml").write_text(f'[[archive]]\nname="A"\nroot="{tmp_path}"\nproject_depth=0\n')
    with pytest.raises(ValueError):
        load_archives(tmp_path / "z.toml")
