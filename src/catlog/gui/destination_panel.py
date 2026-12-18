"""Right panel: Editable proposed project structure (virtual until confirmed) + plan preview & apply."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout,
    QInputDialog, QLabel, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..catalog import Catalog
from ..reorganization import ReorganizationPlan, apply_plan, generate_plan
from .icons import browse_folder_icon, file_icon, folder_icon, folder_plus_icon

NODE_KIND_ROLE = Qt.ItemDataRole.UserRole          # "dir" | "file"
NODE_REL_ROLE = Qt.ItemDataRole.UserRole + 1       # rel folder path ("" for root) or file proposed_path
NODE_FILE_ID_ROLE = Qt.ItemDataRole.UserRole + 2   # int file_id for files


class ProposedTreeWidget(QTreeWidget):
    """Editable proposed tree supporting drag-and-drop relocation onto folders."""

    itemDropped = Signal(str, object, str)  # (kind: "file"|"dir", file_id_or_rel, target_folder_rel)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setIndentation(16)
        self.setAnimated(True)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)

    def dropEvent(self, event) -> None:          # noqa: N802
        dragged = self.currentItem()
        if dragged is None:
            event.ignore()
            return
        kind = dragged.data(0, NODE_KIND_ROLE)
        if kind not in ("file", "dir"):
            event.ignore()
            return

        target_item = self.itemAt(event.position().toPoint())
        if target_item is None:
            target_rel = ""
        elif target_item.data(0, NODE_KIND_ROLE) == "dir":
            target_rel = str(target_item.data(0, NODE_REL_ROLE) or "")
        else:
            parent = target_item.parent()
            target_rel = str(parent.data(0, NODE_REL_ROLE) or "") if parent is not None else ""

        payload = dragged.data(0, NODE_FILE_ID_ROLE) if kind == "file" else dragged.data(0, NODE_REL_ROLE)
        event.ignore()
        if payload is not None:
            self.itemDropped.emit(kind, payload, target_rel)


class DestinationPanel(QWidget):
    """Right-side editable proposed project hierarchy and organization preview/apply workspace."""

    destinationChanged = Signal(str)
    fileSelected = Signal(int)
    statusMessage = Signal(str)

    def __init__(self, catalog: Catalog, parent: QWidget | None = None):
        super().__init__(parent)
        self.catalog = catalog
        self.project_id: int | None = None
        self._selected_file_id: int | None = None
        self._selected_folder_rel: str = ""
        self._dest_root: Path | None = None
        self._struct: dict[str, Any] | None = None
        self._plan: ReorganizationPlan | None = None
        self._expanded_by_project: dict[int, set[str]] = {}
        self._undo_by_project: dict[int, list[dict[str, Any]]] = {}
        self._dir_items: dict[str, QTreeWidgetItem] = {}
        self._file_items: dict[int, QTreeWidgetItem] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(6)

        # Header row: title + Output root picker + Create New Folder (folder-plus icon)
        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        title = QLabel("<b>PROPOSED STRUCTURE</b>")
        title.setStyleSheet("font-size: 11px; letter-spacing: 0.6px; color: #9ca3af;")

        self.choose_btn = QPushButton("Output Folder")
        self.choose_btn.setIcon(browse_folder_icon())
        self.choose_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.choose_btn.setToolTip("Select the target folder where files will be copied when applied")
        self.choose_btn.clicked.connect(self.choose_destination_dialog)

        self.new_folder_btn = QPushButton("New Folder")
        self.new_folder_btn.setIcon(folder_plus_icon())
        self.new_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_folder_btn.setToolTip("Create a proposed folder inside the selected folder")
        self.new_folder_btn.clicked.connect(self.create_new_folder_dialog)

        hdr.addWidget(title)
        hdr.addStretch(1)
        hdr.addWidget(self.choose_btn)
        hdr.addWidget(self.new_folder_btn)
        root.addLayout(hdr)

        # Edit toolbar: Rename folder, Move file/dir, Undo
        edit_row = QHBoxLayout()
        edit_row.setSpacing(4)
        self.rename_btn = QPushButton("Rename Folder")
        self.move_btn = QPushButton("Move To...")
        self.undo_btn = QPushButton("Undo")
        for b in (self.rename_btn, self.move_btn, self.undo_btn):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setEnabled(False)
            edit_row.addWidget(b)
        self.rename_btn.clicked.connect(self.rename_selected_folder_dialog)
        self.move_btn.clicked.connect(self.move_selected_dialog)
        self.undo_btn.clicked.connect(self.undo_last_change)
        edit_row.addStretch(1)
        root.addLayout(edit_row)

        # Active target folder card (displays target destination + selected folder path)
        dest_card = QFrame()
        dest_card.setFrameShape(QFrame.Shape.StyledPanel)
        dc_lay = QVBoxLayout(dest_card)
        dc_lay.setContentsMargins(8, 6, 8, 6)
        dc_lay.setSpacing(2)
        self.dest_label = QLabel("<b>Output Root:</b> <i>Not set (previewing proposed layout)</i>")
        self.dest_label.setWordWrap(True)
        self.dest_label.setStyleSheet("font-size: 12px;")
        self.dest_hint = QLabel("Drag files or folders to reorganize, or use New Folder / Rename / Move To.")
        self.dest_hint.setWordWrap(True)
        self.dest_hint.setStyleSheet("color: #9ca3af; font-size: 11px;")
        dc_lay.addWidget(self.dest_label)
        dc_lay.addWidget(self.dest_hint)
        root.addWidget(dest_card)

        # Editable Proposed Structure Tree
        self.tree = ProposedTreeWidget(self)
        self.tree.itemExpanded.connect(self._on_item_expanded)
        self.tree.itemCollapsed.connect(self._on_item_collapsed)
        self.tree.itemClicked.connect(self._on_item_clicked)
        self.tree.itemDropped.connect(self._on_item_dropped)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_context_menu)
        root.addWidget(self.tree, 1)

        # Summary + Preview / Apply bar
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

        self.apply_btn = QPushButton("Apply Organization")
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
        self.setMinimumWidth(300)

    # -- public API ------------------------------------------------------
    def set_project(self, project_id: int | None, selected_file_id: int | None = None) -> None:
        switching = self.project_id != project_id
        self.project_id = project_id
        self._selected_file_id = selected_file_id
        if switching:
            self._selected_folder_rel = ""
            if project_id is not None:
                saved_dest = self.catalog.get_destination_root(project_id)
                self._dest_root = Path(saved_dest) if saved_dest else None
                self._expanded_by_project.setdefault(project_id, {""})
            else:
                self._dest_root = None
        self.refresh_view()

    def set_selected_file(self, file_id: int | None) -> None:
        self._selected_file_id = file_id
        self.refresh_view()

    def set_destination(self, folder: str | Path, as_root: bool = True) -> None:
        p = Path(folder).expanduser().resolve()
        if not p.is_dir():
            raise FileNotFoundError(f"Destination folder does not exist: {p}")
        self._dest_root = p
        if self.project_id is not None:
            self.catalog.set_destination_root(self.project_id, str(p))
        self.destinationChanged.emit(str(p))
        self.refresh_view()

    def active_destination(self) -> Path | None:
        return self._dest_root

    def _push_undo(self) -> None:
        if self.project_id is None:
            return
        stack = self._undo_by_project.setdefault(self.project_id, [])
        stack.append(self.catalog.snapshot_proposed_state(self.project_id))
        if len(stack) > 40:
            stack.pop(0)

    def can_undo(self) -> bool:
        return self.project_id is not None and bool(self._undo_by_project.get(self.project_id))

    def undo_last_change(self) -> bool:
        if not self.can_undo():
            return False
        assert self.project_id is not None
        snap = self._undo_by_project[self.project_id].pop()
        self.catalog.restore_proposed_state(self.project_id, snap)
        self.refresh_view()
        self.statusMessage.emit("Reverted last proposed structure change.")
        return True

    def refresh_view(self) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()
        self._dir_items.clear()
        self._file_items.clear()

        if self._dest_root is not None:
            self.dest_label.setText(f"<b>Output Root:</b> {self._dest_root}")
        else:
            self.dest_label.setText("<b>Output Root:</b> <i>Not chosen yet (previewing relative structure)</i>")

        if self.project_id is None:
            self._struct = None
            self._plan = None
            self.tree.blockSignals(False)
            self._update_controls()
            return

        self._struct = self.catalog.get_proposed_structure(self.project_id)
        preview_target = self._dest_root or Path(f"({self._struct['project_name']}_organized)")
        self._plan = generate_plan(self.catalog, self.project_id, preview_target, dry_run=True)

        expanded = self._expanded_by_project.setdefault(self.project_id, {""})
        root_item = QTreeWidgetItem([f"{self._struct['project_name']}/"])
        root_item.setData(0, NODE_KIND_ROLE, "dir")
        root_item.setData(0, NODE_REL_ROLE, "")
        root_item.setIcon(0, folder_icon(True, "#60a5fa"))
        self.tree.addTopLevelItem(root_item)
        self._dir_items[""] = root_item

        # Build directory tree nodes
        created_set = set(self._struct["created_folders"])
        renamed_map = {new: orig for orig, new in self._struct["renamed_folders"]}
        for folder_rel in self._struct["folders"]:
            parts = folder_rel.split("/")
            parent_rel = "/".join(parts[:-1])
            parent_item = self._dir_items.get(parent_rel, root_item)
            name = parts[-1]
            suffix = ""
            color_hex = "#60a5fa"
            if folder_rel in renamed_map:
                suffix = f"  [renamed from {renamed_map[folder_rel]}]"
                color_hex = "#fbbf24"
            elif folder_rel in created_set:
                suffix = "  [new]"
                color_hex = "#22c55e"
            item = QTreeWidgetItem([f"{name}{suffix}"])
            item.setData(0, NODE_KIND_ROLE, "dir")
            item.setData(0, NODE_REL_ROLE, folder_rel)
            is_open = folder_rel in expanded
            item.setIcon(0, folder_icon(is_open, color_hex))
            item.setToolTip(0, f"Proposed folder: {folder_rel}")
            parent_item.addChild(item)
            self._dir_items[folder_rel] = item

        # Attach files under their proposed folders
        for f in self._struct["files"]:
            parent_item = self._dir_items.get(f["proposed_dir"], root_item)
            tag = ""
            if f["conflict"]:
                tag = "  [conflict]"
            elif f["dest_overridden"]:
                tag = "  [custom]"
            item = QTreeWidgetItem([f"{f['proposed_name']}{tag}"])
            item.setData(0, NODE_KIND_ROLE, "file")
            item.setData(0, NODE_REL_ROLE, f["proposed_path"])
            item.setData(0, NODE_FILE_ID_ROLE, f["id"])
            item.setIcon(0, file_icon(f.get("ext", "")))
            item.setToolTip(0, f"Original: {f['rel_path']}\nProposed: {f['proposed_path']}")
            if self._selected_file_id == f["id"]:
                font = QFont()
                font.setBold(True)
                item.setFont(0, font)
                item.setForeground(0, QColor("#fbbf24"))
            elif f["conflict"]:
                item.setForeground(0, QColor("#f59e0b"))
            elif f["dest_overridden"]:
                item.setForeground(0, QColor("#93c5fd"))
            parent_item.addChild(item)
            self._file_items[f["id"]] = item

        # Restore expanded folders & auto-expand folders containing the active selected file
        root_item.setExpanded(True)
        for folder_rel, d_item in self._dir_items.items():
            if folder_rel and folder_rel in expanded:
                d_item.setExpanded(True)

        if self._selected_file_id in self._file_items:
            fi = self._file_items[self._selected_file_id]
            anc = fi.parent()
            while anc is not None:
                anc.setExpanded(True)
                if anc.data(0, NODE_KIND_ROLE) == "dir":
                    rel = anc.data(0, NODE_REL_ROLE)
                    if rel is not None:
                        expanded.add(str(rel))
                anc = anc.parent()
            fi.setSelected(True)
            self.tree.scrollToItem(fi)
        elif self._selected_folder_rel in self._dir_items:
            self._dir_items[self._selected_folder_rel].setSelected(True)

        self.tree.blockSignals(False)
        self._update_controls()

    def _update_controls(self) -> None:
        has_proj = self.project_id is not None and self._struct is not None
        self.new_folder_btn.setEnabled(has_proj)
        self.undo_btn.setEnabled(self.can_undo())

        sel = self.tree.selectedItems()
        sel_kind = sel[0].data(0, NODE_KIND_ROLE) if sel else None
        sel_rel = sel[0].data(0, NODE_REL_ROLE) if sel else None
        self.rename_btn.setEnabled(has_proj and sel_kind == "dir" and bool(sel_rel))
        self.move_btn.setEnabled(has_proj and (sel_kind == "file" or (sel_kind == "dir" and bool(sel_rel))))

        if not has_proj or self._plan is None:
            self.summary_label.setText("Select a project to inspect and customize its proposed structure.")
            self.preview_plan_btn.setEnabled(False)
            self.apply_btn.setEnabled(False)
            return

        n_files = len(self._struct["files"])
        n_folders = len(self._struct["folders"])
        n_conflicts = len(self._struct["conflicts"])
        parts = [f"{n_files} file(s)", f"{n_folders} proposed folder(s)"]
        if self._struct["created_folders"]:
            parts.append(f"{len(self._struct['created_folders'])} new")
        if self._struct["renamed_folders"]:
            parts.append(f"{len(self._struct['renamed_folders'])} renamed")
        if n_conflicts:
            parts.append(f"{n_conflicts} conflict(s)")
        self.summary_label.setText("  •  ".join(parts))
        self.preview_plan_btn.setEnabled(True)
        self.apply_btn.setEnabled(n_files > 0)

    # -- tree events -----------------------------------------------------
    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        if item.data(0, NODE_KIND_ROLE) == "dir" and self.project_id is not None:
            rel = str(item.data(0, NODE_REL_ROLE) or "")
            self._expanded_by_project.setdefault(self.project_id, {""}).add(rel)

    def _on_item_collapsed(self, item: QTreeWidgetItem) -> None:
        if item.data(0, NODE_KIND_ROLE) == "dir" and self.project_id is not None:
            rel = str(item.data(0, NODE_REL_ROLE) or "")
            self._expanded_by_project.setdefault(self.project_id, {""}).discard(rel)

    def _on_item_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        kind = item.data(0, NODE_KIND_ROLE)
        if kind == "dir":
            self._selected_folder_rel = str(item.data(0, NODE_REL_ROLE) or "")
        elif kind == "file":
            fid = item.data(0, NODE_FILE_ID_ROLE)
            if fid is not None:
                self._selected_file_id = int(fid)
                parent = item.parent()
                self._selected_folder_rel = str(parent.data(0, NODE_REL_ROLE) or "") if parent else ""
                self.fileSelected.emit(int(fid))
        self._update_controls()

    def _on_item_dropped(self, kind: str, payload: Any, target_folder_rel: str) -> None:
        if kind == "file":
            self.move_file_to_folder(int(payload), target_folder_rel)
        elif kind == "dir":
            self.move_directory_to_folder(str(payload), target_folder_rel)

    # -- editable proposed-structure actions (purely virtual) ------------
    def _target_parent_folder(self) -> str:
        items = self.tree.selectedItems()
        if items:
            item = items[0]
            kind = item.data(0, NODE_KIND_ROLE)
            if kind == "dir":
                return str(item.data(0, NODE_REL_ROLE) or "")
            parent = item.parent()
            if parent is not None and parent.data(0, NODE_KIND_ROLE) == "dir":
                return str(parent.data(0, NODE_REL_ROLE) or "")
        return self._selected_folder_rel

    def create_new_folder_dialog(self) -> str | None:
        if self.project_id is None:
            return None
        parent_rel = self._target_parent_folder()
        display_parent = f"{self._struct['project_name']}/{parent_rel}" if parent_rel else self._struct["project_name"]
        name, ok = QInputDialog.getText(
            self,
            "Create Proposed Folder",
            f"Create proposed folder inside:\n{display_parent}\n\nNew folder name:",
        )
        if not ok or not name.strip():
            return None
        return self.create_folder(parent_rel, name)

    def create_folder(self, parent_rel: str, folder_name: str) -> str | None:
        if self.project_id is None:
            return None
        self._push_undo()
        try:
            new_rel = self.catalog.create_proposed_folder(self.project_id, parent_rel, folder_name)
        except (ValueError, FileExistsError) as exc:
            self._undo_by_project[self.project_id].pop()
            QMessageBox.warning(self, "Cannot create folder", str(exc))
            return None
        self._expanded_by_project.setdefault(self.project_id, {""}).add(parent_rel)
        self._expanded_by_project[self.project_id].add(new_rel)
        self._selected_folder_rel = new_rel
        self.refresh_view()
        self.statusMessage.emit(f"Created proposed folder: {new_rel}/")
        return new_rel

    def rename_selected_folder_dialog(self) -> str | None:
        if self.project_id is None:
            return None
        items = self.tree.selectedItems()
        folder_rel = ""
        if items and items[0].data(0, NODE_KIND_ROLE) == "dir":
            folder_rel = str(items[0].data(0, NODE_REL_ROLE) or "")
        if not folder_rel:
            QMessageBox.information(self, "Select a folder", "Select a subfolder in the proposed structure to rename.")
            return None
        current_name = folder_rel.rsplit("/", 1)[-1]
        new_name, ok = QInputDialog.getText(
            self,
            "Rename Proposed Folder",
            f"Rename proposed folder '{folder_rel}' to:",
            text=current_name,
        )
        if not ok or not new_name.strip():
            return None
        return self.rename_folder(folder_rel, new_name)

    def rename_folder(self, folder_rel: str, new_name: str) -> str | None:
        if self.project_id is None:
            return None
        self._push_undo()
        try:
            new_rel = self.catalog.rename_proposed_folder(self.project_id, folder_rel, new_name)
        except (ValueError, FileExistsError, KeyError) as exc:
            self._undo_by_project[self.project_id].pop()
            QMessageBox.warning(self, "Cannot rename folder", str(exc))
            return None
        self._selected_folder_rel = new_rel
        self._expanded_by_project.setdefault(self.project_id, {""}).add(new_rel)
        self.refresh_view()
        self.statusMessage.emit(f"Renamed proposed folder to {new_rel}/")
        return new_rel

    def move_selected_dialog(self) -> None:
        if self.project_id is None or self._struct is None:
            return
        items = self.tree.selectedItems()
        if not items:
            return
        item = items[0]
        kind = item.data(0, NODE_KIND_ROLE)
        choices = ["(Project Root)"] + [f"{f}/" for f in self._struct["folders"]]
        chosen, ok = QInputDialog.getItem(self, "Move To Folder", "Choose target proposed folder:", choices, 0, False)
        if not ok or not chosen:
            return
        target_rel = "" if chosen == "(Project Root)" else chosen.rstrip("/")
        if kind == "file":
            fid = int(item.data(0, NODE_FILE_ID_ROLE))
            self.move_file_to_folder(fid, target_rel)
        elif kind == "dir":
            src_rel = str(item.data(0, NODE_REL_ROLE) or "")
            if src_rel:
                self.move_directory_to_folder(src_rel, target_rel)

    def move_file_to_folder(self, file_id: int, target_folder_rel: str) -> str | None:
        if self.project_id is None:
            return None
        self._push_undo()
        try:
            new_path = self.catalog.move_proposed_file(self.project_id, file_id, target_folder_rel)
        except (ValueError, KeyError) as exc:
            self._undo_by_project[self.project_id].pop()
            QMessageBox.warning(self, "Cannot move file", str(exc))
            return None
        self._expanded_by_project.setdefault(self.project_id, {""}).add(target_folder_rel)
        self.refresh_view()
        self.statusMessage.emit(f"Proposed path updated: {new_path}")
        return new_path

    def move_directory_to_folder(self, src_folder_rel: str, dest_parent_rel: str) -> str | None:
        if self.project_id is None:
            return None
        self._push_undo()
        try:
            new_rel = self.catalog.move_proposed_directory(self.project_id, src_folder_rel, dest_parent_rel)
        except (ValueError, FileExistsError, KeyError) as exc:
            self._undo_by_project[self.project_id].pop()
            QMessageBox.warning(self, "Cannot move folder", str(exc))
            return None
        self._selected_folder_rel = new_rel
        self._expanded_by_project.setdefault(self.project_id, {""}).add(dest_parent_rel)
        self._expanded_by_project[self.project_id].add(new_rel)
        self.refresh_view()
        self.statusMessage.emit(f"Moved proposed folder to {new_rel}/")
        return new_rel

    def _show_context_menu(self, pos) -> None:
        if self.project_id is None or self._struct is None:
            return
        item = self.tree.itemAt(pos)
        if item is None:
            return
        self.tree.setCurrentItem(item)
        kind = item.data(0, NODE_KIND_ROLE)
        menu = QMenu(self)
        if kind == "dir":
            rel = str(item.data(0, NODE_REL_ROLE) or "")
            act_new = menu.addAction(folder_plus_icon(), "New Subfolder...")
            act_ren = menu.addAction("Rename Folder...") if rel else None
            act_mov = menu.addAction("Move Folder To...") if rel else None
            menu.addSeparator()
            act_exp = menu.addAction("Expand All")
            act_col = menu.addAction("Collapse All")
            chosen = menu.exec(self.tree.mapToGlobal(pos))
            if chosen is act_new:
                self.create_new_folder_dialog()
            elif act_ren is not None and chosen is act_ren:
                self.rename_selected_folder_dialog()
            elif act_mov is not None and chosen is act_mov:
                self.move_selected_dialog()
            elif chosen is act_exp:
                self.tree.expandAll()
            elif chosen is act_col:
                self.tree.collapseAll()
        elif kind == "file":
            fid = int(item.data(0, NODE_FILE_ID_ROLE))
            act_view = menu.addAction("Inspect File")
            act_mov = menu.addAction("Move File To...")
            chosen = menu.exec(self.tree.mapToGlobal(pos))
            if chosen is act_view:
                self.fileSelected.emit(fid)
            elif chosen is act_mov:
                self.move_selected_dialog()

    # -- output folder, preview, and apply confirmation ------------------
    def choose_destination_dialog(self) -> Path | None:
        start = str(self._dest_root or Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Select Output Folder for Organization", start)
        if chosen:
            self.set_destination(chosen)
            self.statusMessage.emit(f"Output folder set to {chosen}")
            return Path(chosen).resolve()
        return None

    def show_plan_preview_dialog(self) -> None:
        if self._plan is None:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Organization Preview: {self._plan.project_name}")
        dlg.resize(720, 480)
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
        if self.project_id is None:
            return None
        if self._dest_root is None:
            picked = self.choose_destination_dialog()
            if picked is None:
                return None

        plan = generate_plan(self.catalog, self.project_id, self._dest_root, dry_run=False)
        notes = []
        if plan.collisions:
            notes.append(f"Warning: {len(plan.collisions)} conflict(s) will be skipped.")
        if plan.unresolved_count:
            notes.append(f"Note: {plan.unresolved_count} file(s) remain Unverified.")
        extra = ("\n\n" + "\n".join(notes)) if notes else ""

        ans = QMessageBox.question(
            self,
            "Confirm Organization",
            f"Copy {plan.stats['total']} file(s) from '{plan.project_name}' into:\n"
            f"{self._dest_root}\n"
            f"({len(plan.created_folders)} new folder(s), {len(plan.renamed_folders)} renamed folder(s)){extra}\n\n"
            "Original files will remain completely untouched.",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return None

        res = apply_plan(plan, confirm=True)
        self.refresh_view()
        msg = f"Applied organization: {res['applied']} file(s) copied, {res['skipped']} skipped."
        self.statusMessage.emit(msg)
        if res.get("errors"):
            QMessageBox.information(self, "Organization Summary", msg + "\n\n" + "\n".join(res["errors"][:12]))
        return res
