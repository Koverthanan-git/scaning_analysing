"""Center preview and native-app launcher panel for inspecting project files safely."""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QFont, QPixmap
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
    QSlider, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem, QTextBrowser,
    QVBoxLayout, QWidget,
)

from .. import preview as preview_mod
from ..catalog import Catalog
from ..models import BUCKET_TITLES

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget
    HAS_MULTIMEDIA = True
except ImportError:
    HAS_MULTIMEDIA = False

try:
    from PySide6.QtPdf import QPdfDocument
    from PySide6.QtPdfWidgets import QPdfView
    HAS_PDF = True
except ImportError:
    HAS_PDF = False

try:
    from PySide6.QtSvgWidgets import QSvgWidget
    HAS_SVG = True
except ImportError:
    HAS_SVG = False


def _fmt_size(n: int) -> str:
    val = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024 or unit == "TB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024
    return str(n)


def _fmt_time(ms: int) -> str:
    sec = max(0, ms // 1000)
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class ScaledImageLabel(QLabel):
    """Displays a QPixmap scaled cleanly to the available preview space."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._pixmap = QPixmap()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(180, 140)

    def set_image_path(self, path: str | Path) -> bool:
        pix = QPixmap(str(path))
        if pix.isNull():
            self.clear_image()
            return False
        self._pixmap = pix
        self._refresh()
        return True

    def set_image_bytes(self, data: bytes) -> bool:
        pix = QPixmap()
        if not pix.loadFromData(data):
            self.clear_image()
            return False
        self._pixmap = pix
        self._refresh()
        return True

    def clear_image(self) -> None:
        self._pixmap = QPixmap()
        self.clear()

    def resizeEvent(self, event) -> None:      # noqa: N802
        super().resizeEvent(event)
        self._refresh()

    def _refresh(self) -> None:
        if self._pixmap.isNull():
            return
        w = max(40, self.width() - 8)
        h = max(40, self.height() - 8)
        scaled = self._pixmap.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.setPixmap(scaled)


class FilePreviewWidget(QWidget):
    """Center workspace widget: shows file metadata, inline preview/extract, classification controls, and app launcher."""

    bucketMoveRequested = Signal(int, str)
    classificationRequested = Signal(int, str)
    markViewedRequested = Signal(int)
    previousFileRequested = Signal()
    statusMessage = Signal(str)

    def __init__(self, catalog: Catalog, parent: QWidget | None = None):
        super().__init__(parent)
        self.catalog = catalog
        self._current_file_id: int | None = None
        self._current_info: dict[str, Any] | None = None
        self._temp_dir = tempfile.TemporaryDirectory(prefix="catlog_preview_")
        self._thumb_cache: dict[tuple[int, int, int], Path | None] = {}
        self._media_player = None
        self._audio_output = None
        self._pdf_doc = None
        self._scrubbing = False
        self._build_ui()

    def cleanup(self) -> None:
        self._stop_media()
        if HAS_PDF and self._pdf_doc is not None:
            self._pdf_doc.close()
        self._temp_dir.cleanup()

    def closeEvent(self, event) -> None:       # noqa: N802
        self.cleanup()
        super().closeEvent(event)

    # -- UI layout -------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 4)
        root.setSpacing(6)

        # Header card
        header = QFrame()
        header.setFrameShape(QFrame.Shape.StyledPanel)
        h_lay = QVBoxLayout(header)
        h_lay.setContentsMargins(10, 8, 10, 8)
        h_lay.setSpacing(4)

        title_row = QHBoxLayout()
        self.title_label = QLabel("<b>Select a project or file to inspect</b>")
        self.title_label.setWordWrap(True)
        self.review_badge = QLabel("")
        self.review_badge.setVisible(False)
        self.cls_badge = QLabel("")
        self.cls_badge.setVisible(False)
        title_row.addWidget(self.title_label, 1)
        title_row.addWidget(self.cls_badge)
        title_row.addWidget(self.review_badge)

        self.meta_label = QLabel("")
        self.meta_label.setWordWrap(True)
        self.meta_label.setStyleSheet("color: #9ca3af; font-size: 12px;")
        self.reason_label = QLabel("")
        self.reason_label.setWordWrap(True)
        self.reason_label.setStyleSheet("font-size: 12px;")

        cls_row = QHBoxLayout()
        cls_row.setSpacing(6)
        cls_row.addWidget(QLabel("Classify:"))
        self.btn_important = QPushButton("✓ Important (1)")
        self.btn_unimportant = QPushButton("✕ Unimportant (2)")
        self.btn_unverified = QPushButton("? Unverified (3)")
        self.classification_btns = {
            "important": self.btn_important,
            "unimportant": self.btn_unimportant,
            "unverified": self.btn_unverified,
        }
        for cls_name, btn in self.classification_btns.items():
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setEnabled(False)
            btn.clicked.connect(lambda _=False, c=cls_name: self._emit_classify(c))
            cls_row.addWidget(btn)

        cls_row.addStretch(1)
        self.prev_file_btn = QPushButton("◀ Prev")
        self.prev_file_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_file_btn.setEnabled(False)
        self.prev_file_btn.setToolTip("Go to previous file in deterministic ascending order")
        self.prev_file_btn.clicked.connect(self.previousFileRequested.emit)

        self.next_viewed_btn = QPushButton("Mark Viewed && Next ▶")
        self.next_viewed_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_viewed_btn.setEnabled(False)
        self.next_viewed_btn.setToolTip("Mark current file as viewed and advance automatically")
        self.next_viewed_btn.clicked.connect(self._emit_mark_viewed)
        cls_row.addWidget(self.prev_file_btn)
        cls_row.addWidget(self.next_viewed_btn)

        h_lay.addLayout(title_row)
        h_lay.addWidget(self.meta_label)
        h_lay.addWidget(self.reason_label)
        h_lay.addLayout(cls_row)
        root.addWidget(header)

        # Safety banner for executables / missing files
        self.safety_banner = QLabel("")
        self.safety_banner.setWordWrap(True)
        self.safety_banner.setVisible(False)
        self.safety_banner.setStyleSheet(
            "background: rgba(217, 119, 6, 0.18); border: 1px solid rgba(217, 119, 6, 0.6); "
            "border-radius: 4px; padding: 6px 8px;"
        )
        root.addWidget(self.safety_banner)

        # Stacked content area
        self.stack = QStackedWidget()
        self.pages: dict[str, int] = {}

        # 0: empty / message
        self.message_label = QLabel("Select a project on the left to preview its top output file.")
        self.message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message_label.setWordWrap(True)
        self.pages["message"] = self.stack.addWidget(self.message_label)

        # 1: image
        self.image_view = ScaledImageLabel()
        self.pages["image"] = self.stack.addWidget(self.image_view)

        # 2: svg
        if HAS_SVG:
            self.svg_view = QSvgWidget()
            self.pages["svg"] = self.stack.addWidget(self.svg_view)

        # 3: media player (video / audio)
        self.media_page = self._build_media_page()
        self.pages["media"] = self.stack.addWidget(self.media_page)

        # 4: pdf
        if HAS_PDF:
            self._pdf_doc = QPdfDocument(self)
            self.pdf_view = QPdfView(self)
            self.pdf_view.setDocument(self._pdf_doc)
            self.pdf_view.setPageMode(QPdfView.PageMode.MultiPage)
            self.pdf_view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
            self.pages["pdf"] = self.stack.addWidget(self.pdf_view)

        # 5: rich text / markdown / code
        text_page = QWidget()
        tp_lay = QVBoxLayout(text_page)
        tp_lay.setContentsMargins(0, 0, 0, 0)
        self.text_notice = QLabel("")
        self.text_notice.setVisible(False)
        self.text_notice.setStyleSheet("color: #9ca3af; font-size: 11px; padding: 2px 4px;")
        self.text_browser = QTextBrowser()
        self.text_browser.setOpenExternalLinks(False)
        tp_lay.addWidget(self.text_notice)
        tp_lay.addWidget(self.text_browser, 1)
        self.pages["text"] = self.stack.addWidget(text_page)

        # 6: csv table
        csv_page = QWidget()
        cp_lay = QVBoxLayout(csv_page)
        cp_lay.setContentsMargins(0, 0, 0, 0)
        self.csv_notice = QLabel("")
        self.csv_notice.setVisible(False)
        self.csv_table = QTableWidget(0, 0)
        self.csv_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        cp_lay.addWidget(self.csv_notice)
        cp_lay.addWidget(self.csv_table, 1)
        self.pages["csv"] = self.stack.addWidget(csv_page)

        # 7: container / archive / office / dmg inspector
        self.archive_page = self._build_archive_page()
        self.pages["archive"] = self.stack.addWidget(self.archive_page)

        root.addWidget(self.stack, 1)

        # Bottom launcher bar
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.open_btn = QPushButton("Open in App")
        self.open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_btn.clicked.connect(self.open_current_in_app)

        self.quicklook_btn = QPushButton("Quick Look")
        self.quicklook_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.quicklook_btn.setVisible(sys.platform == "darwin")
        self.quicklook_btn.clicked.connect(self.quick_look_current)

        self.reveal_btn = QPushButton("Show in Finder" if sys.platform == "darwin" else "Show in Folder")
        self.reveal_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reveal_btn.clicked.connect(self.reveal_current)

        self.app_status_label = QLabel("")
        self.app_status_label.setStyleSheet("color: #9ca3af; font-size: 12px;")

        for w in (self.open_btn, self.quicklook_btn, self.reveal_btn):
            w.setEnabled(False)
            bar.addWidget(w)
        bar.addWidget(self.app_status_label, 1)
        root.addLayout(bar)

    def _build_media_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        self.video_widget = None
        if HAS_MULTIMEDIA and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            self._audio_output = QAudioOutput(self)
            self._media_player = QMediaPlayer(self)
            self._media_player.setAudioOutput(self._audio_output)
            self.video_widget = QVideoWidget(page)
            self._media_player.setVideoOutput(self.video_widget)
            self._media_player.positionChanged.connect(self._on_media_pos)
            self._media_player.durationChanged.connect(self._on_media_dur)
            self._media_player.playbackStateChanged.connect(self._on_media_state)
            self._media_player.errorOccurred.connect(self._on_media_error)
            lay.addWidget(self.video_widget, 1)

        self.media_fallback = ScaledImageLabel(page)
        self.media_fallback.setVisible(self.video_widget is None)
        lay.addWidget(self.media_fallback, 1)

        controls = QHBoxLayout()
        self.play_btn = QPushButton("Play")
        self.play_btn.clicked.connect(self._toggle_play)
        self.media_slider = QSlider(Qt.Orientation.Horizontal)
        self.media_slider.sliderPressed.connect(lambda: setattr(self, "_scrubbing", True))
        self.media_slider.sliderReleased.connect(self._finish_scrub)
        self.media_slider.sliderMoved.connect(lambda pos: self.media_time_lbl.setText(_fmt_time(pos)))
        self.media_time_lbl = QLabel("00:00 / 00:00")
        self.mute_btn = QPushButton("Mute")
        self.mute_btn.clicked.connect(self._toggle_mute)
        for w in (self.play_btn, self.media_slider, self.media_time_lbl, self.mute_btn):
            w.setEnabled(self._media_player is not None)
            controls.addWidget(w)
        lay.addLayout(controls)
        return page

    def _build_archive_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        top_bar = QHBoxLayout()
        self.archive_summary = QLabel("")
        self.archive_summary.setWordWrap(True)
        self.inspect_dmg_btn = QPushButton("Inspect DMG (Read-Only)")
        self.inspect_dmg_btn.setVisible(False)
        self.inspect_dmg_btn.clicked.connect(self._inspect_dmg)
        self.extract_open_btn = QPushButton("Extract & Open Entry")
        self.extract_open_btn.setEnabled(False)
        self.extract_open_btn.clicked.connect(self._extract_and_open_entry)
        top_bar.addWidget(self.archive_summary, 1)
        top_bar.addWidget(self.inspect_dmg_btn)
        top_bar.addWidget(self.extract_open_btn)
        lay.addLayout(top_bar)

        split = QSplitter(Qt.Orientation.Vertical)
        self.archive_table = QTableWidget(0, 3)
        self.archive_table.setHorizontalHeaderLabels(["Entry", "Type", "Size"])
        self.archive_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.archive_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.archive_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.archive_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.archive_table.itemSelectionChanged.connect(self._on_archive_entry_select)
        self.archive_table.itemDoubleClicked.connect(lambda _item: self._extract_and_open_entry())

        self.archive_member_preview = QPlainTextEdit()
        self.archive_member_preview.setReadOnly(True)
        self.archive_member_preview.setFont(QFont("Menlo", 11))
        self.archive_member_preview.setPlaceholderText("Select an entry above to preview its contents without altering the archive.")

        split.addWidget(self.archive_table)
        split.addWidget(self.archive_member_preview)
        split.setSizes([210, 140])
        lay.addWidget(split, 1)
        return page

    # -- public API ------------------------------------------------------
    def clear(self, message: str = "Select a project or file to preview.") -> None:
        self._stop_media()
        self._current_file_id = None
        self._current_info = None
        self.title_label.setText("<b>No file selected</b>")
        self.review_badge.setVisible(False)
        self.cls_badge.setVisible(False)
        self.meta_label.setText("")
        self.reason_label.setText("")
        self.safety_banner.setVisible(False)
        for btn in self.classification_btns.values():
            btn.setEnabled(False)
            btn.setStyleSheet("")
        self.prev_file_btn.setEnabled(False)
        self.next_viewed_btn.setEnabled(False)
        for btn in (self.open_btn, self.quicklook_btn, self.reveal_btn):
            btn.setEnabled(False)
        self.app_status_label.setText("")
        self.message_label.setText(message)
        self.stack.setCurrentIndex(self.pages["message"])

    def _style_status_badges(self, classification: str, review_status: str) -> None:
        cls_bg = {"important": "#15803d", "unimportant": "#991b1b", "unverified": "#4b5563"}.get(classification, "#4b5563")
        self.cls_badge.setText(classification.upper())
        self.cls_badge.setStyleSheet(
            f"background-color: {cls_bg}; color: white; border-radius: 3px; font-size: 11px; font-weight: 600; padding: 2px 7px;"
        )
        self.cls_badge.setVisible(True)

        rev_bg = {"not_viewed": "#374151", "currently_viewing": "#b45309", "viewed": "#1d4ed8"}.get(review_status, "#374151")
        self.review_badge.setText(review_status.replace("_", " ").upper())
        self.review_badge.setStyleSheet(
            f"background-color: {rev_bg}; color: white; border-radius: 3px; font-size: 11px; font-weight: 600; padding: 2px 7px;"
        )
        self.review_badge.setVisible(True)

        active_styles = {
            "important": "QPushButton { background-color: #15803d; color: white; font-weight: 600; padding: 4px 10px; border-radius: 4px; }",
            "unimportant": "QPushButton { background-color: #991b1b; color: white; font-weight: 600; padding: 4px 10px; border-radius: 4px; }",
            "unverified": "QPushButton { background-color: #4b5563; color: white; font-weight: 600; padding: 4px 10px; border-radius: 4px; }",
        }
        for c, btn in self.classification_btns.items():
            btn.setEnabled(True)
            btn.setStyleSheet(active_styles[c] if c == classification else "QPushButton { padding: 4px 10px; }")

    def show_file(self, file_id: int, can_go_prev: bool = False) -> None:
        self._stop_media()
        info = self.catalog.preview_file(file_id)
        self._current_file_id = file_id
        self._current_info = info
        f = info["file"]

        # Header metadata
        score_str = "unscored" if f["score"] is None else f"{f['score']:.1f}"
        mtime_str = "-"
        if f.get("mtime"):
            mtime_str = datetime.fromtimestamp(f["mtime"]).strftime("%Y-%m-%d %H:%M")
        self.title_label.setText(f"<b>{f['name']}</b> &nbsp; <span style='color: #9ca3af;'>{f['rel_path']}</span>")
        self.meta_label.setText(
            f"Size: {_fmt_size(f['size'])}  •  Modified: {mtime_str}  •  Class: {f['klass']}  •  "
            f"Score: {score_str} ({f.get('confidence') or '-'})  •  Bucket: {BUCKET_TITLES.get(f['bucket'], f['bucket'])}"
        )

        bd = f.get("breakdown") or {}
        comps = bd.get("components") or []
        if comps:
            chips = "  •  ".join(f"{c['id']} {c['value']:.2f} ({c['why']})" for c in comps[:4])
            self.reason_label.setText(f"Signals: {chips}")
        else:
            self.reason_label.setText("")

        classification = f.get("classification", "unverified")
        review_status = f.get("review_status", "not_viewed")
        self._style_status_badges(classification, review_status)
        self.prev_file_btn.setEnabled(can_go_prev)
        self.next_viewed_btn.setEnabled(True)

        # Safety banner + launcher buttons
        self._update_launcher_controls(info)
        self._render_content(info)

    def show_standalone_file(self, path: str | Path) -> None:
        """Preview an uncataloged local file or archive directly from the Storage Browser."""
        self._stop_media()
        p = Path(path).expanduser().resolve()
        info = preview_mod.inspect_file_preview(p)
        app = preview_mod.find_default_app(p)
        info["default_app"] = {"name": app.name, "path": app.path} if app else None
        self._current_file_id = None
        self._current_info = info

        mtime_str = "-"
        if info.get("mtime"):
            mtime_str = datetime.fromtimestamp(info["mtime"]).strftime("%Y-%m-%d %H:%M")
        self.title_label.setText(f"<b>{p.name}</b> &nbsp; <span style='color: #9ca3af;'>{p}</span>")
        self.meta_label.setText(f"Size: {_fmt_size(info.get('size', 0))}  •  Modified: {mtime_str}  •  Standalone Preview")
        self.reason_label.setText("Browse a directory and click 'Discover & Scan' to classify and organize project files.")
        self.review_badge.setVisible(False)
        self.cls_badge.setVisible(False)
        for btn in self.classification_btns.values():
            btn.setEnabled(False)
            btn.setStyleSheet("")
        self.prev_file_btn.setEnabled(False)
        self.next_viewed_btn.setEnabled(False)

        self._update_launcher_controls(info)
        self._render_content(info)

    def _update_launcher_controls(self, info: dict[str, Any]) -> None:
        kind = info["kind"]
        ext = info.get("ext") or "file"
        app = info.get("default_app")
        exists = kind != "missing"
        self.reveal_btn.setEnabled(exists)
        self.quicklook_btn.setEnabled(exists and sys.platform == "darwin")
        self.open_btn.setEnabled(exists)

        if info.get("is_executable"):
            self.safety_banner.setText(
                f"Installer / executable (.{ext}): catlog will not run this automatically. "
                "Inspect contents safely below or reveal it in Finder."
            )
            self.safety_banner.setVisible(True)
        elif kind == "missing":
            self.safety_banner.setText("This file no longer exists at its scanned path on disk.")
            self.safety_banner.setVisible(True)
        else:
            self.safety_banner.setVisible(False)

        if not exists:
            self.open_btn.setText("Open in App")
            self.app_status_label.setText("File missing from disk.")
        elif app:
            self.open_btn.setText(f"Open in {app['name']}")
            self.app_status_label.setText(f"Installed handler: {app['name']}")
        else:
            self.open_btn.setText("Open with OS" if info.get("is_executable") else "No app installed")
            if not info.get("is_executable"):
                self.app_status_label.setText(f"No default application registered for .{ext} — use preview, Quick Look, or Finder.")
                self.open_btn.setEnabled(sys.platform != "darwin")
            else:
                self.app_status_label.setText(f".{ext} requires manual inspection.")

    def _thumbnail_for_current(self, info: dict[str, Any]) -> Path | None:
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen" or not info.get("path"):
            return None
        if self._current_file_id is not None:
            key = (self._current_file_id, int(info.get("size", 0)), int(info.get("mtime", 0) or 0))
            if key not in self._thumb_cache:
                self._thumb_cache[key] = self.catalog.file_thumbnail(self._current_file_id, Path(self._temp_dir.name))
            return self._thumb_cache[key]
        return preview_mod.generate_thumbnail(Path(info["path"]), Path(self._temp_dir.name))

    def _render_content(self, info: dict[str, Any]) -> None:
        kind = info["kind"]
        path = Path(info["path"])

        if kind in ("missing", "error"):
            self.message_label.setText(info.get("error") or "Unable to preview this file.")
            self.stack.setCurrentIndex(self.pages["message"])
            return

        if kind == "image":
            if self.image_view.set_image_path(path):
                self.stack.setCurrentIndex(self.pages["image"])
                return

        if kind == "svg":
            if HAS_SVG:
                self.svg_view.load(str(path))
                self.stack.setCurrentIndex(self.pages["svg"])
                return
            if self.image_view.set_image_path(path):
                self.stack.setCurrentIndex(self.pages["image"])
                return

        if kind == "heic":
            thumb = self._thumbnail_for_current(info)
            if thumb and self.image_view.set_image_path(thumb):
                self.stack.setCurrentIndex(self.pages["image"])
                return

        if kind in ("video", "audio"):
            self._render_media(info)
            return

        if kind == "pdf" and HAS_PDF and self._pdf_doc is not None:
            self._pdf_doc.load(str(path))
            self.stack.setCurrentIndex(self.pages["pdf"])
            return

        if kind == "csv":
            self._render_csv(info)
            return

        if kind in ("text", "markdown", "json", "notebook", "prproj"):
            self._render_text_family(info)
            return

        if kind in ("archive", "office", "dmg"):
            self._render_archive(info)
            return

        # Fallback: try thumbnail (PDF fallback, PSD, AI, Blender, etc.) before binary card
        thumb = self._thumbnail_for_current(info)
        if thumb and self.image_view.set_image_path(thumb):
            self.stack.setCurrentIndex(self.pages["image"])
            return

        ext = info.get("ext") or "unknown"
        self.message_label.setText(
            f"No built-in preview for .{ext} ({_fmt_size(info.get('size', 0))}).\n\n"
            "Use 'Open in App', 'Quick Look', or 'Show in Finder' below to inspect this file."
        )
        self.stack.setCurrentIndex(self.pages["message"])

    def _render_media(self, info: dict[str, Any]) -> None:
        path = Path(info["path"])
        kind = info["kind"]
        self.media_fallback.clear_image()
        if self._media_player is not None:
            if self.video_widget is not None:
                self.video_widget.setVisible(kind == "video")
            self.media_fallback.setVisible(kind == "audio")
            if kind == "audio":
                self.media_fallback.setText(f"Audio file: {path.name}\nPress Play below to listen.")
            self.play_btn.setEnabled(True)
            self.media_slider.setEnabled(True)
            self.mute_btn.setEnabled(True)
            self.media_slider.setRange(0, 0)
            self.media_time_lbl.setText("00:00 / 00:00")
            self._media_player.setSource(QUrl.fromLocalFile(str(path)))
            self.stack.setCurrentIndex(self.pages["media"])
            return

        # Headless or no QtMultimedia: show thumbnail frame if available
        thumb = self._thumbnail_for_current(info)
        if thumb and self.media_fallback.set_image_path(thumb):
            self.media_fallback.setVisible(True)
        else:
            self.media_fallback.setVisible(True)
            self.media_fallback.setText(
                f"{kind.title()} preview unavailable in-app.\nClick 'Open in App' or 'Quick Look' below to play {path.name}."
            )
        self.stack.setCurrentIndex(self.pages["media"])

    def _render_csv(self, info: dict[str, Any]) -> None:
        headers = info.get("headers") or []
        rows = info.get("rows") or []
        cols = max([len(headers), *(len(r) for r in rows)], default=0)
        self.csv_table.clear()
        self.csv_table.setColumnCount(cols)
        self.csv_table.setRowCount(len(rows))
        if headers:
            self.csv_table.setHorizontalHeaderLabels([str(h) for h in headers] + [""] * (cols - len(headers)))
        for r_idx, row in enumerate(rows):
            for c_idx, val in enumerate(row):
                self.csv_table.setItem(r_idx, c_idx, QTableWidgetItem(str(val)))
        trunc = info.get("truncated")
        self.csv_notice.setVisible(bool(trunc))
        if trunc:
            self.csv_notice.setText("Showing first 100 rows. Click 'Open in App' to view the complete table.")
        self.stack.setCurrentIndex(self.pages["csv"])

    def _render_text_family(self, info: dict[str, Any]) -> None:
        kind = info["kind"]
        self.text_notice.setVisible(False)
        if kind == "markdown":
            self.text_browser.setFont(self.font())
            self.text_browser.setMarkdown(info.get("text", ""))
        elif kind == "notebook":
            lines = [
                f"Jupyter Notebook: {info.get('total_cells', 0)} cells "
                f"({info.get('cells_with_output', 0)} with outputs)\n"
            ]
            for idx, cell in enumerate(info.get("cells") or [], 1):
                badge = " [has output]" if cell["has_outputs"] else ""
                lines.append(f"--- Cell {idx} ({cell['cell_type']}){badge} ---")
                lines.append(cell["source"].rstrip())
                lines.append("")
            self.text_browser.setFont(QFont("Menlo", 11))
            self.text_browser.setPlainText("\n".join(lines))
        elif kind == "prproj":
            seqs = info.get("sequences") or []
            refs = info.get("media_refs") or []
            lines = ["Premiere Pro Project Summary (read-only)", ""]
            lines.append(f"Sequences ({len(seqs)}): " + (", ".join(seqs) if seqs else "none detected"))
            lines.append("")
            lines.append(f"Referenced media ({len(refs)}):")
            lines.extend(f"  - {m}" for m in refs)
            self.text_browser.setFont(QFont("Menlo", 11))
            self.text_browser.setPlainText("\n".join(lines))
        else:
            self.text_browser.setFont(QFont("Menlo", 11))
            self.text_browser.setPlainText(info.get("text", ""))

        if info.get("truncated"):
            self.text_notice.setText("Showing first 64 KB. Click 'Open in App' for the full file.")
            self.text_notice.setVisible(True)
        self.stack.setCurrentIndex(self.pages["text"])

    def _render_archive(self, info: dict[str, Any]) -> None:
        kind = info["kind"]
        self.archive_table.setRowCount(0)
        self.archive_member_preview.clear()
        self.extract_open_btn.setEnabled(False)
        self.inspect_dmg_btn.setVisible(kind == "dmg" and sys.platform == "darwin")

        if kind == "dmg":
            self.archive_summary.setText(
                f"macOS Disk Image ({_fmt_size(info.get('size', 0))}). "
                "Click 'Inspect DMG (Read-Only)' to view contents safely without installing."
            )
            self.stack.setCurrentIndex(self.pages["archive"])
            return

        if kind == "office":
            self.archive_summary.setText(
                f"Office document (.{info.get('format')}) — {info.get('total_entries', 0)} internal parts"
            )
            if info.get("text"):
                self.archive_member_preview.setPlainText(info["text"])
        else:
            self.archive_summary.setText(
                f"{info.get('format', 'archive').upper()} archive — {info.get('total_entries', 0)} entries "
                f"({_fmt_size(info.get('total_uncompressed', 0))} uncompressed)"
            )
        self._populate_archive_rows(info.get("entries") or [])
        self.stack.setCurrentIndex(self.pages["archive"])

    def _populate_archive_rows(self, entries: list[dict[str, Any]]) -> None:
        self.archive_table.setRowCount(0)
        for e in entries:
            row = self.archive_table.rowCount()
            self.archive_table.insertRow(row)
            name_item = QTableWidgetItem(e["name"])
            name_item.setData(Qt.ItemDataRole.UserRole, bool(e.get("is_dir")))
            self.archive_table.setItem(row, 0, name_item)
            self.archive_table.setItem(row, 1, QTableWidgetItem("Folder" if e.get("is_dir") else "File"))
            self.archive_table.setItem(row, 2, QTableWidgetItem("-" if e.get("is_dir") else _fmt_size(e.get("size", 0))))

    # -- media controls --------------------------------------------------
    def _stop_media(self) -> None:
        if self._media_player is not None:
            self._media_player.stop()
            self._media_player.setSource(QUrl())

    def _toggle_play(self) -> None:
        if self._media_player is None:
            return
        if self._media_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._media_player.pause()
        else:
            self._media_player.play()

    def _toggle_mute(self) -> None:
        if self._audio_output is None:
            return
        muted = not self._audio_output.isMuted()
        self._audio_output.setMuted(muted)
        self.mute_btn.setText("Unmute" if muted else "Mute")

    def _on_media_pos(self, pos: int) -> None:
        if not self._scrubbing:
            self.media_slider.setValue(pos)
        dur = self.media_slider.maximum()
        self.media_time_lbl.setText(f"{_fmt_time(pos)} / {_fmt_time(dur)}")

    def _on_media_dur(self, dur: int) -> None:
        self.media_slider.setRange(0, dur)
        self.media_time_lbl.setText(f"{_fmt_time(self.media_slider.value())} / {_fmt_time(dur)}")

    def _on_media_state(self, state) -> None:
        self.play_btn.setText("Pause" if state == QMediaPlayer.PlaybackState.PlayingState else "Play")

    def _on_media_error(self, _err, err_str: str) -> None:
        if self._current_file_id is None:
            return
        if self.video_widget is not None:
            self.video_widget.setVisible(False)
        self.media_fallback.setVisible(True)
        thumb = self._thumbnail_for_current(self._current_info or {})
        if not (thumb and self.media_fallback.set_image_path(thumb)):
            self.media_fallback.setText(
                f"In-app playback unavailable ({err_str or 'unsupported codec'}).\n"
                "Click 'Open in App' or 'Quick Look' below."
            )

    def _finish_scrub(self) -> None:
        self._scrubbing = False
        if self._media_player is not None:
            self._media_player.setPosition(self.media_slider.value())

    # -- archive & DMG interactions -------------------------------------
    def _selected_archive_entry(self) -> tuple[str, bool] | None:
        items = self.archive_table.selectedItems()
        if not items:
            return None
        first = self.archive_table.item(items[0].row(), 0)
        return first.text(), bool(first.data(Qt.ItemDataRole.UserRole))

    def _on_archive_entry_select(self) -> None:
        sel = self._selected_archive_entry()
        if sel is None or self._current_info is None:
            self.extract_open_btn.setEnabled(False)
            return
        name, is_dir = sel
        can_extract = bool(self._current_info.get("can_extract")) and self._current_info.get("kind") != "dmg"
        self.extract_open_btn.setEnabled(can_extract and not is_dir)
        if is_dir or self._current_info.get("kind") == "dmg":
            return
        if self._current_file_id is not None:
            res = self.catalog.preview_archive_member(self._current_file_id, name)
        else:
            res = preview_mod.read_archive_member(Path(self._current_info["path"]), name)
        if res.get("kind") == "text":
            self.archive_member_preview.setPlainText(res.get("text", ""))
        elif res.get("kind") == "image_bytes":
            self.archive_member_preview.setPlainText(f"Image entry ({len(res['data'])} bytes). Click 'Extract & Open Entry' to view.")
        elif res.get("kind") == "binary":
            self.archive_member_preview.setPlainText(f"Binary entry ({_fmt_size(res.get('size', 0))}). Click 'Extract & Open Entry' to open.")
        else:
            self.archive_member_preview.setPlainText(res.get("error", ""))

    def _inspect_dmg(self) -> None:
        if self._current_info is None:
            return
        if self._current_file_id is not None:
            res = self.catalog.inspect_dmg(self._current_file_id)
        else:
            res = preview_mod.inspect_dmg_contents(Path(self._current_info["path"]))
        if res.get("kind") == "dmg_contents":
            self.archive_summary.setText(
                f"DMG Volume '{res.get('volume_name')}' — {res.get('total_entries', 0)} top-level items (mounted read-only & unmounted safely)"
            )
            self._populate_archive_rows(res.get("entries") or [])
        else:
            QMessageBox.warning(self, "DMG inspection failed", res.get("error", "Could not inspect DMG."))

    def _extract_and_open_entry(self) -> None:
        sel = self._selected_archive_entry()
        if sel is None or self._current_info is None:
            return
        member_name, is_dir = sel
        if is_dir:
            return
        try:
            tag = f"extract_{self._current_file_id}" if self._current_file_id is not None else "extract_standalone"
            dest_root = Path(self._temp_dir.name) / tag
            if self._current_file_id is not None:
                extracted = self.catalog.extract_archive_member(self._current_file_id, member_name, dest_root)
            else:
                extracted = preview_mod.extract_archive_member(Path(self._current_info["path"]), member_name, dest_root)
            ok, msg = self.catalog.open_path_in_app(extracted, allow_executable=False)
            if not ok:
                self.catalog.reveal_path(extracted)
                self.statusMessage.emit(msg)
            else:
                self.statusMessage.emit(f"Extracted to temp and opened: {extracted.name}")
        except Exception as exc:
            QMessageBox.warning(self, "Extract failed", str(exc))

    # -- external actions ------------------------------------------------
    def _emit_classify(self, classification: str) -> None:
        if self._current_file_id is not None:
            self.classificationRequested.emit(self._current_file_id, classification)

    def _emit_mark_viewed(self) -> None:
        if self._current_file_id is not None:
            self.markViewedRequested.emit(self._current_file_id)

    def _emit_move(self, bucket: str) -> None:
        if self._current_file_id is not None:
            self.bucketMoveRequested.emit(self._current_file_id, bucket)

    def open_current_in_app(self) -> None:
        if self._current_info is None:
            return
        path = self._current_info["path"]
        allow_exec = False
        if self._current_info.get("is_executable"):
            ans = QMessageBox.question(
                self,
                "Open installer or executable?",
                f"'{Path(path).name}' is an executable or disk image.\n"
                "Open it anyway? (Tip: Use 'Show in Finder' or 'Inspect DMG' instead to stay read-only.)",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            allow_exec = True
        ok, msg = self.catalog.open_path_in_app(path, allow_executable=allow_exec)
        if not ok:
            QMessageBox.information(self, "Cannot open file", msg)
        else:
            self.statusMessage.emit(msg)

    def quick_look_current(self) -> None:
        if self._current_info is None:
            return
        ok, msg = self.catalog.quick_look_path(self._current_info["path"])
        if not ok:
            QMessageBox.information(self, "Quick Look unavailable", msg)
        else:
            self.statusMessage.emit(msg)

    def reveal_current(self) -> None:
        if self._current_info is None:
            return
        ok, msg = self.catalog.reveal_path(self._current_info["path"])
        if not ok:
            QMessageBox.information(self, "Cannot reveal file", msg)
        else:
            self.statusMessage.emit(msg)
