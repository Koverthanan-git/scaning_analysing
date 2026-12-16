"""Review window: 3-pane workspace with review queue, live center file preview/app launcher, and bucket sorting."""
from __future__ import annotations

import sys
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QPushButton,
    QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..ai import provider_from_env
from ..catalog import Catalog
from ..models import BUCKETS
from .preview_widget import FilePreviewWidget
from .treemap_widget import TreemapWidget

BUCKET_TITLES = {"outputs": "Outputs", "resources": "Resources", "docs": "Docs", "ignored": "Ignored"}
ID_ROLE = Qt.ItemDataRole.UserRole


def _fmt_size(n: int) -> str:
    val = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024 or unit == "TB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024
    return str(n)


class BucketList(QListWidget):
    """A bucket column. Supports file selection, drag-and-drop moves, and drop highlights."""

    dropped = Signal()

    def __init__(self, bucket: str):
        super().__init__()
        self.bucket = bucket
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setMinimumHeight(92)
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self._set_drop_highlight(False)

    def _set_drop_highlight(self, active: bool) -> None:
        if active:
            self.setStyleSheet("QListWidget { border: 2px solid #3b82f6; border-radius: 4px; }")
        else:
            self.setStyleSheet("QListWidget { border: 1px solid palette(mid); border-radius: 4px; }")

    def dragEnterEvent(self, event) -> None:     # noqa: N802
        self._set_drop_highlight(True)
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:      # noqa: N802
        self._set_drop_highlight(True)
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event) -> None:     # noqa: N802
        self._set_drop_highlight(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:          # noqa: N802
        self._set_drop_highlight(False)
        super().dropEvent(event)
        self.dropped.emit()


class MainWindow(QMainWindow):
    COLUMNS = ["Project", "Score", "Confidence", "Status", "Size"]

    def __init__(self, catalog: Catalog):
        super().__init__()
        self.catalog = catalog
        self.rows: list[dict[str, Any]] = []
        self.current_id: int | None = None
        self.current_file_id: int | None = None
        self._file_bucket: dict[int, str] = {}
        self.setWindowTitle("catlog - review")
        self.resize(1380, 840)
        self._build_ui()
        self.refresh_progress()

    # -- layout ----------------------------------------------------------
    def _build_ui(self) -> None:
        bar = QHBoxLayout()
        bar.setSpacing(8)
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
        self.load_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.load_btn.clicked.connect(self.load_batch)
        for label, w in (("Archive", self.archive_box), ("Batch size", self.size_spin), ("Band", self.band_box), ("Order", self.order_box)):
            bar.addWidget(QLabel(label))
            bar.addWidget(w)
        bar.addWidget(self.unverified_only)
        bar.addWidget(self.load_btn)
        bar.addStretch(1)

        # Left pane: batch queue
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setMinimumSectionSize(54)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, len(self.COLUMNS)):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumWidth(300)
        self.table.itemSelectionChanged.connect(self.on_select)

        # Center pane: live file preview + app launcher
        self.preview = FilePreviewWidget(self.catalog, self)
        self.preview.bucketMoveRequested.connect(self._move_single_file)
        self.preview.statusMessage.connect(lambda m: self.statusBar().showMessage(m, 4000))

        # Right pane: file buckets + interactive treemaps
        self.lists: dict[str, BucketList] = {}
        self._bucket_headers: dict[str, QLabel] = {}
        buckets = QVBoxLayout()
        buckets.setContentsMargins(6, 6, 6, 6)
        buckets.setSpacing(6)
        for b in BUCKETS:
            title = QLabel(f"<b>{BUCKET_TITLES[b]}</b>")
            self._bucket_headers[b] = title
            buckets.addWidget(title)
            lst = BucketList(b)
            lst.dropped.connect(self._sync_buckets, Qt.ConnectionType.QueuedConnection)
            lst.itemClicked.connect(lambda item, bucket=b: self._on_bucket_item_clicked(bucket, item))
            lst.itemDoubleClicked.connect(self.inspect_item)
            lst.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            lst.customContextMenuRequested.connect(lambda pos, bucket=b: self._bucket_context_menu(bucket, pos))
            self.lists[b] = lst
            buckets.addWidget(lst, 2 if b in ("outputs", "resources") else 1)
        bucket_page = QWidget()
        bucket_page.setLayout(buckets)

        self.project_map = TreemapWidget()
        self.project_map.itemClicked.connect(self.on_project_map_click)
        self.archive_map = TreemapWidget()
        self.archive_map.itemClicked.connect(self.on_archive_map_click)
        tabs = QTabWidget()
        tabs.addTab(bucket_page, "Files (drag or click)")
        tabs.addTab(self.project_map, "Project map")
        tabs.addTab(self.archive_map, "Archive map")
        tabs.setMinimumWidth(290)

        # Project header card above center + right
        info_card = QFrame()
        info_card.setFrameShape(QFrame.Shape.StyledPanel)
        info_lay = QVBoxLayout(info_card)
        info_lay.setContentsMargins(10, 6, 10, 6)
        self.info = QLabel("Load a batch to begin.")
        self.info.setWordWrap(True)
        info_lay.addWidget(self.info)

        # Center + Right splitter
        work_split = QSplitter(Qt.Orientation.Horizontal)
        work_split.addWidget(self.preview)
        work_split.addWidget(tabs)
        work_split.setStretchFactor(0, 3)
        work_split.setStretchFactor(1, 2)
        work_split.setSizes([610, 390])

        # Bottom description + review decision controls
        self.description = QPlainTextEdit()
        self.description.setPlaceholderText("Short description of this project (note: shortcuts V/R pause while typing)")
        self.description.setMaximumHeight(54)
        self.save_btn = QPushButton("Save description")
        self.ai_btn = QPushButton("Describe with AI")
        self.reject_btn = QPushButton("Reject (R)")
        self.verify_btn = QPushButton("Verify (important) (V)")
        for b in (self.save_btn, self.ai_btn, self.reject_btn, self.verify_btn):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.verify_btn.setStyleSheet(
            "QPushButton { background-color: #15803d; color: white; font-weight: 600; padding: 6px 14px; border-radius: 4px; }"
            "QPushButton:hover { background-color: #166534; }"
        )
        self.reject_btn.setStyleSheet(
            "QPushButton { background-color: #991b1b; color: white; font-weight: 600; padding: 6px 14px; border-radius: 4px; }"
            "QPushButton:hover { background-color: #7f1d1d; }"
        )
        self.save_btn.clicked.connect(self.save_description)
        self.ai_btn.clicked.connect(self.describe_with_ai)
        self.verify_btn.clicked.connect(lambda: self.decide("verified"))
        self.reject_btn.clicked.connect(lambda: self.decide("rejected"))
        actions = QHBoxLayout()
        actions.addWidget(self.save_btn)
        actions.addWidget(self.ai_btn)
        actions.addStretch(1)
        actions.addWidget(self.reject_btn)
        actions.addWidget(self.verify_btn)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(6)
        right.addWidget(info_card)
        right.addWidget(work_split, 1)
        right.addWidget(self.description)
        right.addLayout(actions)
        right_w = QWidget()
        right_w.setLayout(right)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.table)
        split.addWidget(right_w)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 3)
        split.setSizes([340, 1020])

        self.progress_label = QLabel()
        central = QWidget()
        lay = QVBoxLayout(central)
        lay.addLayout(bar)
        lay.addWidget(split, 1)
        lay.addWidget(self.progress_label)
        self.setCentralWidget(central)

    # -- keyboard shortcuts ----------------------------------------------
    def keyPressEvent(self, event: QKeyEvent) -> None:   # noqa: N802
        focus = QApplication.focusWidget()
        if isinstance(focus, (QPlainTextEdit, QSpinBox)):
            super().keyPressEvent(event)
            return
        key = event.key()
        if key == Qt.Key.Key_V and self.current_id is not None:
            self.decide("verified")
            return
        if key == Qt.Key.Key_R and self.current_id is not None:
            self.decide("rejected")
            return
        if key == Qt.Key.Key_Space and self.current_file_id is not None and sys.platform == "darwin":
            self.preview.quick_look_current()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:       # noqa: N802
        self.preview.cleanup()
        super().closeEvent(event)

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
            self.current_file_id = None
            self._clear_detail("Nothing to review with these filters.")

    def _append_row(self, r: dict[str, Any]) -> None:
        i = self.table.rowCount()
        self.table.insertRow(i)
        self._fill_row(i, r)

    def _fill_row(self, i: int, r: dict[str, Any]) -> None:
        score = "-" if r["score"] is None else f"{r['score']:.1f}"
        full_name = f"{r['archive']} / {r['rel_path']}"
        values = [full_name, score, r["confidence"] or "-", r["status"], _fmt_size(r["total_size"])]
        for c, v in enumerate(values):
            item = QTableWidgetItem(v)
            item.setData(ID_ROLE, r["id"])
            item.setToolTip(f"{full_name}\nScore: {score} ({r['confidence'] or '-'})\nSize: {_fmt_size(r['total_size'])}")
            if c in (1, 4):
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if c == 3:
                if r["status"] == "verified":
                    item.setForeground(QColor("#22c55e"))
                elif r["status"] == "rejected":
                    item.setForeground(QColor("#ef4444"))
            self.table.setItem(i, c, item)

    def refresh_progress(self) -> None:
        parts = [
            f"{p['archive']}: {p['verified'] + p['rejected']}/{p['total']} checked, {p['unverified']} unverified"
            for p in self.catalog.progress()
        ]
        self.progress_label.setText("   |   ".join(parts))

    def _clear_detail(self, text: str) -> None:
        self.info.setText(text)
        for b, lst in self.lists.items():
            lst.clear()
            self._bucket_headers[b].setText(f"<b>{BUCKET_TITLES[b]}</b> (0)")
        self.description.clear()
        self.project_map.set_items([])
        self.preview.clear(text)

    def on_select(self) -> None:
        sel = self.table.selectedItems()
        if not sel:
            return
        self.show_project(sel[0].data(ID_ROLE))

    def show_project(self, project_id: int, preferred_file_id: int | None = None) -> None:
        self.current_id = project_id
        p = self.catalog.project(project_id)
        bd = p["breakdown"] or {}
        score = "unscored" if p["score"] is None else f"{p['score']:.1f}"
        best = bd.get("best_file_name") or "none"
        self.info.setText(
            f"<b>{p['name']}</b> &nbsp; "
            f"score <b>{score}</b> ({p['confidence'] or '-'} confidence, coverage {p['coverage'] if p['coverage'] is not None else '-'})"
            f" &nbsp; • &nbsp; best output: <b>{best}</b> &nbsp; • &nbsp; status: <b>{p['status']}</b>"
        )
        self.description.setPlainText(p["description"] or "")
        files = self._fill_buckets()
        self.project_map.set_items(self.catalog.project_map_items(project_id))
        self.archive_map.set_selected_key(project_id)

        target_fid = self._pick_preview_file(files, preferred_file_id, bd.get("best_file_id"))
        if target_fid is not None:
            self.select_file(target_fid)
        else:
            self.current_file_id = None
            self.preview.clear("This project has no files.")

    def _pick_preview_file(
        self, files: list[dict[str, Any]], preferred_file_id: int | None, best_file_id: int | None
    ) -> int | None:
        ids = {f["id"] for f in files}
        if preferred_file_id in ids:
            return preferred_file_id
        if best_file_id in ids:
            return best_file_id
        non_ignored = [f for f in files if f["bucket"] != "ignored"]
        pool = non_ignored or files
        return pool[0]["id"] if pool else None

    def _fill_buckets(self) -> list[dict[str, Any]]:
        assert self.current_id is not None
        files = self.catalog.project_files(self.current_id)
        self._file_bucket = {f["id"]: f["bucket"] for f in files}
        for b, lst in self.lists.items():
            bucket_files = [x for x in files if x["bucket"] == b]
            self._bucket_headers[b].setText(f"<b>{BUCKET_TITLES[b]}</b> ({len(bucket_files)})")
            lst.blockSignals(True)
            lst.clear()
            for f in bucket_files:
                score = "-" if f["score"] is None else f"{f['score']:.0f}"
                item = QListWidgetItem(f"{f['name']}   [{score}]  •  {_fmt_size(f['size'])}")
                item.setData(ID_ROLE, f["id"])
                item.setToolTip(f"{f['rel_path']}\nSize: {_fmt_size(f['size'])}\nClick to preview • Drag to move bucket")
                lst.addItem(item)
            lst.blockSignals(False)
        return files

    def select_file(self, file_id: int) -> None:
        self.current_file_id = file_id
        for lst in self.lists.values():
            lst.blockSignals(True)
            lst.clearSelection()
            for i in range(lst.count()):
                it = lst.item(i)
                if it.data(ID_ROLE) == file_id:
                    it.setSelected(True)
                    lst.scrollToItem(it)
            lst.blockSignals(False)
        self.project_map.set_selected_key(file_id)
        self.preview.show_file(file_id)

    # -- actions ---------------------------------------------------------
    def _on_bucket_item_clicked(self, bucket: str, item: QListWidgetItem) -> None:
        fid = item.data(ID_ROLE)
        if fid is not None:
            for b, lst in self.lists.items():
                if b != bucket:
                    lst.blockSignals(True)
                    lst.clearSelection()
                    lst.blockSignals(False)
            self.current_file_id = fid
            self.project_map.set_selected_key(fid)
            self.preview.show_file(fid)

    def _bucket_context_menu(self, bucket: str, pos) -> None:
        lst = self.lists[bucket]
        item = lst.itemAt(pos)
        if item is None:
            return
        fid = item.data(ID_ROLE)
        if fid is None:
            return
        self.select_file(fid)
        menu = QMenu(self)
        act_open = menu.addAction("Open in Installed App")
        act_ql = menu.addAction("Quick Look") if sys.platform == "darwin" else None
        act_find = menu.addAction("Show in Finder" if sys.platform == "darwin" else "Show in Folder")
        menu.addSeparator()
        move_actions: dict[Any, str] = {}
        for target_b in BUCKETS:
            if target_b != bucket:
                move_actions[menu.addAction(f"Move to {BUCKET_TITLES[target_b]}")] = target_b
        chosen = menu.exec(lst.mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is act_open:
            self.preview.open_current_in_app()
        elif act_ql is not None and chosen is act_ql:
            self.preview.quick_look_current()
        elif chosen is act_find:
            self.preview.reveal_current()
        elif chosen in move_actions:
            self._move_single_file(fid, move_actions[chosen])

    def _move_single_file(self, file_id: int, bucket: str) -> None:
        if self.current_id is None:
            return
        if self.catalog.set_buckets(self.current_id, {file_id: bucket}):
            self._update_row_from_db()
            self.show_project(self.current_id, preferred_file_id=file_id)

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
            keep_fid = self.current_file_id if self.current_file_id not in moves else next(iter(moves))
            self.show_project(self.current_id, preferred_file_id=keep_fid)

    def _update_row_from_db(self) -> None:
        if self.current_id is None:
            return
        p = self.catalog.project(self.current_id)
        for i, r in enumerate(self.rows):
            if r["id"] == self.current_id:
                r.update(score=p["score"], confidence=p["confidence"], status=p["status"])
                self.table.blockSignals(True)
                self._fill_row(i, r)
                self.table.selectRow(i)
                self.table.blockSignals(False)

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
        self.show_project(self.current_id, preferred_file_id=self.current_file_id)

    def inspect_item(self, item: QListWidgetItem) -> None:
        fid = item.data(ID_ROLE)
        if fid is not None:
            self.select_file(fid)
            self.preview.open_current_in_app()

    def on_project_map_click(self, file_id: int) -> None:
        self.select_file(file_id)

    def on_archive_map_click(self, project_id: int) -> None:
        for i, r in enumerate(self.rows):
            if r["id"] == project_id:
                self.table.selectRow(i)
                return
        self.table.blockSignals(True)
        self.table.clearSelection()
        self.table.blockSignals(False)
        self.show_project(project_id)
        self.statusBar().showMessage("Loaded project outside the current batch filter.", 4000)


def run(catalog: Catalog) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    win = MainWindow(catalog)
    win.show()
    win.load_batch()
    return app.exec()
