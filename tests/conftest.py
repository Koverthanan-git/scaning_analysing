import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")   # GUI tests run without a screen

import pytest

from catlog.catalog import Catalog
from catlog.config import load_archives
from catlog.demo import make_demo


@pytest.fixture
def demo_cfg(tmp_path):
    return make_demo(tmp_path)


@pytest.fixture
def catalog(demo_cfg, tmp_path):
    """Scanned and scored demo catalog (not yet enriched)."""
    cat = Catalog(str(tmp_path / "test.db"), load_archives(demo_cfg))
    cat.scan()
    cat.score()
    yield cat
    cat.close()


def pid(cat, name):
    return cat.db.one("SELECT id FROM projects WHERE name = ?", (name,))["id"]


def fid(cat, project_name, rel_path):
    return cat.db.one(
        "SELECT f.id FROM files f JOIN projects p ON p.id = f.project_id WHERE p.name = ? AND f.rel_path = ?",
        (project_name, rel_path),
    )["id"]
