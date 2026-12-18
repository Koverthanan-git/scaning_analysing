import pytest

pytest.importorskip("PySide6")

from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from catlog.gui.explorer_panel import KIND_ROLE, VALUE_ROLE
from catlog.gui.main_window import MainWindow
from catlog.gui.treemap_widget import score_color
from conftest import fid, pid


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(qapp, catalog):
    w = MainWindow(catalog)
    w.show()
    yield w
    w.close()
    w.deleteLater()
    qapp.processEvents()


def test_workspace_removes_batch_and_sequence_controls(win):
    assert not hasattr(win, "size_spin")
    assert not hasattr(win, "band_box")
    assert not hasattr(win, "order_box")
    assert not hasattr(win, "load_btn")
    assert not hasattr(win, "seq_review_btn")
    assert win.browser is not None
    assert win.explorer is not None
    assert win.preview is not None
    assert win.destination is not None
    assert win.browser.project_box.count() == 6


def test_storage_browser_discovers_and_scans_directory(win, tmp_path):
    src_root = tmp_path / "workspace_scan"
    proj = src_root / "MyWebApp"
    (proj / "src").mkdir(parents=True)
    (proj / "package.json").write_text('{"name": "my-web-app"}')
    (proj / "src" / "index.js").write_text("console.log('ok');\n")
    (proj / "README.md").write_text("# My Web App\n")

    win.browser.set_source_path(src_root)
    assert win.browser.scan_btn.isEnabled()
    win.browser.scan_selected_source(auto_accept=True)

    assert win.current_id is not None
    assert win.catalog.project(win.current_id)["name"] == "MyWebApp"
    assert win.current_file_id is not None


def test_storage_browser_standalone_file_preview(win, tmp_path):
    note = tmp_path / "standalone_notes.md"
    note.write_text("# Standalone\n\nPreview without cataloging.")
    win.browser.set_source_path(note)
    assert win.current_file_id is None
    assert "standalone_notes.md" in win.preview.title_label.text()
    assert not win.preview.btn_important.isEnabled()


def test_explorer_tree_search_filters_and_metadata(win, catalog):
    wedding = pid(catalog, "WeddingEdit")
    win.load_project(wedding)

    # Select a directory node and verify directory metadata updates
    root_item = win.explorer.tree.topLevelItem(0)
    win.explorer.tree.setCurrentItem(root_item)
    assert "DIRECTORY METADATA" in win.explorer.metadata_panel.header.text()

    # Select a specific file and verify file metadata updates
    readme_id = fid(catalog, "WeddingEdit", "README.txt")
    win.explorer.highlight_file(readme_id, emit_signal=False)
    assert "FILE METADATA" in win.explorer.metadata_panel.header.text()

    # Search filename filter narrows tree cleanly
    win.explorer.search_edit.setText("final_v3")
    assert len(win.explorer._file_items) == 1 and fid(catalog, "WeddingEdit", "Render/final_v3.mp4") in win.explorer._file_items
    win.explorer.search_edit.clear()

    # Extension filter narrows tree cleanly
    idx = win.explorer.ext_box.findData("prproj")
    assert idx > 0
    win.explorer.ext_box.setCurrentIndex(idx)
    assert all(f["ext"] == "prproj" for f in win.explorer._filtered_files())
    win.explorer.ext_box.setCurrentIndex(0)


def test_manual_file_selection_does_not_mark_viewed(win, catalog):
    brochure = pid(catalog, "Brochure")
    win.load_project(brochure)
    target = win._sorted_files[2]["id"]
    assert catalog.get_file_classification(target)["review_status"] == "not_viewed"

    win.explorer.highlight_file(target, emit_signal=True)
    assert win.current_file_id == target
    assert catalog.get_file_classification(target)["review_status"] == "not_viewed"


def test_classify_persists_updates_destination_and_auto_advances(win, catalog):
    brochure = pid(catalog, "Brochure")
    win.load_project(brochure)
    first_id = win._sorted_files[0]["id"]
    second_id = win._sorted_files[1]["id"]
    assert win.current_file_id == first_id

    # Classify first file as Important -> persists, updates Destination tree, advances to second file
    win.preview.classificationRequested.emit(first_id, "important")
    cls = catalog.get_file_classification(first_id)
    assert cls["classification"] == "important" and cls["review_status"] == "viewed"
    assert win.current_file_id == second_id
    assert win.destination._plan.stats["important"] == 1

    # Revisit previous file cleanly without losing viewed state
    win.go_previous_file()
    assert win.current_file_id == first_id
    assert catalog.get_file_classification(first_id)["review_status"] == "viewed"


def test_destination_folder_creation_validation_and_apply(win, catalog, tmp_path, monkeypatch):
    brochure = pid(catalog, "Brochure")
    win.load_project(brochure)

    dest_root = tmp_path / "dest_root"
    dest_root.mkdir()
    win.destination.set_destination(dest_root)

    # Create valid nested folder
    created = win.destination.create_folder_in(dest_root, "Organized_ClientY")
    assert created is not None and created.is_dir()
    assert win.destination.active_destination() == created.resolve()

    # Duplicate or unsafe folder names are blocked with warning
    warns = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warns.append(a[1]))
    assert win.destination.create_folder_in(dest_root, "Organized_ClientY") is None
    assert win.destination.create_folder_in(dest_root, "../escape") is None
    assert len(warns) == 2

    # Classify a file, then apply organization non-destructively
    pdf_id = fid(catalog, "Brochure", "brochure_final.pdf")
    win.preview.classificationRequested.emit(pdf_id, "important")

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    res = win.destination.apply_organization()
    assert res is not None and res["applied"] >= 1
    assert (created / "Important" / "brochure_final.pdf").exists()
    assert catalog.db.file_abs_path(pdf_id).exists()


def test_treemaps_render_and_click(win, qapp, catalog):
    win.right_tabs.setCurrentIndex(1)
    qapp.processEvents()
    assert win.archive_map.rect_count() == 6
    win.project_map.resize(400, 300)
    win.project_map.set_items(catalog.project_map_items(win.current_id))
    assert win.project_map.rect_count() > 0
    img = win.project_map.grab()
    assert not img.isNull() and img.width() > 0
    got = []
    win.archive_map.resize(400, 300)
    win.archive_map.set_items(catalog.archive_map_items())
    win.archive_map.itemClicked.connect(got.append)
    rect, item = win.archive_map._rects[0]
    win.archive_map.itemClicked.emit(item["key"])
    assert got == [item["key"]]
    assert win.archive_map.item_at(rect.center())["key"] == item["key"]


def test_score_color_hue_and_fade():
    green, red, grey = score_color(100, "verified"), score_color(0, "verified"), score_color(None)
    assert green.hue() > red.hue() and green.alpha() == 255 and grey.alpha() == 150
    assert score_color(50, "rejected").alpha() < score_color(50, "unverified").alpha() < score_color(50, "verified").alpha()
