"""Left panel: Explorer-style lazy directory tree with search/filters + detailed Metadata inspector below."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFormLayout, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QPushButton, QScrollArea, QSplitter, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..catalog import Catalog
from .icons import file_icon, folder_icon

KIND_ROLE = Qt.ItemDataRole.UserRole
VALUE_ROLE = Qt.ItemDataRole.UserRole + 1
LOADED_ROLE = Qt.ItemDataRole.UserRole + 2

CLS_BADGE = {"important": "I", "unimportant": "U", "unverified": "?"}
CLS_COLORS = {
    "important": QColor("#22c55e"),
    "unimportant": QColor("#f87171"),
    "unverified": QColor("#9ca3af"),
}
REVIEW_GLYPH = {
    "not_viewed": "",
    "currently_viewing": "●",
    "viewed": "✓",
}


def _fmt_size(n: int | None) -> str:
    if n is None:
        return "-"
    val = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024 or unit == "TB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024
    return str(n)


def _fmt_ts(ts: int | None) -> str:
    if not ts:
        return "Unavailable"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


class MetadataPanel(QFrame):
    """Metadata section below the Explorer tree: displays File or Directory attributes."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._build_ui()
        self.clear()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(4)

        self.header = QLabel("<b>METADATA</b>")
        self.header.setStyleSheet("font-size: 11px; letter-spacing: 0.6px; color: #9ca3af;")
        root.addWidget(self.header)

        self.empty_label = QLabel("Select a file or folder in the explorer to view its metadata.")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setStyleSheet("color: #9ca3af; padding: 14px;")
        root.addWidget(self.empty_label)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.form_host = QWidget()
        self.form = QFormLayout(self.form_host)
        self.form.setContentsMargins(2, 2, 2, 2)
        self.form.setSpacing(4)
        self.form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        self.scroll.setWidget(self.form_host)
        root.addWidget(self.scroll, 1)

    def clear(self) -> None:
        self._clear_rows()
        self.header.setText("<b>METADATA</b>")
        self.scroll.setVisible(False)
        self.empty_label.setVisible(True)

    def _clear_rows(self) -> None:
        while self.form.rowCount():
            self.form.removeRow(0)

    def _add_row(self, label: str, value: str, tooltip: str = "") -> None:
        k = QLabel(f"{label}:")
        k.setStyleSheet("color: #9ca3af; font-size: 11px;")
        v = QLabel(value)
        v.setWordWrap(True)
        v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.setStyleSheet("font-size: 11px;")
        if tooltip:
            v.setToolTip(tooltip)
        self.form.addRow(k, v)

    def show_metadata(self, meta: dict[str, Any] | None) -> None:
        if not meta:
            self.clear()
            return
        self._clear_rows()
        self.empty_label.setVisible(False)
        self.scroll.setVisible(True)

        if meta.get("kind") == "directory":
            self.header.setText("<b>DIRECTORY METADATA</b>")
            self._add_row("Directory", meta.get("name", "-"))
            self._add_row("Path", meta.get("rel_path", "."), meta.get("abs_path", ""))
            self._add_row("Total files", str(meta.get("total_files", 0)))
            self._add_row("Subdirectories", str(meta.get("total_subdirs", 0)))
            self._add_row("Aggregate size", _fmt_size(meta.get("total_size", 0)))
            self._add_row("Created", _fmt_ts(meta.get("created_at")))
            self._add_row("Modified", _fmt_ts(meta.get("modified_at")))
            self._add_row("Important files", str(meta.get("important_count", 0)))
            self._add_row("Unimportant files", str(meta.get("unimportant_count", 0)))
            self._add_row("Unverified files", str(meta.get("unverified_count", 0)))
            return

        self.header.setText("<b>FILE METADATA</b>")
        self._add_row("Name", meta.get("name", "-"))
        self._add_row("Extension", f".{meta['ext']}" if meta.get("ext") else "(none)")
        self._add_row("Size", _fmt_size(meta.get("size")))
        self._add_row("Created", _fmt_ts(meta.get("created_at")))
        self._add_row("Modified", _fmt_ts(meta.get("modified_at")))
        self._add_row("Accessed", _fmt_ts(meta.get("accessed_at")))
        self._add_row("Type / MIME", meta.get("mime_type", "-"))
        self._add_row("Path", meta.get("rel_path", "-"), meta.get("abs_path", ""))
        self._add_row("Classification", str(meta.get("classification", "unverified")).title())
        self._add_row("Review status", str(meta.get("review_status", "not_viewed")).replace("_", " ").title())


