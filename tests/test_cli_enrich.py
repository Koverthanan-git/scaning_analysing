from catlog.cli import main
from catlog.enrich import file_hash, peek


def test_cli_end_to_end(tmp_path, capsys):
    folder = tmp_path / "d"
    assert main(["demo", str(folder)]) == 0
    base = ["--db", str(tmp_path / "c.db"), "--config", str(folder / "archives.toml")]
    capsys.readouterr()
    assert main(base + ["scan"]) == 0
    out = capsys.readouterr().out
    assert "Archive1: 3 projects, 15 files" in out and "Archive2: 3 projects, 12 files" in out
    assert main(base + ["score"]) == 0
    assert main(base + ["enrich"]) == 0
    capsys.readouterr()
    assert main(base + ["batch", "--size", "3"]) == 0
    assert len(capsys.readouterr().out.strip().splitlines()) == 4        # header + 3 rows
    assert main(base + ["verify", "1"]) == 0
    assert main(base + ["verify", "1"]) == 0
    out = capsys.readouterr().out
    assert "updated" in out and "no change" in out
    assert main(base + ["progress"]) == 0
    assert "1 verified" in capsys.readouterr().out
    assert main(base + ["describe", "1"]) == 2                           # no AI provider configured


def test_cli_probe(demo_cfg, capsys):
    from catlog.config import load_archives

    root = load_archives(demo_cfg)[0].root
    assert main(["probe", str(root)]) == 0
    assert "suggested project_depth: 3" in capsys.readouterr().out


def test_hash_quick_vs_full_and_edges(tmp_path):
    small = tmp_path / "s.bin"
    small.write_bytes(b"abc" * 100)
    assert file_hash(small).startswith("q:") and file_hash(small, full=True).startswith("f:")
    big1, big2 = tmp_path / "b1", tmp_path / "b2"
    data = bytes(range(256)) * (3 * 4096)          # ~3 MiB
    big1.write_bytes(data)
    big2.write_bytes(data)
    assert file_hash(big1) == file_hash(big2)
    big2.write_bytes(data[:-1] + b"X")              # last byte differs: quick hash looks at the tail
    assert file_hash(big1) != file_hash(big2)
    assert file_hash(tmp_path / "missing") is None


def test_peek_variants(tmp_path):
    import json, zipfile

    t = tmp_path / "README.md"; t.write_text("hello world")
    assert peek(t) == {"kind": "text", "text": "hello world"}
    z = tmp_path / "a.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("one.txt", "1"); zf.writestr("two.txt", "2")
    assert peek(z)["total"] == 2
    nb = tmp_path / "n.ipynb"; nb.write_text(json.dumps({"cells": [{"outputs": [1]}, {"outputs": []}]}))
    assert peek(nb) == {"kind": "notebook", "cells": 2, "cells_with_output": 1}
    assert peek(tmp_path / "gone.txt")["kind"] == "error"
    bad = tmp_path / "bad.zip"; bad.write_bytes(b"not a zip")
    assert peek(bad)["kind"] == "error"
