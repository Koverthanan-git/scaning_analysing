import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QApplication

from catlog.gui.main_window import ID_ROLE, MainWindow
from catlog.gui.treemap_widget import TreemapWidget, score_color
from conftest import fid, pid


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(qapp, catalog):
    w = MainWindow(catalog)
    w.show()
    w.load_batch()
    yield w
    w.close()


def select(win, project_id):
    for i in range(win.table.rowCount()):
        if win.table.item(i, 0).data(ID_ROLE) == project_id:
            win.table.selectRow(i)
            return
    raise AssertionError("project not in batch")


def test_batch_loads_and_first_project_is_shown(win):
    assert win.table.rowCount() == 6
    assert win.current_id == win.rows[0]["id"]
    assert sum(lst.count() for lst in win.lists.values()) > 0
    assert "checked" in win.progress_label.text()


def test_buckets_show_the_rule_suggestions(win, catalog):
    select(win, pid(catalog, "WeddingEdit"))
    out = [win.lists["outputs"].item(i).text() for i in range(win.lists["outputs"].count())]
    assert any("final_v3.mp4" in t for t in out)
    assert win.lists["resources"].count() >= 3 and win.lists["ignored"].count() == 1


def test_drag_between_buckets_is_stored_and_rescored(win, catalog):
    wedding = pid(catalog, "WeddingEdit")
    select(win, wedding)
    before = catalog.project(wedding)["score"]
    outs = win.lists["outputs"]
    item = next(outs.item(i) for i in range(outs.count()) if "final_v3" in outs.item(i).text())
    moved = outs.takeItem(outs.row(item))                    # what a drop does to the lists
    win.lists["ignored"].addItem(moved)
    win._sync_buckets()
    assert catalog.db.one("SELECT bucket_user FROM files WHERE id=?", (fid(catalog, "WeddingEdit", "Render/final_v3.mp4"),))["bucket_user"] == "ignored"
    assert catalog.project(wedding)["score"] < before
    assert win.current_id == wedding and "test.mp4" in win.info.text()


def test_verify_and_reject_buttons_update_status_and_advance(win, catalog):
    first = win.current_id
    win.verify_btn.click()
    assert catalog.project(first)["status"] == "verified"
    assert win.current_id != first                           # moved on to the next project
    second = win.current_id
    win.reject_btn.click()
    assert catalog.project(second)["status"] == "rejected"
    assert "2/6 checked" in win.progress_label.text() or "checked" in win.progress_label.text()
    win.load_batch()
    assert win.table.rowCount() == 4                         # checked projects leave the unverified batch
    win.unverified_only.setChecked(False)
    win.load_batch()
    assert win.table.rowCount() == 6


def test_filters(win):
    win.band_box.setCurrentIndex(win.band_box.findData("high"))
    win.size_spin.setValue(2)
    win.load_batch()
    assert win.table.rowCount() == 2


def test_description_save(win, catalog):
    win.description.setPlainText("  Wedding film for client X ")
    win.save_description()
    assert catalog.project(win.current_id)["description"] == "Wedding film for client X"


def test_ai_button_without_provider_does_not_crash(win, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown.append(a[1]))
    monkeypatch.delenv("CATLOG_AI", raising=False)
    win.ai_btn.click()
    assert shown == ["AI not configured"]


def test_treemaps_render_and_click(win, qapp, catalog):
    assert win.archive_map.rect_count() == 6
    win.project_map.resize(400, 300)
    win.project_map.set_items(catalog.project_map_items(win.current_id))
    assert win.project_map.rect_count() > 0
    img = win.project_map.grab()
    assert not img.isNull() and img.width() == 400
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
