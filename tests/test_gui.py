import pytest

pytest.importorskip("PySide6")

from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from catlog.catalog import Catalog
from catlog.config import load_archives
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


def test_explorer_active_classification_filter_updates_live(win, catalog):
    brochure = pid(catalog, "Brochure")
    win.load_project(brochure)
    idx_imp = win.explorer.cls_box.findData("important")
    win.explorer.cls_box.setCurrentIndex(idx_imp)
    assert len(win.explorer._file_items) == 0

    pdf_id = fid(catalog, "Brochure", "brochure_final.pdf")
    win.preview.classificationRequested.emit(pdf_id, "important")
    assert pdf_id in win.explorer._file_items
    assert win.explorer.tree.topLevelItem(0).isExpanded()


def test_manual_file_selection_does_not_mark_viewed(win, catalog):
    brochure = pid(catalog, "Brochure")
    win.load_project(brochure)
    target = win._sorted_files[2]["id"]
    assert catalog.get_file_classification(target)["review_status"] == "not_viewed"

    win.explorer.highlight_file(target, emit_signal=True)
    assert win.current_file_id == target
    assert catalog.get_file_classification(target)["review_status"] == "not_viewed"


def test_initial_proposed_structure_preserves_original_hierarchy(win, catalog):
    wedding = pid(catalog, "WeddingEdit")
    win.load_project(wedding)
    struct = catalog.get_proposed_structure(wedding)
    assert "Render" in struct["folders"]
    assert "Footage" in struct["folders"]
    assert "Important" not in struct["folders"]
    assert "Unimportant" not in struct["folders"]
    assert "Unverified" not in struct["folders"]
    by_id = {f["id"]: f for f in struct["files"]}
    assert by_id[fid(catalog, "WeddingEdit", "Render/final_v3.mp4")]["proposed_path"] == "Render/final_v3.mp4"


def test_acceptance_1_to_3_classification_updates_proposed_destinations(win, catalog):
    brochure = pid(catalog, "Brochure")
    win.load_project(brochure)
    pdf_id = fid(catalog, "Brochure", "brochure_final.pdf")

    # 1. Mark Important -> moves into Important/brochure_final.pdf
    win.preview.classificationRequested.emit(pdf_id, "important")
    assert catalog.get_file_classification(pdf_id)["proposed_path"] == "Important/brochure_final.pdf"
    assert "Important" in win.destination._dir_items
    assert win.destination._file_items[pdf_id].text(0).startswith("brochure_final.pdf")

    # 2. Change to Unimportant -> removed from Important/, moves to Unimportant/
    win.preview.classificationRequested.emit(pdf_id, "unimportant")
    assert catalog.get_file_classification(pdf_id)["proposed_path"] == "Unimportant/brochure_final.pdf"
    assert "Important" not in win.destination._dir_items
    assert "Unimportant" in win.destination._dir_items

    # 3. Change to Unverified -> moves from Unimportant/ to Unverified/
    win.preview.classificationRequested.emit(pdf_id, "unverified")
    assert catalog.get_file_classification(pdf_id)["proposed_path"] == "Unverified/brochure_final.pdf"
    assert "Unimportant" not in win.destination._dir_items
    assert "Unverified" in win.destination._dir_items


def test_acceptance_4_and_5_manual_nested_folders_moves_rename_undo(win, catalog, monkeypatch):
    wedding = pid(catalog, "WeddingEdit")
    win.load_project(wedding)
    final_id = fid(catalog, "WeddingEdit", "Render/final_v3.mp4")

    # Classify as Important first
    win.preview.classificationRequested.emit(final_id, "important")
    assert catalog.get_file_classification(final_id)["proposed_path"] == "Important/final_v3.mp4"

    # 5. Create nested proposed folder Core/FinalCuts (purely virtual, nothing on disk)
    core = win.destination.create_folder("", "Core")
    sub = win.destination.create_folder(core, "FinalCuts")
    assert sub == "Core/FinalCuts"
    assert not (catalog.db.project_abs_path(wedding) / "Core").exists()

    # 4. Move file into Core/FinalCuts without changing classification
    moved = win.destination.move_file_to_folder(final_id, "Core/FinalCuts")
    assert moved == "Core/FinalCuts/final_v3.mp4"
    cls = catalog.get_file_classification(final_id)
    assert cls["classification"] == "important" and cls["dest_overridden"] == 1

    # Validation rejects duplicates and unsafe names
    warns = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warns.append(a[1]))
    assert win.destination.create_folder("", "Core") is None
    assert win.destination.create_folder("", "../escape") is None
    assert len(warns) == 2

    # Rename proposed folder Core -> Deliverables and undo
    assert win.destination.rename_folder("Core", "Deliverables") == "Deliverables"
    assert catalog.get_file_classification(final_id)["proposed_path"] == "Deliverables/FinalCuts/final_v3.mp4"
    assert win.destination.undo_last_change() is True
    assert catalog.get_file_classification(final_id)["proposed_path"] == "Core/FinalCuts/final_v3.mp4"


