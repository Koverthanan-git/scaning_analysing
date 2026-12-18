"""Top Archive and Storage Browser bar: native directory/file browsing, mounted volumes,
project discovery hierarchy, and active project selection (no batch or sequence controls)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..catalog import Catalog
from ..discovery import ProjectCandidate, discover_archive, discover_projects, list_mounted_volumes
from .icons import browse_folder_icon, drive_icon, file_icon, folder_icon


def _fmt_size(n: int) -> str:
    val = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024 or unit == "TB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024
    return str(n)


class ProjectDiscoveryDialog(QDialog):
    """Displays discovered nested project roots and lets the user pick auto or manual roots."""

    def __init__(self, root: Path, candidates: list[ProjectCandidate], parent: QWidget | None = None):
        super().__init__(parent)
        self.root = root
        self.candidates = candidates
        self.setWindowTitle(f"Discovered Projects in {root.name}")
        self.resize(680, 420)
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        info = QLabel(
            f"<b>Source:</b> {self.root}<br>"
            "Select project root(s) to index into the workspace, or keep the auto-detected selection."
        )
        info.setWordWrap(True)
        lay.addWidget(info)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Project / Folder", "Confidence", "Files", "Size", "Indicators"])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setAlternatingRowColors(True)

        # Build hierarchy by rel_path so nested directories appear cleanly
        nodes: dict[str, QTreeWidgetItem] = {}
        root_item = QTreeWidgetItem([self.root.name or str(self.root), "-", "-", "-", "Selected root"])
        root_item.setIcon(0, folder_icon(True))
        root_item.setData(0, Qt.ItemDataRole.UserRole, str(self.root))
        root_item.setCheckState(0, Qt.CheckState.Unchecked)
        self.tree.addTopLevelItem(root_item)
        nodes[""] = root_item

        # Auto-check top candidates (or root if only root matches)
        best_conf = max((c.confidence for c in self.candidates), default=0.0)
        for cand in sorted(self.candidates, key=lambda c: (c.depth, c.rel_path)):
            rel = cand.rel_path.strip("/")
            if not rel:
                root_item.setText(1, f"{cand.confidence * 100:.0f}%")
                root_item.setText(2, str(cand.file_count))
                root_item.setText(3, _fmt_size(cand.total_size))
                root_item.setText(4, "; ".join(cand.indicators) or "Root directory")
                root_item.setCheckState(0, Qt.CheckState.Checked)
                continue
            parts = rel.split("/")
            parent_item = root_item
            acc = ""
            for idx, part in enumerate(parts):
                acc = f"{acc}/{part}" if acc else part
                if acc not in nodes:
                    is_leaf = idx == len(parts) - 1
                    item = QTreeWidgetItem([
                        part,
                        f"{cand.confidence * 100:.0f}%" if is_leaf else "-",
                        str(cand.file_count) if is_leaf else "-",
                        _fmt_size(cand.total_size) if is_leaf else "-",
                        ("; ".join(cand.indicators) if is_leaf else ""),
                    ])
                    item.setIcon(0, folder_icon(False, "#22c55e" if is_leaf and cand.confidence >= 0.45 else "#60a5fa"))
                    item.setData(0, Qt.ItemDataRole.UserRole, str(self.root / acc))
                    should_check = is_leaf and (cand.confidence >= 0.45 or cand.confidence == best_conf)
                    item.setCheckState(0, Qt.CheckState.Checked if should_check else Qt.CheckState.Unchecked)
                    parent_item.addChild(item)
                    nodes[acc] = item
                parent_item = nodes[acc]

        self.tree.expandAll()
        self.tree.resizeColumnToContents(0)
        self.tree.resizeColumnToContents(1)
        self.tree.resizeColumnToContents(2)
        self.tree.resizeColumnToContents(3)
        lay.addWidget(self.tree, 1)

        btn_row = QHBoxLayout()
        self.auto_btn = QPushButton("Auto-Detect Best")
        self.all_btn = QPushButton("Scan Root Directly")
        self.auto_btn.clicked.connect(self._select_best)
        self.all_btn.clicked.connect(self._select_root_only)
        btn_row.addWidget(self.auto_btn)
        btn_row.addWidget(self.all_btn)
        btn_row.addStretch(1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Scan Selected")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        btn_row.addWidget(buttons)
        lay.addLayout(btn_row)

    def _iter_items(self) -> list[QTreeWidgetItem]:
        out: list[QTreeWidgetItem] = []

        def walk(item: QTreeWidgetItem) -> None:
            out.append(item)
            for i in range(item.childCount()):
                walk(item.child(i))

        for i in range(self.tree.topLevelItemCount()):
            walk(self.tree.topLevelItem(i))
        return out

    def _select_best(self) -> None:
        best = max((c.confidence for c in self.candidates), default=0.0)
        best_paths = {str(c.path.resolve()) for c in self.candidates if c.confidence >= 0.45 or c.confidence == best}
        for item in self._iter_items():
            p = str(Path(item.data(0, Qt.ItemDataRole.UserRole)).resolve())
            item.setCheckState(0, Qt.CheckState.Checked if p in best_paths else Qt.CheckState.Unchecked)

    def _select_root_only(self) -> None:
        root_str = str(self.root.resolve())
        for item in self._iter_items():
            p = str(Path(item.data(0, Qt.ItemDataRole.UserRole)).resolve())
            item.setCheckState(0, Qt.CheckState.Checked if p == root_str else Qt.CheckState.Unchecked)

    def selected_paths(self) -> list[Path]:
        chosen: list[Path] = []
        for item in self._iter_items():
            if item.checkState(0) == Qt.CheckState.Checked:
                chosen.append(Path(item.data(0, Qt.ItemDataRole.UserRole)))
        return chosen


class StorageBrowserBar(QFrame):
    """Top storage browser: local/volume/archive/file browsing, discovery, and project switching."""

    projectSelected = Signal(int)
    standaloneFileSelected = Signal(Path)
    archiveFileInspected = Signal(Path, dict)
    catalogUpdated = Signal()
    statusMessage = Signal(str)

    def __init__(self, catalog: Catalog, parent: QWidget | None = None):
        super().__init__(parent)
        self.catalog = catalog
        self._selected_source: Path | None = None
        self._projects: list[dict[str, Any]] = []
        self._volumes: list[dict[str, Any]] = []
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._build_ui()
        self.refresh_volumes()
        self.refresh_projects()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        # Row 1: Browse + Volumes + Selected Source + Discover / Scan
        row1 = QHBoxLayout()
        row1.setSpacing(8)

        self.browse_btn = QPushButton("Browse")
        self.browse_btn.setIcon(browse_folder_icon())
        self.browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browse_btn.setToolTip("Browse local folders, external disks, or mounted volumes")
        self.browse_btn.clicked.connect(self.browse_directory)

        self.browse_file_btn = QPushButton("File / Archive...")
        self.browse_file_btn.setIcon(file_icon("zip"))
        self.browse_file_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browse_file_btn.setToolTip("Open an individual file or archive (.zip, .tar, .gz)")
        self.browse_file_btn.clicked.connect(self.browse_file)

        self.volume_box = QComboBox()
        self.volume_box.setMinimumWidth(210)
        self.volume_box.setToolTip("Mounted disks and external storage volumes")
        self.volume_box.activated.connect(self._on_volume_activated)

        self.source_edit = QLineEdit()
        self.source_edit.setReadOnly(True)
        self.source_edit.setPlaceholderText("Select a folder, mounted volume, archive, or file to inspect...")

        self.scan_btn = QPushButton("Discover & Scan")
        self.scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scan_btn.setEnabled(False)
        self.scan_btn.setStyleSheet(
            "QPushButton { background-color: #2563eb; color: white; font-weight: 600; padding: 5px 12px; border-radius: 4px; }"
            "QPushButton:disabled { background-color: #374151; color: #9ca3af; }"
            "QPushButton:hover:!disabled { background-color: #1d4ed8; }"
        )
        self.scan_btn.clicked.connect(self.scan_selected_source)

        row1.addWidget(self.browse_btn)
        row1.addWidget(self.browse_file_btn)
        row1.addWidget(QLabel("Storage:"))
        row1.addWidget(self.volume_box)
        row1.addWidget(self.source_edit, 1)
        row1.addWidget(self.scan_btn)

        # Row 2: Active project selector (discovered & cataloged projects) + summary
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(QLabel("Project:"))
        self.project_box = QComboBox()
        self.project_box.setMinimumWidth(360)
        self.project_box.currentIndexChanged.connect(self._on_project_changed)
        row2.addWidget(self.project_box, 1)

        self.discover_info_label = QLabel("")
        self.discover_info_label.setStyleSheet("color: #9ca3af; font-size: 12px;")
        row2.addWidget(self.discover_info_label)

        root.addLayout(row1)
        root.addLayout(row2)

    def refresh_volumes(self) -> None:
        self._volumes = list_mounted_volumes()
        self.volume_box.blockSignals(True)
        self.volume_box.clear()
        self.volume_box.addItem("Mounted volumes...", None)
        for v in self._volumes:
            label = f"{v['name']} ({_fmt_size(v['free_bytes'])} free / {_fmt_size(v['total_bytes'])})"
            self.volume_box.addItem(drive_icon(), label, v["path"])
        self.volume_box.blockSignals(False)

    def refresh_projects(self, select_project_id: int | None = None) -> None:
        self._projects = self.catalog.list_projects()
        self.project_box.blockSignals(True)
        self.project_box.clear()
        if not self._projects:
            self.project_box.addItem("No projects scanned yet — browse a folder and click Discover & Scan", None)
        else:
            for p in self._projects:
                label = f"{p['archive']} / {p['rel_path']}  ({p['file_count']} files, {_fmt_size(p['total_size'])})"
                self.project_box.addItem(folder_icon(False), label, p["id"])
        target_idx = 0
        if select_project_id is not None:
            idx = self.project_box.findData(select_project_id)
            if idx >= 0:
                target_idx = idx
        self.project_box.setCurrentIndex(target_idx)
        self.project_box.blockSignals(False)
        self._update_project_summary()

    def current_project_id(self) -> int | None:
        return self.project_box.currentData()

    def select_project(self, project_id: int) -> None:
        idx = self.project_box.findData(project_id)
        if idx >= 0:
            self.project_box.setCurrentIndex(idx)

    def set_source_path(self, path: str | Path) -> None:
        p = Path(path).expanduser().resolve()
        self._selected_source = p
        self.source_edit.setText(str(p))
        self.scan_btn.setEnabled(p.exists())
        if p.is_file():
            ext = p.suffix.lower().lstrip(".")
            if ext in ("zip", "jar", "apk", "ipa", "tar", "gz", "tgz", "tbz2", "txz"):
                res = discover_archive(p)
                self.discover_info_label.setText(
                    f"Archive: {res.get('total_entries', 0)} entries" if "error" not in res else res["error"]
                )
                self.archiveFileInspected.emit(p, res)
            else:
                self.discover_info_label.setText(f"File selected: {p.name}")
                self.standaloneFileSelected.emit(p)
        elif p.is_dir():
            self.discover_info_label.setText("Ready to discover and scan directory.")

    def browse_directory(self) -> None:
        start = str(self._selected_source if self._selected_source and self._selected_source.is_dir() else Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Select Folder, Project, or Volume", start)
        if chosen:
            self.set_source_path(chosen)

    def browse_file(self) -> None:
        start = str(self._selected_source.parent if self._selected_source else Path.home())
        chosen, _ = QFileDialog.getOpenFileName(self, "Select Archive or File", start)
        if chosen:
            self.set_source_path(chosen)

    def _on_volume_activated(self, index: int) -> None:
        vol_path = self.volume_box.itemData(index)
        if vol_path:
            self.set_source_path(vol_path)

    def _on_project_changed(self, _index: int) -> None:
        self._update_project_summary()
        pid = self.project_box.currentData()
        if pid is not None:
            self.projectSelected.emit(pid)

    def _update_project_summary(self) -> None:
        pid = self.project_box.currentData()
        if pid is None:
            return
        prog = self.catalog.get_review_progress(pid)
        self.discover_info_label.setText(
            f"Progress: {prog['viewed']}/{prog['total']} viewed  •  "
            f"Important: {prog['important']}  •  Unimportant: {prog['unimportant']}  •  Unverified: {prog['unverified']}"
        )

    def scan_selected_source(self, auto_accept: bool = False) -> None:
        if self._selected_source is None or not self._selected_source.exists():
            return
        p = self._selected_source
        if p.is_file():
            self.set_source_path(p)
            return

        cands = discover_projects(p)
        chosen_paths: list[Path]
        if auto_accept or (len(cands) == 1 and cands[0].path.resolve() == p.resolve()):
            chosen_paths = [c.path for c in cands] if cands else [p]
        else:
            dlg = ProjectDiscoveryDialog(p, cands, self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            chosen_paths = dlg.selected_paths()
            if not chosen_paths:
                QMessageBox.information(self, "No project selected", "Check at least one folder or project root to scan.")
                return

        res = self.catalog.import_directory(p, project_paths=chosen_paths)
        first_pid = res["project_ids"][0] if res["project_ids"] else None
        self.refresh_projects(select_project_id=first_pid)
        self.catalogUpdated.emit()
        self.statusMessage.emit(f"Scanned {res['projects']} project(s), {res['files']} file(s) from {p.name}.")
        if first_pid is not None:
            self.projectSelected.emit(first_pid)
