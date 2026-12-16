import gzip
import io
import json
import plistlib
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from catlog.preview import (
    AppInfo,
    extract_archive_member,
    generate_thumbnail,
    inspect_dmg_contents,
    inspect_file_preview,
    open_in_app,
    quick_look,
    read_archive_member,
    reveal_in_folder,
)
from conftest import fid, pid


def test_inspect_text_markdown_json_csv_and_notebook(tmp_path):
    md = tmp_path / "README.md"
    md.write_text("# Title\n\nHello **catlog**")
    assert inspect_file_preview(md)["kind"] == "markdown"

    js = tmp_path / "data.json"
    js.write_text('{"a":1,"b":[2]}')
    jres = inspect_file_preview(js)
    assert jres["kind"] == "json" and '"a": 1' in jres["text"]

    csv_f = tmp_path / "metrics.csv"
    csv_f.write_text("epoch,loss\n1,0.5\n2,0.2\n")
    cres = inspect_file_preview(csv_f)
    assert cres["kind"] == "csv" and cres["headers"] == ["epoch", "loss"] and cres["rows"] == [["1", "0.5"], ["2", "0.2"]]

    nb = tmp_path / "run.ipynb"
    nb.write_text(json.dumps({"cells": [{"cell_type": "code", "source": ["print(1)"], "outputs": [1]}]}))
    nres = inspect_file_preview(nb)
    assert nres["kind"] == "notebook" and nres["cells_with_output"] == 1 and nres["cells"][0]["source"] == "print(1)"


def test_inspect_media_pdf_dmg_and_missing(tmp_path):
    for name, expected in (("clip.mp4", "video"), ("song.mp3", "audio"), ("doc.pdf", "pdf"), ("pic.png", "image"), ("app.dmg", "dmg")):
        p = tmp_path / name
        p.write_bytes(b"data")
        res = inspect_file_preview(p)
        assert res["kind"] == expected
        assert res["is_executable"] is (name == "app.dmg")

    assert inspect_file_preview(tmp_path / "absent.txt")["kind"] == "missing"


def test_inspect_office_zip_and_prproj(tmp_path):
    docx = tmp_path / "report.docx"
    with zipfile.ZipFile(docx, "w") as zf:
        zf.writestr("word/document.xml", "<w:document xmlns:w='http://x'><w:body><w:p><w:r><w:t>Final Summary</w:t></w:r></w:p></w:body></w:document>")
        zf.writestr("docProps/thumbnail.jpeg", b"FAKEJPEG")
    dres = inspect_file_preview(docx)
    assert dres["kind"] == "office" and "Final Summary" in dres["text"] and dres["has_thumbnail"] is True

    thumb = generate_thumbnail(docx, tmp_path / "thumbs")
    assert thumb is not None and thumb.read_bytes() == b"FAKEJPEG"

    prproj = tmp_path / "edit.prproj"
    xml = "<PremiereData><Sequence ObjectUID='1'><Name>Main Cut</Name></Sequence><ActualMediaFilePath>/Volumes/Raw/clip01.mov</ActualMediaFilePath></PremiereData>"
    with gzip.open(prproj, "wb") as gz:
        gz.write(xml.encode("utf-8"))
    pres = inspect_file_preview(prproj)
    assert pres["kind"] == "prproj" and pres["sequences"] == ["Main Cut"] and pres["media_refs"] == ["clip01.mov"]


def test_archive_preview_and_safe_temp_extract(tmp_path):
    zpath = tmp_path / "bundle.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("docs/notes.txt", "inside zip")
        zf.writestr("img/pic.png", b"\x89PNG\r\n")
        zf.writestr("../escape.txt", "evil")

    info = inspect_file_preview(zpath)
    assert info["kind"] == "archive" and info["total_entries"] == 3 and info["can_extract"] is True
    assert read_archive_member(zpath, "docs/notes.txt")["text"] == "inside zip"
    assert read_archive_member(zpath, "img/pic.png")["kind"] == "image_bytes"
    assert read_archive_member(zpath, "../escape.txt")["kind"] == "error"

    dest = tmp_path / "sandbox"
    out = extract_archive_member(zpath, "docs/notes.txt", dest)
    assert out.read_text() == "inside zip" and dest.resolve() in out.resolve().parents
    with pytest.raises(ValueError):
        extract_archive_member(zpath, "../escape.txt", dest)

    tpath = tmp_path / "bundle.tar.gz"
    with tarfile.open(tpath, "w:gz") as tf:
        data = b"tar hello"
        ti = tarfile.TarInfo("readme.txt")
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))
    assert inspect_file_preview(tpath)["format"] == "tar"
    assert read_archive_member(tpath, "readme.txt")["text"] == "tar hello"
    assert extract_archive_member(tpath, "readme.txt", dest).read_bytes() == b"tar hello"


def test_open_in_app_guards_executables_and_launches_safely(tmp_path, monkeypatch):
    launched = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: launched.append(cmd))

    dmg = tmp_path / "Calc.dmg"
    dmg.write_bytes(b"dmg")
    ok, msg = open_in_app(dmg)
    assert ok is False and "executable" in msg and not launched

    ok2, _ = open_in_app(dmg, allow_executable=True)
    assert ok2 is True and launched

    launched.clear()
    txt = tmp_path / "notes.txt"
    txt.write_text("hi")
    ok3, _ = open_in_app(txt)
    assert ok3 is True and launched
    ok4, _ = reveal_in_folder(txt)
    assert ok4 is True and len(launched) == 2

    if hasattr(subprocess, "Popen"):
        import sys
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/qlmanage" if name == "qlmanage" else None)
        ok5, _ = quick_look(txt)
        assert ok5 is True


def test_inspect_dmg_contents_mounts_readonly_and_detaches(tmp_path, monkeypatch):
    import sys

    monkeypatch.setattr(sys, "platform", "darwin")
    calls = []
    fake_vol = tmp_path / "fake_vol"
    fake_vol.mkdir()
    (fake_vol / "Calc.app").mkdir()
    (fake_vol / "README.txt").write_text("read me")

    class Proc:
        def __init__(self, rc=0, stdout=b"", stderr=b""):
            self.returncode, self.stdout, self.stderr = rc, stdout, stderr

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if cmd[:2] == ["hdiutil", "attach"]:
            assert "-readonly" in cmd and "-nobrowse" in cmd
            payload = plistlib.dumps({"system-entities": [{"mount-point": str(fake_vol)}]})
            return Proc(0, stdout=payload)
        return Proc(0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    dmg = tmp_path / "Calc.dmg"
    dmg.write_bytes(b"dmg")
    res = inspect_dmg_contents(dmg)
    assert res["kind"] == "dmg_contents"
    assert [e["name"] for e in res["entries"]] == ["Calc.app", "README.txt"]
    assert any(c[:2] == ["hdiutil", "detach"] for c in calls)


def test_catalog_preview_facade(catalog):
    f_id = fid(catalog, "DDoS_Detect", "results.csv")
    info = catalog.preview_file(f_id)
    assert info["file"]["id"] == f_id
    assert info["kind"] in ("csv", "text", "binary")
    assert catalog.project(pid(catalog, "DDoS_Detect"))["id"] == info["file"]["project_id"]

    # Overwrite with real CSV text and confirm clean tabular parse through Catalog
    Path(info["path"]).write_text("col1,col2\n1,2\n")
    info2 = catalog.preview_file(f_id)
    assert info2["kind"] == "csv" and info2["headers"] == ["col1", "col2"]