def test_acceptance_6_to_8_persistence_untouched_source_and_apply(qapp, demo_cfg, tmp_path, monkeypatch):
    db_path = str(tmp_path / "persist.db")
    archives = load_archives(demo_cfg)
    cat1 = Catalog(db_path, archives)
    cat1.scan()
    cat1.score()

    w1 = MainWindow(cat1)
    w1.show()
    brochure = pid(cat1, "Brochure")
    w1.load_project(brochure)

    pdf_id = fid(cat1, "Brochure", "brochure_final.pdf")
    draft_id = fid(cat1, "Brochure", "brochure_draft.pdf")
    photo_id = fid(cat1, "Brochure", "Links/photo1.jpg")

    w1.preview.classificationRequested.emit(pdf_id, "important")
    w1.preview.classificationRequested.emit(draft_id, "unimportant")
    w1.destination.create_folder("", "Archive_Empty")
    w1.destination.create_folder("Archive_Empty", "Sub")
    w1.destination.move_file_to_folder(photo_id, "Archive_Empty/Sub")

    out_root = tmp_path / "approved_output"
    out_root.mkdir()
    w1.destination.set_destination(out_root)

    # 7. Original filesystem untouched & out_root has no copied files or folders yet
    assert not (out_root / "Important").exists()
    assert not (out_root / "Archive_Empty").exists()
    assert cat1.db.file_abs_path(pdf_id).exists()

    w1.close()
    w1.deleteLater()
    qapp.processEvents()
    cat1.close()

    # 6. Restart app on same DB and confirm all classifications, proposed folders, and output root persist
    cat2 = Catalog(db_path, archives)
    w2 = MainWindow(cat2)
    w2.show()
    w2.load_project(brochure)

    assert w2.destination.active_destination() == out_root.resolve()
    assert cat2.get_file_classification(pdf_id)["classification"] == "important"
    assert cat2.get_file_classification(pdf_id)["proposed_path"] == "Important/brochure_final.pdf"
    assert cat2.get_file_classification(draft_id)["proposed_path"] == "Unimportant/brochure_draft.pdf"
    assert cat2.get_file_classification(photo_id)["proposed_path"] == "Archive_Empty/Sub/photo1.jpg"

    # 8. Confirm and apply organization -> resulting disk structure matches approved preview
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    res = w2.destination.apply_organization()
    assert res is not None and res["applied"] == 5

    assert (out_root / "Important" / "brochure_final.pdf").is_file()
    assert (out_root / "Unimportant" / "brochure_draft.pdf").is_file()
    assert (out_root / "Archive_Empty" / "Sub" / "photo1.jpg").is_file()
    # Originals untouched
    assert cat2.db.file_abs_path(pdf_id).exists()
    assert cat2.db.file_abs_path(photo_id).exists()

    w2.close()
    w2.deleteLater()
    qapp.processEvents()
    cat2.close()


def test_classify_auto_advances_and_prompts_on_manual_override(win, catalog, monkeypatch):
    brochure = pid(catalog, "Brochure")
    win.load_project(brochure)
    first_id = win._sorted_files[0]["id"]
    second_id = win._sorted_files[1]["id"]
    assert win.current_file_id == first_id

    # Classifying advances automatically to next unviewed file; Prev returns without losing viewed state
    win.preview.classificationRequested.emit(first_id, "important")
    assert win.current_file_id == second_id
    win.go_previous_file()
    assert win.current_file_id == first_id
    assert catalog.get_file_classification(first_id)["review_status"] == "viewed"

    # Manually customize destination folder for first_id
    win.destination.create_folder("", "Core")
    win.destination.move_file_to_folder(first_id, "Core")
    assert catalog.get_file_classification(first_id)["proposed_path"] == "Core/" + win._sorted_files[0]["name"]

    # Reclassifying while overridden prompts rather than silently overwriting: choose "Keep Custom Folder"
    class FakeBoxKeep:
        ButtonRole = QMessageBox.ButtonRole
        StandardButton = QMessageBox.StandardButton

        def __init__(self, *a, **k):
            self.buttons = []

        def setWindowTitle(self, *_): pass
        def setText(self, *_): pass

        def addButton(self, label, role=None):
            b = (label, role)
            self.buttons.append(b)
            return b

        def exec(self):
            return 0

        def clickedButton(self):
            return next(b for b in self.buttons if "Keep" in b[0])

    monkeypatch.setattr("catlog.gui.main_window.QMessageBox", FakeBoxKeep)
    win.preview.classificationRequested.emit(first_id, "unimportant")
    cls = catalog.get_file_classification(first_id)
    assert cls["classification"] == "unimportant"
    assert cls["proposed_path"].startswith("Core/")

    # Choose "Move to Important/" to explicitly resolve and update destination
    class FakeBoxMove(FakeBoxKeep):
        def clickedButton(self):
            return next(b for b in self.buttons if "Move to" in b[0])

    monkeypatch.setattr("catlog.gui.main_window.QMessageBox", FakeBoxMove)
    win.preview.classificationRequested.emit(first_id, "important")
    cls2 = catalog.get_file_classification(first_id)
    assert cls2["classification"] == "important"
    assert cls2["proposed_path"].startswith("Important/")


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
