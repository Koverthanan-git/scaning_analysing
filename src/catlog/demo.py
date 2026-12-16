"""Builds a small fake archive pair so the whole flow can be tried (and tested) without real data."""
from __future__ import annotations

import os
import random
from pathlib import Path

DAY = 86400
BASE = 1_600_000_000   # fixed base time so tests are deterministic


def _write(path: Path, size: int, age_days: float, seed: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(seed or str(path))
    path.write_bytes(rnd.randbytes(size))
    t = BASE - int(age_days * DAY)
    os.utime(path, (t, t))


def make_demo(base: Path) -> Path:
    """Create two archives under ``base`` and an archives.toml next to them. Returns the config path."""
    a1, a2 = base / "Archive1", base / "Archive2"
    # Archive1 layout: year/client/project  -> project_depth = 3
    w = a1 / "2019/ClientX/WeddingEdit"
    _write(w / "Render/final_v3.mp4", 60_000, 10, seed="wedding-final")
    _write(w / "Render/test.mp4", 20_000, 30)
    _write(w / "Footage/clip001.mov", 90_000, 60)
    _write(w / "Footage/clip002.mov", 85_000, 60)
    _write(w / "Project.prproj", 8_000, 12)
    _write(w / "Adobe Premiere Pro Auto-Save/Project-auto.prproj", 7_000, 11)
    _write(w / "README.txt", 5_000, 50)
    b = a1 / "2020/ClientY/Brochure"
    _write(b / "brochure_final.pdf", 40_000, 5)
    _write(b / "brochure_draft.pdf", 30_000, 40)
    _write(b / "brochure.indd", 25_000, 6)
    _write(b / "Links/photo1.jpg", 15_000, 100)
    _write(b / "assets/logo.png", 12_000, 100)
    m = a1 / "2021/Misc/New folder (3)"
    _write(m / "Copy of design.psd", 18_000, 70)
    _write(m / "design.png", 9_000, 69)
    _write(m / "~tmp123.tmp", 6_000, 69)
    # Archive2 layout: semester/project -> project_depth = 2
    d = a2 / "Sem6/DDoS_Detect"
    _write(d / "report_final.pdf", 50_000, 3)
    _write(d / "model.h5", 70_000, 4)
    _write(d / "results.csv", 14_000, 4)
    _write(d / "train.ipynb", 22_000, 6)
    _write(d / "dataset/train.csv", 200_000, 30)
    _write(d / "README.md", 5_500, 8)
    _write(d / ".git/HEAD", 100, 8)
    c = a2 / "Sem6/Calc_App"
    _write(c / "app.py", 9_000, 20)
    _write(c / "main.py", 7_000, 21)
    _write(c / "dist/Calc.dmg", 55_000, 19)
    _write(c / "__pycache__/app.cpython-312.pyc", 6_000, 19)
    _write(c / "README.md", 5_200, 22)
    dup = a2 / "Sem5/WeddingEdit_copy"
    _write(dup / "Render/final_v3.mp4", 60_000, 200, seed="wedding-final")   # same bytes, older copy
    _write(dup / "notes.txt", 5_100, 200)
    cfg = base / "archives.toml"
    cfg.write_text(
        f'''[[archive]]
name = "Archive1"
root = "{a1}"
project_depth = 3

[[archive]]
name = "Archive2"
root = "{a2}"
project_depth = 2
'''
    )
    return cfg
