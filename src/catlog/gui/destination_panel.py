"""Right panel: Destination project folder hierarchy, Create New Folder, and non-destructive organization preview/apply."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout,
    QInputDialog, QLabel, QMessageBox, QPlainTextEdit, QPushButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..catalog import Catalog
from ..reorganization import ReorganizationPlan, apply_plan, create_destination_folder, generate_plan
from .icons import browse_folder_icon, file_icon, folder_icon, folder_plus_icon

NODE_KIND_ROLE = Qt.ItemDataRole.UserRole
NODE_PATH_ROLE = Qt.ItemDataRole.UserRole + 1
NODE_LOADED_ROLE = Qt.ItemDataRole.UserRole + 2
NODE_FILE_ID_ROLE = Qt.ItemDataRole.UserRole + 3

CLS_FOLDER_ACCENTS = {
    "Important": "#22c55e",
    "Unimportant": "#f87171",
    "Unverified": "#9ca3af",
}


class DestinationPanel(QWidget):
    """Shows the destination project folder tree, proposed classification folders, and organize actions."""

    destinationChanged = Signal(str)
    fileSelected = Signal(int)
    statusMessage = Signal(str)

    def __init__(self, catalog: Catalog, parent: QWidget | None = None):
        super().__init__(parent)
        self.catalog = catalog
        self.project_id: int | None = None
        self._selected_file_id: int | None = None
        self._dest_root: Path | None = None          # root shown in tree
        self._active_dest: Path | None = None        # target folder where Important/Unimportant/Unverified sit
        self._plan: ReorganizationPlan | None = None
        self._expanded_paths: set[str] = set()
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(6)

        # Header with Choose Destination + Create New Folder (folder-plus icon)
        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        title = QLabel("<b>DESTINATION STRUCTURE</b>")
        title.setStyleSheet("font-size: 11px; letter-spacing: 0.6px; color: #9ca3af;")

        self.choose_btn = QPushButton("Choose Folder")
        self.choose_btn.setIcon(browse_folder_icon())
        self.choose_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.choose_btn.setToolTip("Select an existing destination root or project folder")
        self.choose_btn.clicked.connect(self.choose_destination_dialog)

        self.new_folder_btn = QPushButton("New Folder")
        self.new_folder_btn.setIcon(folder_plus_icon())
        self.new_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_folder_btn.setToolTip("Create a new folder inside the selected destination")
        self.new_folder_btn.clicked.connect(self.create_new_folder_dialog)

        hdr.addWidget(title)
        hdr.addStretch(1)
        hdr.addWidget(self.choose_btn)
        hdr.addWidget(self.new_folder_btn)
        root.addLayout(hdr)

        # Selected destination card
        dest_card = QFrame()
        dest_card.setFrameShape(QFrame.Shape.StyledPanel)
        dc_lay = QVBoxLayout(dest_card)
        dc_lay.setContentsMargins(8, 6, 8, 6)
        dc_lay.setSpacing(2)
        self.dest_label = QLabel("No destination selected — showing proposed structure preview.")
        self.dest_label.setWordWrap(True)
        self.dest_label.setStyleSheet("font-size: 12px;")
        self.dest_hint = QLabel("Click an existing folder below (or create one) to set it as the organization target.")
        self.dest_hint.setWordWrap(True)
        self.dest_hint.setStyleSheet("color: #9ca3af; font-size: 11px;")
        dc_lay.addWidget(self.dest_label)
        dc_lay.addWidget(self.dest_hint)
        root.addWidget(dest_card)

        # Destination tree (existing folders + proposed classification mapping)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setIndentation(16)
        self.tree.setAnimated(True)
        self.tree.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self.tree.itemExpanded.connect(self._on_item_expanded)
        self.tree.itemCollapsed.connect(self._on_item_collapsed)
        self.tree.itemClicked.connect(self._on_item_clicked)
        root.addWidget(self.tree, 1)

        # Plan summary + Preview / Apply confirmation bar
        self.summary_label = QLabel("")
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet("color: #9ca3af; font-size: 11px;")
        root.addWidget(self.summary_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.preview_plan_btn = QPushButton("Preview Plan")
        self.preview_plan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview_plan_btn.setEnabled(False)
        self.preview_plan_btn.clicked.connect(self.show_plan_preview_dialog)

        self.apply_btn = QPushButton("Organize (Copy Files)")
        self.apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.apply_btn.setEnabled(False)
        self.apply_btn.setStyleSheet(
            "QPushButton { background-color: #2563eb; color: white; font-weight: 600; padding: 5px 12px; border-radius: 4px; }"
            "QPushButton:disabled { background-color: #374151; color: #9ca3af; }"
            "QPushButton:hover:!disabled { background-color: #1d4ed8; }"
        )
        self.apply_btn.clicked.connect(self.apply_organization)

        btn_row.addWidget(self.preview_plan_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.apply_btn)
        root.addLayout(btn_row)
        self.setMinimumWidth(290)

    # -- public API ------------------------------------------------------
    def set_project(self, project_id: int | None, selected_file_id: int | None = None) -> None:
        self.project_id = project_id
        self._selected_file_id = selected_file_id
        self.refresh_view()

    def set_selected_file(self, file_id: int | None) -> None:
        self._selected_file_id = file_id
        self.refresh_view()

    def set_destination(self, folder: str | Path, as_root: bool = True) -> None:
        p = Path(folder).expanduser().resolve()
        if not p.is_dir():
            raise FileNotFoundError(f"Destination folder does not exist: {p}")
        if as_root or self._dest_root is None:
            self._dest_root = p
        self._active_dest = p
        self._expanded_paths.add(str(p))
        self.destinationChanged.emit(str(p))
        self.refresh_view()

    def active_destination(self) -> Path | None:
        return self._active_dest

    def refresh_view(self) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()

        if self._active_dest is not None:
            self.dest_label.setText(f"<b>Active Destination:</b> {self._active_dest}")
        else:
            self.dest_label.setText("<b>Active Destination:</b> <i>Not set (choose or create a folder)</i>")

        self._plan = None
        if self.project_id is not None:
            target = self._active_dest or Path("(Selected Destination)")
            self._plan = generate_plan(self.catalog, self.project_id, target, dry_run=True)

        if self._dest_root is not None and self._dest_root.is_dir():
            root_item = self._make_disk_dir_item(self._dest_root, is_root=True)
            self.tree.addTopLevelItem(root_item)
            self._populate_disk_dir(root_item, self._dest_root)
            root_item.setExpanded(True)
        elif self._plan is not None:
            # Show virtual proposed structure even before a disk folder is selected
            v_root = QTreeWidgetItem([f"{self._plan.project_name} (Proposed Output)"])
            v_root.setIcon(0, folder_icon(True, "#60a5fa"))
            v_root.setData(0, NODE_KIND_ROLE, "virtual_root")
            self.tree.addTopLevelItem(v_root)
            self._attach_proposed_subfolders(v_root, self._plan)
            v_root.setExpanded(True)

        self.tree.blockSignals(False)
        self._update_summary()

    def _update_summary(self) -> None:
        if self._plan is None:
            self.summary_label.setText("Select a project to preview classification-based organization.")
            self.preview_plan_btn.setEnabled(False)
            self.apply_btn.setEnabled(False)
            return
        st = self._plan.stats
        col_note = f"  •  {len(self._plan.collisions)} filename collision(s)" if self._plan.collisions else ""
        self.summary_label.setText(
            f"Proposed: {st.get('important', 0)} Important, {st.get('unimportant', 0)} Unimportant, "
            f"{st.get('unverified', 0)} Unverified{col_note}"
        )
        self.preview_plan_btn.setEnabled(True)
        self.apply_btn.setEnabled(self._active_dest is not None and self._plan.stats.get("total", 0) > 0)

    # -- tree building ---------------------------------------------------
    def _make_disk_dir_item(self, path: Path, is_root: bool = False) -> QTreeWidgetItem:
        is_active = self._active_dest is not None and path.resolve() == self._active_dest.resolve()
        label = f"{path.name or str(path)}  [Target]" if is_active else (path.name or str(path))
        item = QTreeWidgetItem([label])
        item.setData(0, NODE_KIND_ROLE, "disk_dir")
        item.setData(0, NODE_PATH_ROLE, str(path))
        item.setData(0, NODE_LOADED_ROLE, False)
        item.setIcon(0, folder_icon(is_active or is_root, "#fbbf24" if is_active else "#60a5fa"))
        if is_active:
            f = QFont()
            f.setBold(True)
            item.setFont(0, f)
            item.setForeground(0, QColor("#fbbf24"))
        item.setToolTip(0, str(path))
        return item

    def _populate_disk_dir(self, parent_item: QTreeWidgetItem, folder: Path) -> None:
        if parent_item.data(0, NODE_LOADED_ROLE):
            return
        if parent_item.childCount() == 1 and parent_item.child(0).data(0, NODE_KIND_ROLE) == "lazy":
            parent_item.takeChild(0)

        try:
            entries = sorted(os.scandir(folder), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
        except OSError:
            entries = []

        # If this folder is the active destination, overlay the proposed classification folders first
        is_active = self._active_dest is not None and folder.resolve() == self._active_dest.resolve()
        if is_active and self._plan is not None:
            self._attach_proposed_subfolders(parent_item, self._plan)

        reserved = {"Important", "Unimportant", "Unverified"} if (is_active and self._plan is not None) else set()
        for entry in entries:
            if entry.name.startswith("."):
                continue
            p = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                if entry.name in reserved:
                    # Still show real files already present on disk inside Important/Unimportant/Unverified?
                    # Already covered by _attach_proposed_subfolders + existing check
                    continue
                sub = self._make_disk_dir_item(p)
                parent_item.addChild(sub)
                key = str(p)
                should_open = key in self._expanded_paths or (
                    self._active_dest is not None and p in self._active_dest.parents
                )
                if should_open:
                    self._populate_disk_dir(sub, p)
                    sub.setExpanded(True)
                    sub.setIcon(0, folder_icon(True, "#fbbf24" if self._active_dest == p else "#60a5fa"))
                else:
                    try:
                        has_children = any(not c.name.startswith(".") for c in os.scandir(p))
                    except OSError:
                        has_children = False
                    if has_children:
                        lazy = QTreeWidgetItem(["Loading..."])
                        lazy.setData(0, NODE_KIND_ROLE, "lazy")
                        sub.addChild(lazy)
            elif entry.is_file(follow_symlinks=False):
                fi = QTreeWidgetItem([entry.name])
                fi.setData(0, NODE_KIND_ROLE, "disk_file")
                fi.setData(0, NODE_PATH_ROLE, str(p))
                fi.setIcon(0, file_icon(p.suffix.lstrip(".")))
                fi.setForeground(0, QColor("#9ca3af"))
                parent_item.addChild(fi)

        parent_item.setData(0, NODE_LOADED_ROLE, True)

    def _attach_proposed_subfolders(self, parent_item: QTreeWidgetItem, plan: ReorganizationPlan) -> None:
        for cls in ("important", "unimportant", "unverified"):
            folder_name = cls.capitalize()
            mappings = [m for m in plan.mappings if m.classification == cls]
            # Check if this proposed folder already exists on disk inside active_dest
            existing_count = 0
            existing_names: set[str] = set()
            if self._active_dest is not None:
                disk_sub = self._active_dest / folder_name
                if disk_sub.is_dir():
                    try:
                        existing_names = {e.name for e in os.scandir(disk_sub) if not e.name.startswith(".")}
                        existing_count = len(existing_names)
                    except OSError:
                        pass

            sub_label = f"{folder_name}/  ({len(mappings)} planned)"
            if existing_count:
                sub_label = f"{folder_name}/  ({len(mappings)} planned, {existing_count} on disk)"
            sub = QTreeWidgetItem([sub_label])
            sub.setData(0, NODE_KIND_ROLE, "proposed_dir")
            sub.setData(0, NODE_PATH_ROLE, str((self._active_dest / folder_name) if self._active_dest else folder_name))
            sub.setIcon(0, folder_icon(True, CLS_FOLDER_ACCENTS[folder_name]))
            parent_item.addChild(sub)

            has_selected = False
            for m in mappings:
                on_disk = m.dest_path.name in existing_names
                tag = " [copied]" if on_disk else (" [collision]" if m.collision else " [planned]")
                fi = QTreeWidgetItem([f"{m.dest_path.name}{tag}"])
                fi.setData(0, NODE_KIND_ROLE, "planned_file")
                fi.setData(0, NODE_FILE_ID_ROLE, m.file_id)
                fi.setIcon(0, file_icon(m.source_path.suffix.lstrip(".")))
                fi.setToolTip(0, f"Source: {m.rel_path}\nDestination: {m.dest_path}")
                if self._selected_file_id == m.file_id:
                    has_selected = True
                    font = QFont()
                    font.setBold(True)
                    fi.setFont(0, font)
                    fi.setForeground(0, QColor("#fbbf24"))
                elif m.collision:
                    fi.setForeground(0, QColor("#f59e0b"))
                elif on_disk:
                    fi.setForeground(0, QColor("#22c55e"))
                sub.addChild(fi)

            if mappings or has_selected:
                sub.setExpanded(True)

    # -- tree events -----------------------------------------------------
    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        if item.data(0, NODE_KIND_ROLE) != "disk_dir":
            return
        p = Path(item.data(0, NODE_PATH_ROLE))
        self._expanded_paths.add(str(p))
        is_active = self._active_dest is not None and p.resolve() == self._active_dest.resolve()
        item.setIcon(0, folder_icon(True, "#fbbf24" if is_active else "#60a5fa"))
        if not item.data(0, NODE_LOADED_ROLE):
            self.tree.blockSignals(True)
            self._populate_disk_dir(item, p)
            self.tree.blockSignals(False)

    def _on_item_collapsed(self, item: QTreeWidgetItem) -> None:
        if item.data(0, NODE_KIND_ROLE) != "disk_dir":
            return
        p = Path(item.data(0, NODE_PATH_ROLE))
        self._expanded_paths.discard(str(p))
        is_active = self._active_dest is not None and p.resolve() == self._active_dest.resolve()
        item.setIcon(0, folder_icon(False, "#fbbf24" if is_active else "#60a5fa"))

    def _on_item_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        kind = item.data(0, NODE_KIND_ROLE)
        if kind == "disk_dir":
            chosen = Path(item.data(0, NODE_PATH_ROLE))
            if chosen.is_dir():
                self.set_destination(chosen, as_root=False)
                self.statusMessage.emit(f"Destination set to {chosen}")
        elif kind == "planned_file":
            fid = item.data(0, NODE_FILE_ID_ROLE)
            if fid is not None:
                self.fileSelected.emit(int(fid))

    # -- dialogs & actions -----------------------------------------------
    def choose_destination_dialog(self) -> None:
        start = str(self._active_dest or self._dest_root or Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Select Destination Project Folder", start)
        if chosen:
            self.set_destination(chosen, as_root=True)
            self.statusMessage.emit(f"Destination root set to {chosen}")

    def _parent_for_new_folder(self) -> Path | None:
        items = self.tree.selectedItems()
        if items:
            item = items[0]
            kind = item.data(0, NODE_KIND_ROLE)
            raw = item.data(0, NODE_PATH_ROLE)
            if kind == "disk_dir" and raw and Path(raw).is_dir():
                return Path(raw)
        if self._active_dest is not None and self._active_dest.is_dir():
            return self._active_dest
        if self._dest_root is not None and self._dest_root.is_dir():
            return self._dest_root
        return None

    def create_new_folder_dialog(self) -> Path | None:
        parent = self._parent_for_new_folder()
        if parent is None:
            start = str(Path.home())
            chosen = QFileDialog.getExistingDirectory(self, "Select Parent Directory for New Folder", start)
            if not chosen:
                return None
            parent = Path(chosen).resolve()
            self.set_destination(parent, as_root=True)

        name, ok = QInputDialog.getText(
            self,
            "Create New Folder",
            f"Create folder inside:\n{parent}\n\nNew folder name:",
        )
        if not ok or not name.strip():
            return None
        return self.create_folder_in(parent, name)

    def create_folder_in(self, parent: Path, folder_name: str) -> Path | None:
        try:
            created = create_destination_folder(parent, folder_name)
        except (ValueError, FileExistsError, FileNotFoundError, OSError) as exc:
            QMessageBox.warning(self, "Cannot create folder", str(exc))
            return None
        self._expanded_paths.add(str(parent))
        self.set_destination(created, as_root=(self._dest_root is None))
        self.statusMessage.emit(f"Created destination folder: {created.name}")
        return created

    def show_plan_preview_dialog(self) -> None:
        if self._plan is None:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Organization Preview: {self._plan.project_name}")
        dlg.resize(680, 440)
        lay = QVBoxLayout(dlg)
        txt = QPlainTextEdit()
        txt.setReadOnly(True)
        txt.setPlainText(self._plan.preview_text())
        lay.addWidget(txt, 1)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btns.rejected.connect(dlg.reject)
        btns.accepted.connect(dlg.accept)
        lay.addWidget(btns)
        dlg.exec()

    def apply_organization(self) -> dict[str, Any] | None:
        if self._plan is None or self._active_dest is None:
            return None
        # Regenerate fresh plan targeting active_dest
        plan = generate_plan(self.catalog, self.project_id, self._active_dest, dry_run=False)
        ans = QMessageBox.question(
            self,
            "Apply Organization?",
            f"Copy {plan.stats['total']} classified file(s) from '{plan.project_name}' into:\n"
            f"{self._active_dest}\n"
            "(Subfolders: Important/, Unimportant/, Unverified/)\n\n"
            "Original files will remain untouched.",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return None
        res = apply_plan(plan, confirm=True)
        self.refresh_view()
        msg = f"Organized files: {res['applied']} copied, {res['skipped']} skipped."
        self.statusMessage.emit(msg)
        if res.get("errors"):
            QMessageBox.information(self, "Organization Summary", msg + "\n\n" + "\n".join(res["errors"][:10]))
        return res