class ExplorerPanel(QWidget):
    """Left panel: hierarchical Explorer tree with search/filters above MetadataPanel."""

    fileSelected = Signal(int)
    directorySelected = Signal(int, str)

    def __init__(self, catalog: Catalog, parent: QWidget | None = None):
        super().__init__(parent)
        self.catalog = catalog
        self.project_id: int | None = None
        self._project_name: str = ""
        self._all_files: list[dict[str, Any]] = []
        self._files_by_id: dict[int, dict[str, Any]] = {}
        self._dir_children_dirs: dict[str, list[str]] = {}
        self._dir_children_files: dict[str, list[dict[str, Any]]] = {}
        self._expanded_by_project: dict[int, set[str]] = {}
        self._dir_items: dict[str, QTreeWidgetItem] = {}
        self._file_items: dict[int, QTreeWidgetItem] = {}
        self._selected_file_id: int | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)

        # ---- Top half: Explorer tree ----
        top = QWidget()
        top_lay = QVBoxLayout(top)
        top_lay.setContentsMargins(4, 4, 4, 4)
        top_lay.setSpacing(4)

        hdr = QHBoxLayout()
        hdr.setSpacing(4)
        self.explorer_title = QLabel("<b>EXPLORER</b>")
        self.explorer_title.setStyleSheet("font-size: 11px; letter-spacing: 0.6px; color: #9ca3af;")
        self.expand_all_btn = QPushButton("+")
        self.expand_all_btn.setFixedSize(22, 22)
        self.expand_all_btn.setToolTip("Expand all folders")
        self.expand_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.expand_all_btn.clicked.connect(self.expand_all_folders)

        self.collapse_all_btn = QPushButton("-")
        self.collapse_all_btn.setFixedSize(22, 22)
        self.collapse_all_btn.setToolTip("Collapse all folders")
        self.collapse_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.collapse_all_btn.clicked.connect(self.collapse_all_folders)

        hdr.addWidget(self.explorer_title)
        hdr.addStretch(1)
        hdr.addWidget(self.expand_all_btn)
        hdr.addWidget(self.collapse_all_btn)
        top_lay.addLayout(hdr)

        # Filters: filename search + extension + classification
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search filenames...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._apply_filters)
        top_lay.addWidget(self.search_edit)

        flt_row = QHBoxLayout()
        flt_row.setSpacing(4)
        self.ext_box = QComboBox()
        self.ext_box.addItem("All extensions", None)
        self.ext_box.currentIndexChanged.connect(self._apply_filters)

        self.cls_box = QComboBox()
        for label, val in (("All states", None), ("Important", "important"), ("Unimportant", "unimportant"), ("Unverified", "unverified")):
            self.cls_box.addItem(label, val)
        self.cls_box.currentIndexChanged.connect(self._apply_filters)

        flt_row.addWidget(self.ext_box, 1)
        flt_row.addWidget(self.cls_box, 1)
        top_lay.addLayout(flt_row)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setAnimated(True)
        self.tree.setIndentation(16)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self.tree.itemExpanded.connect(self._on_item_expanded)
        self.tree.itemCollapsed.connect(self._on_item_collapsed)
        self.tree.itemSelectionChanged.connect(self._on_selection_changed)
        top_lay.addWidget(self.tree, 1)

        # ---- Bottom half: Metadata panel ----
        self.metadata_panel = MetadataPanel(self)

        self.splitter.addWidget(top)
        self.splitter.addWidget(self.metadata_panel)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([430, 260])

        root.addWidget(self.splitter, 1)
        self.setMinimumWidth(280)

    # -- project loading -------------------------------------------------
    def load_project(self, project_id: int) -> None:
        switching = self.project_id != project_id
        self.project_id = project_id
        proj = self.catalog.project(project_id)
        self._project_name = proj["name"]
        self._selected_file_id = None
        if switching:
            self.search_edit.blockSignals(True)
            self.search_edit.clear()
            self.search_edit.blockSignals(False)
            self.cls_box.blockSignals(True)
            self.cls_box.setCurrentIndex(0)
            self.cls_box.blockSignals(False)
        self._all_files = self.catalog.get_project_files_sorted(project_id, "ascending")
        self._files_by_id = {f["id"]: f for f in self._all_files}

        # Populate extension dropdown from project files
        exts = sorted({f["ext"] for f in self._all_files if f.get("ext")})
        prev_ext = self.ext_box.currentData()
        self.ext_box.blockSignals(True)
        self.ext_box.clear()
        self.ext_box.addItem("All extensions", None)
        for ext in exts:
            self.ext_box.addItem(f".{ext}", ext)
        idx = self.ext_box.findData(prev_ext)
        self.ext_box.setCurrentIndex(idx if idx >= 0 else 0)
        self.ext_box.blockSignals(False)

        self._expanded_by_project.setdefault(project_id, {""})
        self._rebuild_tree()
        self.metadata_panel.clear()

    def clear(self) -> None:
        self.project_id = None
        self._all_files = []
        self._files_by_id = {}
        self.tree.clear()
        self._dir_items.clear()
        self._file_items.clear()
        self.metadata_panel.clear()

    def _filtered_files(self) -> list[dict[str, Any]]:
        query = self.search_edit.text().strip().lower()
        ext_f = self.ext_box.currentData()
        cls_f = self.cls_box.currentData()
        out = []
        for f in self._all_files:
            if query and query not in f["name"].lower() and query not in f["rel_path"].lower():
                continue
            if ext_f and f.get("ext") != ext_f:
                continue
            if cls_f and f.get("classification", "unverified") != cls_f:
                continue
            out.append(f)
        return out

    def _index_hierarchy(self, files: list[dict[str, Any]]) -> None:
        dir_sets: dict[str, set[str]] = {"": set()}
        file_map: dict[str, list[dict[str, Any]]] = {"": []}
        for f in files:
            parts = f["rel_path"].split("/")
            parent = ""
            for folder in parts[:-1]:
                child_rel = f"{parent}/{folder}" if parent else folder
                dir_sets.setdefault(parent, set()).add(child_rel)
                dir_sets.setdefault(child_rel, set())
                file_map.setdefault(child_rel, [])
                parent = child_rel
            file_map.setdefault(parent, []).append(f)

        self._dir_children_dirs = {
            k: sorted(v, key=lambda d: d.rsplit("/", 1)[-1].lower()) for k, v in dir_sets.items()
        }
        self._dir_children_files = {
            k: sorted(v, key=lambda f: (f["name"].lower(), f["id"])) for k, v in file_map.items()
        }

    def _rebuild_tree(self) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()
        self._dir_items.clear()
        self._file_items.clear()
        if self.project_id is None:
            self.tree.blockSignals(False)
            return

        files = self._filtered_files()
        self._index_hierarchy(files)
        filter_active = bool(self.search_edit.text().strip() or self.ext_box.currentData() or self.cls_box.currentData())

        root_item = self._make_dir_item("", self._project_name)
        self.tree.addTopLevelItem(root_item)
        self._dir_items[""] = root_item

        expanded = self._expanded_by_project.get(self.project_id, {""})
        self._populate_dir_node(root_item, "", force_expand=filter_active, expanded_set=expanded)
        root_item.setExpanded(True)
        root_item.setIcon(0, folder_icon(True))
        self.tree.blockSignals(False)

        if self._selected_file_id in self._files_by_id and not filter_active:
            self.highlight_file(self._selected_file_id, emit_signal=False)

    def _make_dir_item(self, rel_dir: str, label: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([label, ""])
        item.setData(0, KIND_ROLE, "dir")
        item.setData(0, VALUE_ROLE, rel_dir)
        item.setData(0, LOADED_ROLE, False)
        item.setIcon(0, folder_icon(False))
        item.setToolTip(0, rel_dir or self._project_name)
        return item

    def _make_file_item(self, f: dict[str, Any]) -> QTreeWidgetItem:
        item = QTreeWidgetItem([f["name"], ""])
        item.setData(0, KIND_ROLE, "file")
        item.setData(0, VALUE_ROLE, f["id"])
        item.setIcon(0, file_icon(f.get("ext", "")))
        self._style_file_item(item, f)
        return item

    def _style_file_item(self, item: QTreeWidgetItem, f: dict[str, Any]) -> None:
        cls = f.get("classification", "unverified")
        rev = f.get("review_status", "not_viewed")
        badge = CLS_BADGE.get(cls, "?")
        glyph = REVIEW_GLYPH.get(rev, "")
        indicator = f"{glyph} {badge}".strip()

        col = CLS_COLORS.get(cls, CLS_COLORS["unverified"])
        item.setText(1, indicator)
        item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        item.setForeground(1, col)

        font = QFont()
        font.setBold(rev == "currently_viewing")
        font.setStrikeOut(cls == "unimportant")
        item.setFont(0, font)
        if cls == "important":
            item.setForeground(0, QColor("#86efac"))
        elif cls == "unimportant":
            item.setForeground(0, QColor("#9ca3af"))
        else:
            item.setData(0, Qt.ItemDataRole.ForegroundRole, None)

        item.setToolTip(
            0,
            f"{f['rel_path']}\nSize: {_fmt_size(f['size'])}\n"
            f"Classification: {cls.title()} | Review: {rev.replace('_', ' ').title()}",
        )

    def _populate_dir_node(
        self,
        parent_item: QTreeWidgetItem,
        rel_dir: str,
        force_expand: bool = False,
        expanded_set: set[str] | None = None,
    ) -> None:
        if parent_item.data(0, LOADED_ROLE):
            return
        # Remove lazy dummy child if present
        if parent_item.childCount() == 1 and parent_item.child(0).data(0, KIND_ROLE) == "lazy":
            parent_item.takeChild(0)

        for child_dir in self._dir_children_dirs.get(rel_dir, []):
            sub = self._make_dir_item(child_dir, child_dir.rsplit("/", 1)[-1])
            parent_item.addChild(sub)
            self._dir_items[child_dir] = sub
            has_kids = bool(self._dir_children_dirs.get(child_dir) or self._dir_children_files.get(child_dir))
            should_open = force_expand or (expanded_set is not None and child_dir in expanded_set)
            if should_open:
                self._populate_dir_node(sub, child_dir, force_expand=force_expand, expanded_set=expanded_set)
                sub.setExpanded(True)
                sub.setIcon(0, folder_icon(True))
            elif has_kids:
                placeholder = QTreeWidgetItem(["Loading...", ""])
                placeholder.setData(0, KIND_ROLE, "lazy")
                sub.addChild(placeholder)

        for f in self._dir_children_files.get(rel_dir, []):
            fi = self._make_file_item(f)
            parent_item.addChild(fi)
            self._file_items[f["id"]] = fi

        parent_item.setData(0, LOADED_ROLE, True)

    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        if item.data(0, KIND_ROLE) != "dir":
            return
        rel_dir = item.data(0, VALUE_ROLE)
        item.setIcon(0, folder_icon(True))
        if self.project_id is not None:
            self._expanded_by_project.setdefault(self.project_id, {""}).add(rel_dir)
        if not item.data(0, LOADED_ROLE):
            expanded = self._expanded_by_project.get(self.project_id or -1, {""})
            self.tree.blockSignals(True)
            self._populate_dir_node(item, rel_dir, force_expand=False, expanded_set=expanded)
            self.tree.blockSignals(False)

    def _on_item_collapsed(self, item: QTreeWidgetItem) -> None:
        if item.data(0, KIND_ROLE) != "dir":
            return
        rel_dir = item.data(0, VALUE_ROLE)
        item.setIcon(0, folder_icon(False))
        if self.project_id is not None:
            self._expanded_by_project.setdefault(self.project_id, {""}).discard(rel_dir)

    def _on_selection_changed(self) -> None:
        if self.project_id is None:
            return
        items = self.tree.selectedItems()
        if not items:
            self.metadata_panel.clear()
            return
        item = items[0]
        kind = item.data(0, KIND_ROLE)
        val = item.data(0, VALUE_ROLE)
        if kind == "file":
            self._selected_file_id = int(val)
            self.metadata_panel.show_metadata(self.catalog.file_full_metadata(int(val)))
            self.fileSelected.emit(int(val))
        elif kind == "dir":
            self.metadata_panel.show_metadata(self.catalog.directory_metadata(self.project_id, str(val)))
            self.directorySelected.emit(self.project_id, str(val))

    # -- public synchronization helpers ----------------------------------
    def _apply_filters(self) -> None:
        self._rebuild_tree()

    def expand_all_folders(self) -> None:
        if self.project_id is None:
            return
        root_item = self._dir_items.get("")
        if root_item is not None:
            self.tree.blockSignals(True)
            self._populate_recursive(root_item)
            self.tree.expandAll()
            self.tree.blockSignals(False)
            self._expanded_by_project[self.project_id] = set(self._dir_items.keys())

    def _populate_recursive(self, item: QTreeWidgetItem) -> None:
        if item.data(0, KIND_ROLE) == "dir":
            rel_dir = item.data(0, VALUE_ROLE)
            self._populate_dir_node(item, rel_dir, force_expand=True, expanded_set=None)
            item.setIcon(0, folder_icon(True))
            for i in range(item.childCount()):
                self._populate_recursive(item.child(i))

    def collapse_all_folders(self) -> None:
        self.tree.collapseAll()
        root_item = self._dir_items.get("")
        if root_item is not None:
            root_item.setExpanded(True)
        if self.project_id is not None:
            self._expanded_by_project[self.project_id] = {""}

    def highlight_file(self, file_id: int, emit_signal: bool = False) -> None:
        """Select and reveal ``file_id`` in the explorer tree, lazily materializing ancestors."""
        f = self._files_by_id.get(file_id)
        if f is None or self.project_id is None:
            return
        self._selected_file_id = file_id

        # Ensure ancestor directories exist and are expanded lazily
        parts = f["rel_path"].split("/")[:-1]
        acc = ""
        expanded = self._expanded_by_project.setdefault(self.project_id, {""})
        self.tree.blockSignals(True)
        if "" in self._dir_items:
            self._populate_dir_node(self._dir_items[""], "", expanded_set=expanded)
            self._dir_items[""].setExpanded(True)
        for part in parts:
            acc = f"{acc}/{part}" if acc else part
            expanded.add(acc)
            d_item = self._dir_items.get(acc)
            if d_item is not None:
                self._populate_dir_node(d_item, acc, expanded_set=expanded)
                d_item.setExpanded(True)
                d_item.setIcon(0, folder_icon(True))

        f_item = self._file_items.get(file_id)
        if f_item is not None:
            self.tree.clearSelection()
            f_item.setSelected(True)
            self.tree.scrollToItem(f_item)
        self.tree.blockSignals(False)

        self.metadata_panel.show_metadata(self.catalog.file_full_metadata(file_id))
        if emit_signal:
            self.fileSelected.emit(file_id)

    def update_file_state(self, file_id: int, classification: str, review_status: str) -> None:
        """Update cached file state and tree item appearance immediately without filesystem rescan."""
        f = self._files_by_id.get(file_id)
        if f is not None:
            f["classification"] = classification
            f["review_status"] = review_status
        if self.cls_box.currentData() is not None:
            self._rebuild_tree()
        else:
            f_item = self._file_items.get(file_id)
            if f_item is not None and f is not None:
                self._style_file_item(f_item, f)
        if self._selected_file_id == file_id:
            self.metadata_panel.show_metadata(self.catalog.file_full_metadata(file_id))
        elif self.project_id is not None and self.tree.selectedItems():
            sel = self.tree.selectedItems()[0]
            if sel.data(0, KIND_ROLE) == "dir":
                self.metadata_panel.show_metadata(
                    self.catalog.directory_metadata(self.project_id, str(sel.data(0, VALUE_ROLE)))
                )
