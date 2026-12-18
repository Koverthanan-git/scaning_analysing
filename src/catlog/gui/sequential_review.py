"""Sequential file review workspace: left navigation/review history panel,
right file inspection panel, classification-driven workflow."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QSplitter, QStackedWidget, QVBoxLayout, QWidget,
)

from ..catalog import Catalog
from ..models import BUCKET_TITLES


CLASSIFICATION_COLORS = {
    "important": QColor("#15803d"),
    "unimportant": QColor("#991b1b"),
    "unverified": QColor("#9ca3af"),
}
REVIEW_STATUS_COLORS = {
    "not_viewed": QColor("#e5e7eb"),
    "currently_viewing": QColor("#fef3c7"),
    "viewed": QColor("#dbeafe"),
}


def _fmt_size(n: int) -> str:
    val = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024 or unit == "TB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024
    return str(n)


def _fmt_time(ts: int | None) -> str:
    if ts is None:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


class ClassificationChip(QLabel):
    """Small colored chip showing a file's classification."""

    def __init__(self, classification: str = "unverified", parent: QWidget | None = None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumWidth(64)
        self.setMaximumHeight(20)
        self.set_classification(classification)

    def set_classification(self, classification: str) -> None:
        col = CLASSIFICATION_COLORS.get(classification, CLASSIFICATION_COLORS["unverified"])
        self.setText(classification.upper())
        self.setStyleSheet(
            f"QLabel {{ background-color: {col.name()}; color: white; "
            f"border-radius: 3px; font-size: 10px; font-weight: 600; padding: 1px 6px; }}"
        )


class ReviewFileItem(QListWidgetItem):
    """A list widget item representing a file in the review queue."""

    def __init__(self, file_info: dict[str, Any], position: int):
        super().__init__()
        self.file_id = file_info["id"]
        self.position = position
        name = file_info["name"]
        ext = file_info.get("ext") or ""
        classification = file_info.get("classification", "unverified")
        review_status = file_info.get("review_status", "not_viewed")
        size = _fmt_size(file_info.get("size", 0))

        status_tag = {
            "not_viewed": "",
            "currently_viewing": " [VIEWING]",
            "viewed": " [viewed]",
        }.get(review_status, "")

        self.setText(f"{position + 1}. {name} ({ext}) {status_tag}  •  {size}")
        self.setToolTip(
            f"{file_info.get('rel_path', '')}\n"
            f"Classification: {classification}\n"
            f"Review status: {review_status}\n"
            f"Size: {size}\n"
            f"Path: {file_info.get('abs_path', '')}"
        )
        self._refresh_appearance(classification, review_status)

    def _refresh_appearance(self, classification: str, review_status: str) -> None:
        col = CLASSIFICATION_COLORS.get(classification, CLASSIFICATION_COLORS["unverified"])
        self.setForeground(col)
        bg = REVIEW_STATUS_COLORS.get(review_status, QColor("#ffffff"))
        self.setBackground(bg)
        font = QFont()
        font.setBold(review_status == "currently_viewing")
        self.setFont(font)


class SequentialReviewWidget(QWidget):
    """Two-panel sequential review workspace.

    Left panel: previously viewed files, currently selected file, upcoming queue.
    Right panel: file metadata, preview, classification controls, progress.
    """

    classificationChanged = Signal(int, str)
    reviewCompleted = Signal()

    def __init__(self, catalog: Catalog, project_id: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.catalog = catalog
        self.project_id = project_id
        self.files: list[dict[str, Any]] = []
        self.current_position = 0
        self._temp_dir = None
        self._build_ui()
        self.load_project()

    # -- layout ----------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header bar with project info and progress
        header = QFrame()
        header.setFrameShape(QFrame.Shape.StyledPanel)
        header.setFixedHeight(52)
        h_lay = QHBoxLayout(header)
        h_lay.setContentsMargins(12, 6, 12, 6)

        self.proj_label = QLabel("Loading project...")
        self.proj_label.setStyleSheet("font-size: 14px; font-weight: 600;")
        h_lay.addWidget(self.proj_label)
        h_lay.addStretch(1)

        self.progress_label = QLabel("0 / 0")
        self.progress_label.setStyleSheet("font-size: 12px; color: #6b7280;")
        h_lay.addWidget(self.progress_label)

        self.close_btn = QPushButton("Close Review")
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.close_review)
        h_lay.addWidget(self.close_btn)

        root.addWidget(header)

        # Main split: left navigation | right inspection
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 2)

        # ---- Left panel: Navigation & Review History ----
        left = QWidget()
        left.setMinimumWidth(300)
        left.setMaximumWidth(420)
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(8, 8, 8, 8)
        left_lay.setSpacing(6)

        left_lay.addWidget(QLabel("<b>Review Queue</b>"))
        filter_bar = QHBoxLayout()
        self.search_edit = QLabel()  # placeholder for future search
        self.search_edit.setText("")
        filter_bar.addWidget(self.search_edit)
        left_lay.addLayout(filter_bar)

        self.queue_list = QListWidget()
        self.queue_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.queue_list.itemClicked.connect(self._on_queue_item_clicked)
        left_lay.addWidget(self.queue_list, 1)

        nav_hint = QLabel("Click any file to review it. Current file is highlighted.")
        nav_hint.setStyleSheet("color: #9ca3af; font-size: 11px;")
        nav_hint.setWordWrap(True)
        left_lay.addWidget(nav_hint)

        split.addWidget(left)

        # ---- Right panel: File Inspection Workspace ----
        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(12, 12, 12, 12)
        right_lay.setSpacing(8)

        # File header
        self.file_title = QLabel("No file selected")
        self.file_title.setStyleSheet("font-size: 16px; font-weight: 600;")
        self.file_title.setWordWrap(True)
        right_lay.addWidget(self.file_title)

        self.file_meta = QLabel("")
        self.file_meta.setStyleSheet("color: #6b7280; font-size: 12px;")
        self.file_meta.setWordWrap(True)
        right_lay.addWidget(self.file_meta)

        # Preview area
        self.preview_stack = QStackedWidget()
        self.preview_msg = QLabel("Select a file to inspect.")
        self.preview_msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_msg.setWordWrap(True)
        self.preview_stack.addWidget(self.preview_msg)
        right_lay.addWidget(self.preview_stack, 1)

        # Classification controls
        cls_frame = QFrame()
        cls_frame.setFrameShape(QFrame.Shape.StyledPanel)
        cls_lay = QVBoxLayout(cls_frame)
        cls_lay.setContentsMargins(10, 8, 10, 8)
        cls_lay.setSpacing(8)

        cls_lay.addWidget(QLabel("<b>Classification</b>"))
        cls_row = QHBoxLayout()
        self.btn_important = QPushButton("Important")
        self.btn_unimportant = QPushButton("Unimportant")
        self.btn_unverified = QPushButton("Unverified")
        for b in (self.btn_important, self.btn_unimportant, self.btn_unverified):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setMinimumHeight(34)
        self.btn_important.clicked.connect(lambda: self._classify("important"))
        self.btn_unimportant.clicked.connect(lambda: self._classify("unimportant"))
        self.btn_unverified.clicked.connect(lambda: self._classify("unverified"))
        cls_row.addWidget(self.btn_important)
        cls_row.addWidget(self.btn_unimportant)
        cls_row.addWidget(self.btn_unverified)
        cls_row.addStretch(1)
        cls_lay.addLayout(cls_row)

        # Review status
        self.review_status_label = QLabel("Review status: not viewed")
        self.review_status_label.setStyleSheet("color: #6b7280; font-size: 12px;")
        cls_lay.addWidget(self.review_status_label)

        # Navigation buttons
        nav_row = QHBoxLayout()
        self.prev_btn = QPushButton("Previous")
        self.next_btn = QPushButton("Next →")
        self.skip_btn = QPushButton("Skip")
        for b in (self.prev_btn, self.next_btn, self.skip_btn):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setMinimumHeight(32)
        self.prev_btn.clicked.connect(self.go_previous)
        self.next_btn.clicked.connect(self.go_next)
        self.skip_btn.clicked.connect(self.skip_current)
        nav_row.addWidget(self.prev_btn)
        nav_row.addWidget(self.skip_btn)
        nav_row.addStretch(1)
        nav_row.addWidget(self.next_btn)
        cls_lay.addLayout(nav_row)

        right_lay.addWidget(cls_frame)

        # Progress detail
        self.progress_detail = QLabel("")
        self.progress_detail.setStyleSheet("color: #6b7280; font-size: 11px;")
        self.progress_detail.setWordWrap(True)
        right_lay.addWidget(self.progress_detail)

        split.addWidget(right)
        root.addWidget(split, 1)

    # -- data loading ----------------------------------------------------
    def load_project(self) -> None:
        p = self.catalog.project(self.project_id)
        self.proj_label.setText(p["name"])
        self.files = self.catalog.get_project_files_sorted(self.project_id, "ascending")
        self.catalog.get_or_create_review_session(self.project_id, p.get("rel_path", ""))
        self._restore_session_position()
        self.refresh_queue()
        self.show_current()
        self.refresh_progress()

    def _restore_session_position(self) -> None:
        row = self.catalog.db.one(
            "SELECT current_position FROM review_sessions WHERE project_id = ?",
            (self.project_id,),
        )
        if row is not None:
            self.current_position = row["current_position"]

    def refresh_queue(self) -> None:
        self.queue_list.clear()
        for idx, f in enumerate(self.files):
            item = ReviewFileItem(f, idx)
            self.queue_list.addItem(item)
        self._highlight_current()

    def _highlight_current(self) -> None:
        for i in range(self.queue_list.count()):
            item = self.queue_list.item(i)
            if isinstance(item, ReviewFileItem) and item.file_id == self._current_file_id():
                item.setSelected(True)
                self.queue_list.scrollToItem(item)
            else:
                item.setSelected(False)

    def _current_file_id(self) -> int | None:
        if 0 <= self.current_position < len(self.files):
            return self.files[self.current_position]["id"]
        return None

    def show_current(self) -> None:
        fid = self._current_file_id()
        if fid is None:
            self.file_title.setText("No more files to review.")
            self.file_meta.setText("")
            self.preview_stack.setCurrentIndex(0)
            self._set_classification_buttons_enabled(False)
            self.review_status_label.setText("Review complete.")
            self.prev_btn.setEnabled(False)
            self.next_btn.setEnabled(False)
            self.skip_btn.setEnabled(False)
            self.refresh_progress()
            return

        f = self.files[self.current_position]
        info = self.catalog.preview_file(fid)
        file_rec = info["file"]
        cls = self.catalog.get_file_classification(fid)

        self.file_title.setText(f"<b>{file_rec['name']}</b>")
        self.file_meta.setText(
            f"Extension: .{file_rec.get('ext') or 'none'}  •  "
            f"Size: {_fmt_size(file_rec.get('size', 0))}  •  "
            f"Class: {file_rec.get('klass', '-')}  •  Bucket: {file_rec.get('bucket', '-')}\n"
            f"Modified: {_fmt_time(file_rec.get('mtime'))}  •  "
            f"Path: {file_rec.get('rel_path', '')}"
        )

        # Show preview content (text preview where supported)
        self._render_preview(info)

        # Classification UI
        classification = cls.get("classification", "unverified")
        review_status = cls.get("review_status", "not_viewed")
        self.review_status_label.setText(f"Review status: {review_status.replace('_', ' ').title()}")
        self._update_classification_buttons(classification)
        self._set_classification_buttons_enabled(True)

        # Navigation state
        self.prev_btn.setEnabled(self.current_position > 0)
        has_next = self.current_position + 1 < len(self.files)
        self.next_btn.setEnabled(has_next)
        self.skip_btn.setEnabled(True)

        self._highlight_current()
        self.refresh_progress()

    def _render_preview(self, info: dict[str, Any]) -> None:
        kind = info["kind"]
        if kind in ("missing", "error"):
            self.preview_msg.setText(info.get("error") or "Unable to preview this file.")
            self.preview_stack.setCurrentIndex(0)
            return
        # Show a compact text/metadata preview in the message area for now;
        # the full FilePreviewWidget from the main window can be reused later.
        lines = [f"Kind: {kind}"]
        if info.get("size"):
            lines.append(f"Size: {_fmt_size(info['size'])}")
        if info.get("text"):
            lines.append("")
            lines.append(info["text"][:2000])
        self.preview_msg.setText("\n".join(lines))
        self.preview_msg.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.preview_stack.setCurrentIndex(0)

    # -- classification --------------------------------------------------
    def _update_classification_buttons(self, classification: str) -> None:
        active_style = (
            "QPushButton { background-color: #15803d; color: white; font-weight: 600; border-radius: 4px; }"
        )
        inactive_style = ""
        for btn, cls in (
            (self.btn_important, "important"),
            (self.btn_unimportant, "unimportant"),
            (self.btn_unverified, "unverified"),
        ):
            btn.setStyleSheet(active_style if cls == classification else inactive_style)

    def _set_classification_buttons_enabled(self, enabled: bool) -> None:
        self.btn_important.setEnabled(enabled)
        self.btn_unimportant.setEnabled(enabled)
        self.btn_unverified.setEnabled(enabled)

    def _classify(self, classification: str) -> None:
        fid = self._current_file_id()
        if fid is None:
            return
        # Mark as viewed when classifying
        self.catalog.set_file_classification(fid, classification, review_status="viewed")
        self.classificationChanged.emit(fid, classification)
        # Update local file record
        if 0 <= self.current_position < len(self.files):
            self.files[self.current_position]["classification"] = classification
            self.files[self.current_position]["review_status"] = "viewed"
        # Refresh UI and auto-advance
        item = self.queue_list.item(self.current_position)
        if isinstance(item, ReviewFileItem):
            item._refresh_appearance(classification, "viewed")
        self.show_current()

    # -- navigation ------------------------------------------------------
    def go_previous(self) -> None:
        if self.current_position > 0:
            self.current_position -= 1
            self.catalog.update_review_session(self.project_id, self.current_position)
            self.show_current()

    def go_next(self) -> None:
        if self.current_position + 1 < len(self.files):
            self.current_position += 1
            self.catalog.update_review_session(self.project_id, self.current_position)
            self.show_current()

    def skip_current(self) -> None:
        fid = self._current_file_id()
        if fid is None:
            return
        self.catalog.set_file_review_status(fid, "viewed")
        if 0 <= self.current_position < len(self.files):
            self.files[self.current_position]["review_status"] = "viewed"
        item = self.queue_list.item(self.current_position)
        if isinstance(item, ReviewFileItem):
            item._refresh_appearance(
                self.files[self.current_position].get("classification", "unverified"),
                "viewed",
            )
        self.go_next()

    def _on_queue_item_clicked(self, item: QListWidgetItem) -> None:
        if not isinstance(item, ReviewFileItem):
            return
        self.current_position = item.position
        self.catalog.update_review_session(self.project_id, self.current_position)
        # Mark as currently_viewing when selected
        self.catalog.set_file_review_status(item.file_id, "currently_viewing")
        self.show_current()

    def refresh_progress(self) -> None:
        prog = self.catalog.get_review_progress(self.project_id)
        total = prog["total"]
        viewed = prog["viewed"]
        pct = (100 * viewed / total) if total else 0
        self.progress_label.setText(f"{viewed} / {total} reviewed ({pct:.0f}%)")
        self.progress_detail.setText(
            f"Important: {prog['important']}  •  "
            f"Unimportant: {prog['unimportant']}  •  "
            f"Unverified: {prog['unverified']}  •  "
            f"Remaining: {prog['remaining']}"
        )

    def close_review(self) -> None:
        self.reviewCompleted.emit()


def run_sequential_review(catalog: Catalog, project_id: int) -> int:
    from PySide6.QtWidgets import QApplication
    import sys

    app = QApplication.instance() or QApplication(sys.argv)
    from PySide6.QtWidgets import QMainWindow

    win = QMainWindow()
    win.setWindowTitle("catlog - sequential review")
    win.resize(1200, 700)
    widget = SequentialReviewWidget(catalog, project_id)
    win.setCentralWidget(widget)
    win.show()
    return app.exec()
