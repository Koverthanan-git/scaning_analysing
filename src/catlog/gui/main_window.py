"""Review window: pick a batch, check scores, drag files between buckets, verify or reject."""
from __future__ import annotations

import sys
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QHBoxLayout, QHeaderView, QLabel, QListWidget,
    QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..ai import provider_from_env
from ..catalog import Catalog
from ..models import BUCKETS
from .treemap_widget import TreemapWidget

BUCKET_TITLES = {"outputs": "Outputs", "resources": "Resources", "docs": "Docs", "ignored": "Ignored"}
ID_ROLE = Qt.ItemDataRole.UserRole


def _fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


class BucketList(QListWidget):
    """A bucket column. Items can be dragged in from the other buckets."""

    dropped = Signal()

    def __init__(self, bucket: str):
        super().__init__()
        self.bucket = bucket
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)

    def dropEvent(self, event) -> None:        # noqa: N802
        super().dropEvent(event)
        self.dropped.emit()


class MainWindow(QMainWindow):
    COLUMNS = ["Project", "Score", "Confidence", "Status", "Size"]

    def __init__(self, catalog: Catalog):
        super().__init__()
        self.catalog = catalog
        self.rows: list[dict[str, Any]] = []
        self.current_id: int | None = None
        self._file_bucket: dict[int, str] = {}
        self.setWindowTitle("catlog - review")
        self.resize(1250, 760)
        self._build_ui()
        self.refresh_progress()

    # -- layout ----------------------------------------------------------
    def _build_ui(self) -> None:
        bar = QHBoxLayout()
        self.archive_box = QComboBox()
        self.archive_box.addItem("All archives", None)
        for name in self.catalog.archives:
            self.archive_box.addItem(name, name)
        self.size_spin = QSpinBox()
        self.size_spin.setRange(1, 5000)
        self.size_spin.setValue(20)
        self.band_box = QComboBox()
        for label, val in (("Any score", None), ("High", "high"), ("Medium", "medium"), ("Low", "low"), ("Unscored", "unscored")):
            self.band_box.addItem(label, val)
        self.order_box = QComboBox()
        self.order_box.addItem("Least certain first", "uncertain")
        self.order_box.addItem("Highest score first", "score")
        self.unverified_only = QCheckBox("Unverified only")
        self.unverified_only.setChecked(True)
        self.load_btn = QPushButton("Load batch")
        self.load_btn.clicked.connect(self.load_batch)
        for label, w in (("Archive", self.archive_box), ("Batch size", self.size_spin), ("Band", self.band_box), ("Order", self.order_box)):
            bar.addWidget(QLabel(label))
            bar.addWidget(w)
        bar.addWidget(self.unverified_only)
        bar.addWidget(self.load_btn)
        bar.addStretch(1)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self.on_select)

        self.lists: dict[str, BucketList] = {}
        buckets = QHBoxLayout()
        for b in BUCKETS:
            col = QVBoxLayout()
            col.addWidget(QLabel(f"<b>{BUCKET_TITLES[b]}</b>"))
            lst = BucketList(b)
            lst.dropped.connect(self._sync_buckets, Qt.ConnectionType.QueuedConnection)  # after Qt finishes the drag
            lst.itemDoubleClicked.connect(self.inspect_item)
            self.lists[b] = lst
            col.addWidget(lst)
            buckets.addLayout(col)
        bucket_page = QWidget()
        bucket_page.setLayout(buckets)

        self.project_map = TreemapWidget()
        self.archive_map = TreemapWidget()
        self.archive_map.itemClicked.connect(self.on_archive_map_click)
        tabs = QTabWidget()
        tabs.addTab(bucket_page, "Files (drag between buckets)")
        tabs.addTab(self.project_map, "Project map")
        tabs.addTab(self.archive_map, "Archive map")

        self.info = QLabel("Load a batch to begin.")
        self.info.setWordWrap(True)
        self.description = QPlainTextEdit()
        self.description.setPlaceholderText("Short description of this project")
        self.description.setMaximumHeight(70)
        self.save_btn = QPushButton("Save description")
        self.ai_btn = QPushButton("Describe with AI")
        self.verify_btn = QPushButton("Verify (important)")
        self.reject_btn = QPushButton("Reject")
        self.save_btn.clicked.connect(self.save_description)
        self.ai_btn.clicked.connect(self.describe_with_ai)
        self.verify_btn.clicked.connect(lambda: self.decide("verified"))
        self.reject_btn.clicked.connect(lambda: self.decide("rejected"))
        actions = QHBoxLayout()
        for b in (self.save_btn, self.ai_btn, self.verify_btn, self.reject_btn):
            actions.addWidget(b)

        right = QVBoxLayout()
        right.addWidget(self.info)
        right.addWidget(tabs, 1)
        right.addWidget(self.description)
        right.addLayout(actions)
        right_w = QWidget()
        right_w.setLayout(right)

        split = QSplitter()
        split.addWidget(self.table)
        split.addWidget(right_w)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)

        self.progress_label = QLabel()
        central = QWidget()
        lay = QVBoxLayout(central)
        lay.addLayout(bar)
        lay.addWidget(split, 1)
        lay.addWidget(self.progress_label)
        self.setCentralWidget(central)

    # -- data ------------------------------------------------------------
    def load_batch(self) -> None:
        self.rows = self.catalog.batch(
            archive=self.archive_box.currentData(),
            size=self.size_spin.value(),
            band=self.band_box.currentData(),
            status="unverified" if self.unverified_only.isChecked() else None,
            order=self.order_box.currentData(),
        )
        self.table.setRowCount(0)
        for r in self.rows:
            self._append_row(r)
        self.archive_map.set_items(self.catalog.archive_map_items(self.archive_box.currentData()))
        self.refresh_progress()
        if self.rows:
            self.table.selectRow(0)
        else:
            self.current_id = None
            self._clear_detail("Nothing to review with these filters.")

    def _append_row(self, r: dict[str, Any]) -> None:
        i = self.table.rowCount()
        self.table.insertRow(i)
        self._fill_row(i, r)

    def _fill_row(self, i: int, r: dict[str, Any]) -> None:
        score = "-" if r["score"] is None else f"{r['score']:.1f}"
        values = [f"{r['archive']} / {r['rel_path']}", score, r["confidence"] or "-", r["status"], _fmt_size(r["total_size"])]
        for c, v in enumerate(values):
            item = QTableWidgetItem(v)
            item.setData(ID_ROLE, r["id"])
            self.table.setItem(i, c, item)

    def refresh_progress(self) -> None:
        parts = [
            f"{p['archive']}: {p['verified'] + p['rejected']}/{p['total']} checked, {p['unverified']} unverified"
            for p in self.catalog.progress()
        ]
        self.progress_label.setText("   |   ".join(parts))

    def _clear_detail(self, text: str) -> None:
        self.info.setText(text)
        for lst in self.lists.values():
            lst.clear()
        self.description.clear()
        self.project_map.set_items([])

    def on_select(self) -> None:
        sel = self.table.selectedItems()
        if not sel:
            return
        self.show_project(sel[0].data(ID_ROLE))

    def show_project(self, project_id: int) -> None:
        self.current_id = project_id
        p = self.catalog.project(project_id)
        bd = p["breakdown"] or {}
        score = "unscored" if p["score"] is None else f"{p['score']:.1f}"
        best = bd.get("best_file_name") or "none"
        self.info.setText(
            f"<b>{p['name']}</b> &nbsp; score {score} ({p['confidence'] or '-'} confidence, "
            f"coverage {p['coverage'] if p['coverage'] is not None else '-'}) &nbsp; best output: {best} &nbsp; status: {p['status']}"
        )
        self.description.setPlainText(p["description"] or "")
        self._fill_buckets()
        self.project_map.set_items(self.catalog.project_map_items(project_id))

    def _fill_buckets(self) -> None:
        assert self.current_id is not None
        files = self.catalog.project_files(self.current_id)
        self._file_bucket = {f["id"]: f["bucket"] for f in files}
        for b, lst in self.lists.items():
            lst.blockSignals(True)
            lst.clear()
            for f in (x for x in files if x["bucket"] == b):
                score = "-" if f["score"] is None else f"{f['score']:.0f}"
                item = QListWidgetItem(f"{f['name']}   [{score}]")
                item.setData(ID_ROLE, f["id"])
                item.setToolTip(f"{f['rel_path']}\n{_fmt_size(f['size'])}")
                lst.addItem(item)
            lst.blockSignals(False)

    # -- actions ---------------------------------------------------------
    def _sync_buckets(self) -> None:
        """Called after a drag and drop: store the moves, then show the re-scored project."""
        if self.current_id is None:
            return
        moves: dict[int, str] = {}
        for b, lst in self.lists.items():
            for i in range(lst.count()):
                fid = lst.item(i).data(ID_ROLE)
                if self._file_bucket.get(fid) != b:
                    moves[fid] = b
        if moves:
            self.catalog.set_buckets(self.current_id, moves)
            self._update_row_from_db()
            self.show_project(self.current_id)

    def _update_row_from_db(self) -> None:
        p = self.catalog.project(self.current_id)
        for i, r in enumerate(self.rows):
            if r["id"] == self.current_id:
                r.update(score=p["score"], confidence=p["confidence"], status=p["status"])
                self.table.blockSignals(True)
                self._fill_row(i, r)
                self.table.blockSignals(False)
                self.table.selectRow(i)

    def decide(self, status: str) -> None:
        if self.current_id is None:
            return
        self.catalog.set_status(self.current_id, status)
        self._update_row_from_db()
        self.refresh_progress()
        row = self.table.currentRow()
        if row + 1 < self.table.rowCount():
            self.table.selectRow(row + 1)

    def save_description(self) -> None:
        if self.current_id is not None:
            self.catalog.set_description(self.current_id, self.description.toPlainText().strip())

    def describe_with_ai(self) -> None:
        if self.current_id is None:
            return
        provider = provider_from_env()
        if provider is None:
            QMessageBox.information(self, "AI not configured", "Set CATLOG_AI=ollama or CATLOG_AI=anthropic, then restart.")
            return
        try:
            self.catalog.describe(self.current_id, provider)
        except Exception as exc:               # network / parse problems must not crash the window
            QMessageBox.warning(self, "AI description failed", str(exc))
            return
        self._update_row_from_db()
        self.show_project(self.current_id)

    def inspect_item(self, item: QListWidgetItem) -> None:
        info = self.catalog.inspect_file(item.data(ID_ROLE))
        QMessageBox.information(self, "Peek (read on demand, not stored)", str(info))

    def on_archive_map_click(self, project_id: int) -> None:
        for i, r in enumerate(self.rows):
            if r["id"] == project_id:
                self.table.selectRow(i)
                return
        self.statusBar().showMessage("That project is not in the current batch.", 4000)


def run(catalog: Catalog) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    win = MainWindow(catalog)
    win.show()
    win.load_batch()
    return app.exec()
