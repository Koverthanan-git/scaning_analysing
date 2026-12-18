"""Main review window: Top Storage Browser + 3-pane Explorer / Preview / Destination workspace."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QApplication, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
    QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from ..catalog import Catalog
from .destination_panel import DestinationPanel
from .explorer_panel import ExplorerPanel
from .preview_widget import FilePreviewWidget
from .storage_browser import StorageBrowserBar
from .treemap_widget import TreemapWidget


class MainWindow(QMainWindow):
    """Unified file-management workspace for browsing storage, inspecting projects, and organizing outputs."""

    def __init__(self, catalog: Catalog):
        super().__init__()
        self.catalog = catalog
        self.current_id: int | None = None
        self.current_file_id: int | None = None
        self._sorted_files: list[dict[str, Any]] = []
        self._current_pos: int = 0
        self.setWindowTitle("catlog - explorer review")
        self.resize(1440, 860)
        self._build_ui()
        self._load_initial_project()

    # -- layout ----------------------------------------------------------
    def _build_ui(self) -> None:
        # Top section: Archive and Storage Browser (no batch or sequence controls)
        self.browser = StorageBrowserBar(self.catalog, self)
        self.browser.projectSelected.connect(self.load_project)
        self.browser.standaloneFileSelected.connect(self._on_standalone_file)
        self.browser.archiveFileInspected.connect(self._on_archive_file)
        self.browser.catalogUpdated.connect(self._on_catalog_updated)
        self.browser.statusMessage.connect(lambda m: self.statusBar().showMessage(m, 4000))

        # Left panel: Explorer tree + Metadata inspector below
        self.explorer = ExplorerPanel(self.catalog, self)
        self.explorer.fileSelected.connect(self._on_explorer_file_selected)
        self.explorer.directorySelected.connect(self._on_explorer_dir_selected)

        # Center panel: File preview + Classification + Implicit auto-next
        self.preview = FilePreviewWidget(self.catalog, self)
        self.preview.classificationRequested.connect(self._classify_and_advance)
        self.preview.markViewedRequested.connect(self._mark_viewed_and_advance)
        self.preview.previousFileRequested.connect(self.go_previous_file)
        self.preview.statusMessage.connect(lambda m: self.statusBar().showMessage(m, 4000))

        # Right panel: Destination Project Structure (primary) + Disk Treemaps (secondary)
        self.destination = DestinationPanel(self.catalog, self)
        self.destination.destinationChanged.connect(lambda _p: self.refresh_progress())
        self.destination.fileSelected.connect(self.on_project_map_click)
        self.destination.statusMessage.connect(lambda m: self.statusBar().showMessage(m, 4000))

        self.project_map = TreemapWidget()
        self.project_map.itemClicked.connect(self.on_project_map_click)
        self.archive_map = TreemapWidget()
        self.archive_map.itemClicked.connect(self.on_archive_map_click)

        map_split = QSplitter(Qt.Orientation.Vertical)
        map_split.addWidget(self.project_map)
        map_split.addWidget(self.archive_map)
        map_split.setSizes([320, 260])

        self.right_tabs = QTabWidget()
        self.right_tabs.addTab(self.destination, "Proposed Structure")
        self.right_tabs.addTab(map_split, "Disk Map")
        self.right_tabs.setMinimumWidth(300)

        # Resizable 3-pane workspace
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.addWidget(self.explorer)
        self.main_splitter.addWidget(self.preview)
        self.main_splitter.addWidget(self.right_tabs)
        self.main_splitter.setStretchFactor(0, 2)
        self.main_splitter.setStretchFactor(1, 3)
        self.main_splitter.setStretchFactor(2, 2)
        self.main_splitter.setSizes([330, 640, 420])

        self.progress_label = QLabel("Ready — browse a directory or pick a project to begin.")
        self.progress_label.setStyleSheet("color: #9ca3af; font-size: 12px; padding: 2px 4px;")

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(6, 6, 6, 4)
        lay.setSpacing(6)
        lay.addWidget(self.browser)
        lay.addWidget(self.main_splitter, 1)
        lay.addWidget(self.progress_label)
        self.setCentralWidget(central)

    # -- keyboard shortcuts ----------------------------------------------
    def keyPressEvent(self, event: QKeyEvent) -> None:   # noqa: N802
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QPlainTextEdit)):
            super().keyPressEvent(event)
            return
        key = event.key()
        if self.current_file_id is not None:
            if key == Qt.Key.Key_1:
                self._classify_and_advance(self.current_file_id, "important")
                return
            if key == Qt.Key.Key_2:
                self._classify_and_advance(self.current_file_id, "unimportant")
                return
            if key == Qt.Key.Key_3:
                self._classify_and_advance(self.current_file_id, "unverified")
                return
            if key == Qt.Key.Key_N:
                self._mark_viewed_and_advance(self.current_file_id)
                return
            if key == Qt.Key.Key_Space and sys.platform == "darwin":
                self.preview.quick_look_current()
                return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:       # noqa: N802
        self.preview.cleanup()
        super().closeEvent(event)

    # -- project loading & implicit sequential queue ---------------------
    def _load_initial_project(self) -> None:
        self.archive_map.set_items(self.catalog.archive_map_items())
        pid = self.browser.current_project_id()
        if pid is not None:
            self.load_project(pid)
        else:
            self.explorer.clear()
            self.preview.clear("Browse a folder, disk volume, archive, or file above to begin.")
            self.destination.set_project(None)
            self.refresh_progress()

    def load_project(self, project_id: int) -> None:
        self.current_id = project_id
        proj = self.catalog.project(project_id)
        self._sorted_files = self.catalog.get_project_files_sorted(project_id, "ascending")
        self.catalog.get_or_create_review_session(project_id, proj.get("rel_path", ""))

        self.explorer.load_project(project_id)
        self.project_map.set_items(self.catalog.project_map_items(project_id))
        self.archive_map.set_selected_key(project_id)

        start_pos = self._initial_review_position(project_id)
        if 0 <= start_pos < len(self._sorted_files):
            self._show_file_at_pos(start_pos, mark_currently_viewing=True)
        else:
            self.current_file_id = None
            self.preview.clear("This project has no files.")
            self.destination.set_project(project_id, None)

        self.refresh_progress()

    def _initial_review_position(self, project_id: int) -> int:
        if not self._sorted_files:
            return -1
        row = self.catalog.db.one(
            "SELECT current_position FROM review_sessions WHERE project_id = ?",
            (project_id,),
        )
        saved_pos = int(row["current_position"]) if row is not None else 0
        if 0 <= saved_pos < len(self._sorted_files):
            if self._sorted_files[saved_pos].get("review_status") != "viewed":
                return saved_pos
        for idx, f in enumerate(self._sorted_files):
            if f.get("review_status") != "viewed":
                return idx
        return 0

    def _pos_of_file(self, file_id: int) -> int:
        for idx, f in enumerate(self._sorted_files):
            if f["id"] == file_id:
                return idx
        return -1

    def _show_file_at_pos(self, pos: int, mark_currently_viewing: bool = False) -> None:
        if not (0 <= pos < len(self._sorted_files)):
            return
        self._current_pos = pos
        f = self._sorted_files[pos]
        fid = f["id"]
        self.current_file_id = fid

        # Only promote not_viewed -> currently_viewing; never overwrite viewed or auto-mark viewed
        if mark_currently_viewing and f.get("review_status") == "not_viewed":
            self.catalog.set_file_review_status(fid, "currently_viewing")
            f["review_status"] = "currently_viewing"
            self.explorer.update_file_state(fid, f.get("classification", "unverified"), "currently_viewing")

        if self.current_id is not None:
            self.catalog.update_review_session(self.current_id, pos)

        self.explorer.highlight_file(fid, emit_signal=False)
        self.project_map.set_selected_key(fid)
        self.preview.show_file(fid, can_go_prev=(pos > 0))
        self.destination.set_project(self.current_id, selected_file_id=fid)
        self.refresh_progress()

    # -- explorer & map interaction --------------------------------------
    def _on_explorer_file_selected(self, file_id: int) -> None:
        """Load manually clicked file in center inspection without marking it reviewed/viewed."""
        pos = self._pos_of_file(file_id)
        if pos >= 0:
            self._current_pos = pos
        self.current_file_id = file_id
        self.project_map.set_selected_key(file_id)
        self.preview.show_file(file_id, can_go_prev=(self._current_pos > 0))
        self.destination.set_project(self.current_id, selected_file_id=file_id)

    def _on_explorer_dir_selected(self, _project_id: int, _rel_dir: str) -> None:
        """Directory selection updates metadata panel (already handled by ExplorerPanel)."""
        pass

    def _on_standalone_file(self, path: Path) -> None:
        self.current_file_id = None
        self.preview.show_standalone_file(path)

    def _on_archive_file(self, path: Path, _info: dict[str, Any]) -> None:
        self.current_file_id = None
        self.preview.show_standalone_file(path)

    def _on_catalog_updated(self) -> None:
        self.archive_map.set_items(self.catalog.archive_map_items())
        self.refresh_progress()

    def on_project_map_click(self, file_id: int) -> None:
        pos = self._pos_of_file(file_id)
        if pos >= 0:
            self._show_file_at_pos(pos, mark_currently_viewing=False)

    def on_archive_map_click(self, project_id: int) -> None:
        self.browser.select_project(project_id)
        self.load_project(project_id)

    # -- classification & implicit sequential advancement ----------------
    def _classify_and_advance(self, file_id: int, classification: str) -> None:
        cur = self.catalog.get_file_classification(file_id)
        reset_override = False
        if cur.get("dest_overridden") and cur.get("classification") != classification:
            target_dir = f"{classification.capitalize()}/{cur['name']}"
            box = QMessageBox(self)
            box.setWindowTitle("Destination Manually Customized")
            box.setText(
                f"'{cur['name']}' currently has a custom proposed destination:\n"
                f"  {cur['proposed_path']}\n\n"
                f"Move it to '{target_dir}' for the '{classification.title()}' classification, "
                "or keep the custom proposed destination?"
            )
            btn_move = box.addButton(f"Move to {classification.capitalize()}/", QMessageBox.ButtonRole.AcceptRole)
            btn_keep = box.addButton("Keep Custom Folder", QMessageBox.ButtonRole.RejectRole)
            btn_cancel = box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            clicked = box.clickedButton()
            if clicked is btn_cancel:
                return
            reset_override = clicked is btn_move
            if reset_override:
                self.destination._push_undo()

        updated = self.catalog.set_file_classification(
            file_id, classification, review_status="viewed", reset_override=reset_override
        )
        pos = self._pos_of_file(file_id)
        if pos >= 0:
            self._sorted_files[pos]["classification"] = classification
            self._sorted_files[pos]["review_status"] = "viewed"
            self._sorted_files[pos]["proposed_rel_path"] = updated["proposed_path"]
            self._sorted_files[pos]["dest_overridden"] = updated["dest_overridden"]
        self.explorer.update_file_state(file_id, classification, "viewed")
        self.destination.refresh_view()
        self._advance_after_review(pos)

    def _mark_viewed_and_advance(self, file_id: int) -> None:
        self.catalog.set_file_review_status(file_id, "viewed")
        pos = self._pos_of_file(file_id)
        if pos >= 0:
            self._sorted_files[pos]["review_status"] = "viewed"
            cls = self._sorted_files[pos].get("classification", "unverified")
            self.explorer.update_file_state(file_id, cls, "viewed")
        self._advance_after_review(pos)

    def _advance_after_review(self, from_pos: int) -> None:
        """Advance automatically to the next eligible unviewed file in deterministic ascending order."""
        next_pos = self._find_next_unviewed(from_pos)
        if next_pos is not None:
            self._show_file_at_pos(next_pos, mark_currently_viewing=True)
        else:
            # All files viewed: refresh current file's badges & destination view
            if self.current_file_id is not None:
                self.preview.show_file(self.current_file_id, can_go_prev=(self._current_pos > 0))
            self.destination.set_project(self.current_id, selected_file_id=self.current_file_id)
            self.refresh_progress()
            self.statusBar().showMessage("All files in this project have been reviewed!", 5000)

    def _find_next_unviewed(self, from_pos: int) -> int | None:
        n = len(self._sorted_files)
        if n == 0:
            return None
        start = max(0, from_pos + 1)
        for idx in range(start, n):
            if self._sorted_files[idx].get("review_status") != "viewed":
                return idx
        for idx in range(0, min(start, n)):
            if self._sorted_files[idx].get("review_status") != "viewed":
                return idx
        return None

    def go_previous_file(self) -> None:
        if self._current_pos > 0:
            self._show_file_at_pos(self._current_pos - 1, mark_currently_viewing=False)

    def refresh_progress(self) -> None:
        self.browser._update_project_summary()
        if self.current_id is None:
            self.progress_label.setText("Browse storage or select a project to begin reviewing files.")
            return
        prog = self.catalog.get_review_progress(self.current_id)
        dest = self.destination.active_destination()
        dest_txt = f"Destination: {dest}" if dest else "Destination: not selected"
        self.progress_label.setText(
            f"Reviewed {prog['viewed']} / {prog['total']} files  •  "
            f"Important: {prog['important']}  •  Unimportant: {prog['unimportant']}  •  "
            f"Unverified: {prog['unverified']}  •  {dest_txt}"
        )


def run(catalog: Catalog) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    win = MainWindow(catalog)
    win.show()
    return app.exec()
