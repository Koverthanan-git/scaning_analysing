"""Safe file preview, container inspection, thumbnail generation, and native app launching.

Nothing in the cataloged archives is ever modified, moved, or silently executed.
"""
from __future__ import annotations

import csv
import ctypes
import ctypes.util
import gzip
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tarfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_TEXT_BYTES = 65_536
MAX_ARCHIVE_ENTRIES = 300
MAX_CSV_ROWS = 100

IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "bmp", "webp", "tiff", "tif", "ico"}
SVG_EXTS = {"svg"}
HEIC_EXTS = {"heic", "heif"}
VIDEO_EXTS = {"mp4", "mov", "m4v", "mkv", "avi", "webm"}
AUDIO_EXTS = {"mp3", "wav", "flac", "aac", "m4a", "ogg"}
PDF_EXTS = {"pdf"}
MARKDOWN_EXTS = {"md", "markdown"}
CSV_EXTS = {"csv", "tsv"}
JSON_EXTS = {"json"}
NOTEBOOK_EXTS = {"ipynb"}
ZIP_EXTS = {"zip", "jar", "apk", "ipa"}
TAR_SUFFIXES = (".tar", ".tgz", ".tar.gz", ".tar.bz2", ".tar.xz")
OFFICE_ZIP_EXTS = {"docx", "pptx", "xlsx"}
DMG_EXTS = {"dmg"}
EXECUTABLE_EXTS = {"exe", "msi", "dmg", "app", "pkg", "bat", "cmd", "sh", "command", "apk", "ipa", "jar"}
TEXT_EXTS = {
    "txt", "rst", "py", "js", "ts", "jsx", "tsx", "java", "c", "cpp", "h", "hpp",
    "cs", "go", "rs", "swift", "kt", "html", "css", "scss", "sql", "toml", "yaml",
    "yml", "log", "xml", "ini", "cfg", "conf", "r", "tex", "csv", "tsv", "md",
}


@dataclass(frozen=True)
class AppInfo:
    name: str
    path: str | None = None


def _safe_member_rel(member_name: str) -> Path | None:
    """Validate an archive member path against traversal (returns None if unsafe)."""
    cleaned = member_name.replace("\\", "/").lstrip("/")
    if not cleaned:
        return None
    parts = [p for p in cleaned.split("/") if p and p != "."]
    if not parts or any(p == ".." or ":" in p for p in parts):
        return None
    return Path(*parts)


def _is_tar_path(path: Path) -> bool:
    low = path.name.lower()
    return any(low.endswith(suf) for suf in TAR_SUFFIXES)


def _read_text_sample(path: Path, max_bytes: int = MAX_TEXT_BYTES) -> tuple[str, bool, bool]:
    """Return (text, truncated, is_binary)."""
    with open(path, "rb") as fh:
        raw = fh.read(max_bytes + 1)
    truncated = len(raw) > max_bytes
    if truncated:
        raw = raw[:max_bytes]
    if b"\x00" in raw[:1024]:
        return "", truncated, True
    return raw.decode("utf-8", errors="replace"), truncated, False


def _inspect_zip(path: Path, max_entries: int = MAX_ARCHIVE_ENTRIES) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    total_size = 0
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
        for info in infos:
            total_size += info.file_size
            if len(entries) < max_entries:
                entries.append({
                    "name": info.filename,
                    "size": info.file_size,
                    "is_dir": info.is_dir(),
                })
        return {
            "kind": "archive",
            "format": "zip",
            "entries": entries,
            "total_entries": len(infos),
            "total_uncompressed": total_size,
        }


def _inspect_tar(path: Path, max_entries: int = MAX_ARCHIVE_ENTRIES) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    total_size = 0
    total_entries = 0
    with tarfile.open(path, "r:*") as tf:
        for member in tf:
            total_entries += 1
            total_size += member.size
            if len(entries) < max_entries:
                entries.append({
                    "name": member.name,
                    "size": member.size,
                    "is_dir": member.isdir(),
                })
    return {
        "kind": "archive",
        "format": "tar",
        "entries": entries,
        "total_entries": total_entries,
        "total_uncompressed": total_size,
    }


def _extract_xml_text(xml_bytes: bytes, limit: int = 8000) -> str:
    root = ET.fromstring(xml_bytes)
    parts = [t.strip() for t in root.itertext() if t and t.strip()]
    text = " ".join(parts)
    return text[:limit]


def _inspect_office_zip(path: Path, ext: str) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    text_chunks: list[str] = []
    has_thumb = False
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
        for info in infos[:MAX_ARCHIVE_ENTRIES]:
            entries.append({"name": info.filename, "size": info.file_size, "is_dir": info.is_dir()})
        names = {i.filename for i in infos}
        has_thumb = any(n.lower() in ("docprops/thumbnail.jpeg", "docprops/thumbnail.jpg", "docprops/thumbnail.png") for n in names)
        targets: list[str] = []
        if ext == "docx" and "word/document.xml" in names:
            targets = ["word/document.xml"]
        elif ext == "pptx":
            targets = sorted(n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml"))[:15]
        elif ext == "xlsx" and "xl/sharedStrings.xml" in names:
            targets = ["xl/sharedStrings.xml"]
        for t in targets:
            try:
                txt = _extract_xml_text(zf.read(t))
                if txt:
                    if ext == "pptx":
                        text_chunks.append(f"[{Path(t).stem}] {txt}")
                    else:
                        text_chunks.append(txt)
            except (ET.ParseError, KeyError, zipfile.BadZipFile):
                continue
    return {
        "kind": "office",
        "format": ext,
        "entries": entries,
        "total_entries": len(infos),
        "text": "\n\n".join(text_chunks)[:MAX_TEXT_BYTES],
        "has_thumbnail": has_thumb,
    }


def _inspect_prproj(path: Path) -> dict[str, Any]:
    """Read Premiere Pro gzipped XML structure without modifying the file."""
    with gzip.open(path, "rb") as gz:
        raw = gz.read(512_000)
    root = ET.fromstring(raw)
    media_names: list[str] = []
    sequences: list[str] = []
    seen_m: set[str] = set()
    seen_s: set[str] = set()
    for elem in root.iter():
        tag = elem.tag.split("}")[-1]
        if tag in ("ActualMediaFilePath", "FilePath") and elem.text:
            name = Path(elem.text.strip()).name
            if name and name not in seen_m and len(media_names) < 40:
                seen_m.add(name)
                media_names.append(name)
        elif tag == "Sequence" and elem.attrib.get("ObjectUID"):
            for child in elem:
                if child.tag.split("}")[-1] == "Name" and child.text:
                    sname = child.text.strip()
                    if sname and sname not in seen_s and len(sequences) < 20:
                        seen_s.add(sname)
                        sequences.append(sname)
    return {"kind": "prproj", "sequences": sequences, "media_refs": media_names}


def inspect_file_preview(path: Path) -> dict[str, Any]:
    """Inspect a file read-only and return structured metadata + preview content for the center pane."""
    ext = path.suffix.lower().lstrip(".")
    base: dict[str, Any] = {
        "path": str(path),
        "name": path.name,
        "ext": ext,
        "is_executable": ext in EXECUTABLE_EXTS,
        "can_extract": False,
    }
    if not path.exists():
        return {**base, "kind": "missing", "size": 0, "error": "File does not exist on disk."}
    try:
        st = path.stat()
        base["size"] = st.st_size
        base["mtime"] = int(st.st_mtime)
    except OSError as exc:
        return {**base, "kind": "error", "size": 0, "error": str(exc)}

    try:
        if ext in IMAGE_EXTS:
            return {**base, "kind": "image"}
        if ext in SVG_EXTS:
            return {**base, "kind": "svg"}
        if ext in HEIC_EXTS:
            return {**base, "kind": "heic"}
        if ext in VIDEO_EXTS:
            return {**base, "kind": "video"}
        if ext in AUDIO_EXTS:
            return {**base, "kind": "audio"}
        if ext in PDF_EXTS:
            return {**base, "kind": "pdf"}
        if ext in DMG_EXTS:
            return {**base, "kind": "dmg", "can_extract": sys.platform == "darwin"}
        if ext in OFFICE_ZIP_EXTS:
            return {**base, "can_extract": True, **_inspect_office_zip(path, ext)}
        if ext in ZIP_EXTS:
            return {**base, "can_extract": True, **_inspect_zip(path)}
        if _is_tar_path(path):
            return {**base, "can_extract": True, **_inspect_tar(path)}
        if ext == "prproj":
            try:
                return {**base, **_inspect_prproj(path)}
            except (OSError, ET.ParseError, gzip.BadGzipFile, EOFError):
                return {**base, "kind": "binary"}
        if ext in NOTEBOOK_EXTS:
            nb = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            raw_cells = nb.get("cells", [])
            cells = []
            for c in raw_cells[:60]:
                src = c.get("source", "")
                if isinstance(src, list):
                    src = "".join(src)
                cells.append({
                    "cell_type": c.get("cell_type", "code"),
                    "source": str(src)[:2000],
                    "has_outputs": bool(c.get("outputs")),
                })
            return {
                **base,
                "kind": "notebook",
                "cells": cells,
                "total_cells": len(raw_cells),
                "cells_with_output": sum(1 for c in raw_cells if c.get("outputs")),
            }
        if ext in CSV_EXTS:
            txt, truncated, is_bin = _read_text_sample(path)
            if is_bin:
                return {**base, "kind": "binary"}
            delim = "\t" if ext == "tsv" else ","
            norm = txt.replace("\r\n", "\n").replace("\r", "\n")
            try:
                rows = list(csv.reader(io.StringIO(norm, newline=""), delimiter=delim))
            except csv.Error:
                return {**base, "kind": "text", "text": txt, "truncated": truncated}
            headers = rows[0] if rows else []
            body = rows[1 : MAX_CSV_ROWS + 1] if len(rows) > 1 else []
            return {**base, "kind": "csv", "headers": headers, "rows": body, "truncated": truncated or len(rows) > MAX_CSV_ROWS + 1}
        if ext in JSON_EXTS:
            txt, truncated, is_bin = _read_text_sample(path)
            if is_bin:
                return {**base, "kind": "binary"}
            if not truncated:
                try:
                    txt = json.dumps(json.loads(txt), indent=2, ensure_ascii=False)
                except ValueError:
                    pass
            return {**base, "kind": "json", "text": txt, "truncated": truncated}
        if ext in MARKDOWN_EXTS:
            txt, truncated, is_bin = _read_text_sample(path)
            if is_bin:
                return {**base, "kind": "binary"}
            return {**base, "kind": "markdown", "text": txt, "truncated": truncated}
        if ext in TEXT_EXTS or path.name.lower().startswith("readme"):
            txt, truncated, is_bin = _read_text_sample(path)
            if is_bin:
                return {**base, "kind": "binary"}
            return {**base, "kind": "text", "text": txt, "truncated": truncated}
        if ext in EXECUTABLE_EXTS:
            return {**base, "kind": "executable"}
        return {**base, "kind": "binary"}
    except (OSError, ValueError, zipfile.BadZipFile, tarfile.TarError) as exc:
        return {**base, "kind": "error", "error": str(exc)}


def read_archive_member(archive_path: Path, member_name: str, max_bytes: int = MAX_TEXT_BYTES) -> dict[str, Any]:
    """Read a single archive entry in memory for quick preview without extracting to disk."""
    if _safe_member_rel(member_name) is None:
        return {"kind": "error", "error": "Unsafe archive member path."}
    try:
        if archive_path.suffix.lower().lstrip(".") in ZIP_EXTS | OFFICE_ZIP_EXTS:
            with zipfile.ZipFile(archive_path) as zf:
                with zf.open(member_name) as fh:
                    raw = fh.read(max_bytes + 1)
        elif _is_tar_path(archive_path):
            with tarfile.open(archive_path, "r:*") as tf:
                fh = tf.extractfile(member_name)
                if fh is None:
                    return {"kind": "dir", "name": member_name}
                with fh:
                    raw = fh.read(max_bytes + 1)
        else:
            return {"kind": "error", "error": "Unsupported archive format."}
    except (OSError, KeyError, zipfile.BadZipFile, tarfile.TarError) as exc:
        return {"kind": "error", "error": str(exc)}

    truncated = len(raw) > max_bytes
    if truncated:
        raw = raw[:max_bytes]
    ext = Path(member_name).suffix.lower().lstrip(".")
    if ext in IMAGE_EXTS:
        return {"kind": "image_bytes", "name": Path(member_name).name, "data": raw}
    if b"\x00" in raw[:1024]:
        return {"kind": "binary", "name": Path(member_name).name, "size": len(raw)}
    return {
        "kind": "text",
        "name": Path(member_name).name,
        "text": raw.decode("utf-8", errors="replace"),
        "truncated": truncated,
    }


def extract_archive_member(archive_path: Path, member_name: str, dest_dir: Path) -> Path:
    """Safely extract one file from an archive into a temporary directory (never into the archive)."""
    rel = _safe_member_rel(member_name)
    if rel is None:
        raise ValueError(f"unsafe archive member path: {member_name}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = (dest_dir / rel).resolve()
    root_resolved = dest_dir.resolve()
    if root_resolved != target and root_resolved not in target.parents:
        raise ValueError(f"path escapes destination directory: {member_name}")
    target.parent.mkdir(parents=True, exist_ok=True)

    ext = archive_path.suffix.lower().lstrip(".")
    if ext in ZIP_EXTS | OFFICE_ZIP_EXTS:
        with zipfile.ZipFile(archive_path) as zf:
            info = zf.getinfo(member_name)
            if info.is_dir():
                raise ValueError("cannot extract a directory entry as a file")
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
        return target
    if _is_tar_path(archive_path):
        with tarfile.open(archive_path, "r:*") as tf:
            member = tf.getmember(member_name)
            if not member.isfile():
                raise ValueError("can only extract regular files safely")
            src = tf.extractfile(member)
            if src is None:
                raise ValueError("empty archive entry")
            with src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
        return target
    raise ValueError(f"unsupported archive format: {archive_path.name}")


def inspect_dmg_contents(dmg_path: Path, timeout: int = 20) -> dict[str, Any]:
    """macOS only: attach a .dmg read-only to a temporary mount, list entries, and immediately detach."""
    if sys.platform != "darwin":
        return {"kind": "error", "error": "DMG inspection is only available on macOS."}
    import tempfile

    mount_root = Path(tempfile.mkdtemp(prefix="catlog_dmg_"))
    mount_point: str | None = None
    try:
        proc = subprocess.run(
            ["hdiutil", "attach", "-readonly", "-nobrowse", "-plist", "-mountrandom", str(mount_root), str(dmg_path)],
            capture_output=True,
            timeout=timeout,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip() or "hdiutil attach failed"
            return {"kind": "error", "error": err}
        data = plistlib.loads(proc.stdout)
        mounts = [e.get("mount-point") for e in data.get("system-entities", []) if e.get("mount-point")]
        if not mounts:
            return {"kind": "error", "error": "No readable volume found inside disk image."}
        mount_point = mounts[0]
        entries: list[dict[str, Any]] = []
        for entry in sorted(Path(mount_point).iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if entry.name.startswith("."):
                continue
            try:
                size = 0 if entry.is_dir() else entry.stat().st_size
            except OSError:
                size = 0
            entries.append({"name": entry.name, "size": size, "is_dir": entry.is_dir()})
        return {
            "kind": "dmg_contents",
            "volume_name": Path(mount_point).name,
            "entries": entries,
            "total_entries": len(entries),
        }
    except (OSError, subprocess.TimeoutExpired, plistlib.InvalidFileException) as exc:
        return {"kind": "error", "error": str(exc)}
    finally:
        if mount_point:
            try:
                subprocess.run(["hdiutil", "detach", mount_point], capture_output=True, timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    subprocess.run(["hdiutil", "detach", mount_point, "-force"], capture_output=True, timeout=10)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        shutil.rmtree(mount_root, ignore_errors=True)


def generate_thumbnail(path: Path, out_dir: Path, size: int = 720) -> Path | None:
    """Create a read-only visual thumbnail in ``out_dir`` without altering the source file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = path.suffix.lower().lstrip(".")

    if ext in OFFICE_ZIP_EXTS:
        try:
            with zipfile.ZipFile(path) as zf:
                for cand in ("docprops/thumbnail.jpeg", "docprops/thumbnail.jpg", "docprops/thumbnail.png"):
                    for name in zf.namelist():
                        if name.lower() == cand:
                            dest = out_dir / f"{path.name}_thumb{Path(name).suffix.lower()}"
                            dest.write_bytes(zf.read(name))
                            return dest
        except (OSError, zipfile.BadZipFile):
            pass

    if sys.platform == "darwin" and shutil.which("qlmanage"):
        try:
            res = subprocess.run(
                ["qlmanage", "-t", "-s", str(size), "-o", str(out_dir), str(path)],
                capture_output=True,
                timeout=6,
            )
            thumb = out_dir / f"{path.name}.png"
            if res.returncode == 0 and thumb.exists() and thumb.stat().st_size > 0:
                return thumb
        except (OSError, subprocess.TimeoutExpired):
            pass

    if sys.platform == "darwin" and ext in HEIC_EXTS and shutil.which("sips"):
        dest = out_dir / f"{path.stem}.png"
        try:
            res = subprocess.run(
                ["sips", "-s", "format", "png", "-Z", str(size), str(path), "--out", str(dest)],
                capture_output=True,
                timeout=8,
            )
            if res.returncode == 0 and dest.exists():
                return dest
        except (OSError, subprocess.TimeoutExpired):
            pass

    if ext in VIDEO_EXTS and shutil.which("ffmpeg"):
        dest = out_dir / f"{path.stem}_frame.png"
        for seek in ("00:00:01", "00:00:00"):
            try:
                res = subprocess.run(
                    ["ffmpeg", "-y", "-ss", seek, "-i", str(path), "-frames:v", "1", str(dest)],
                    capture_output=True,
                    timeout=8,
                )
                if res.returncode == 0 and dest.exists() and dest.stat().st_size > 0:
                    return dest
            except (OSError, subprocess.TimeoutExpired):
                break
    return None


_MACOS_LS: tuple[Any, Any] | None = None


def _get_macos_ls() -> tuple[Any, Any] | None:
    global _MACOS_LS
    if _MACOS_LS is not None:
        return _MACOS_LS
    try:
        cf_lib = ctypes.util.find_library("CoreFoundation")
        cs_lib = ctypes.util.find_library("CoreServices")
        if not cf_lib or not cs_lib:
            return None
        cf = ctypes.CDLL(cf_lib)
        cs = ctypes.CDLL(cs_lib)
        cf.CFURLCreateFromFileSystemRepresentation.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_bool]
        cf.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
        cf.CFURLGetFileSystemRepresentation.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_char_p, ctypes.c_long]
        cf.CFURLGetFileSystemRepresentation.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None
        cs.LSCopyDefaultApplicationURLForURL.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
        cs.LSCopyDefaultApplicationURLForURL.restype = ctypes.c_void_p
        _MACOS_LS = (cf, cs)
        return _MACOS_LS
    except OSError:
        return None


def _macos_default_app(path: Path) -> AppInfo | None:
    libs = _get_macos_ls()
    if libs is None:
        return None
    cf, cs = libs

    encoded = str(path).encode("utf-8")
    url = cf.CFURLCreateFromFileSystemRepresentation(None, encoded, len(encoded), False)
    if not url:
        return None
    err = ctypes.c_void_p()
    app_url = None
    try:
        app_url = cs.LSCopyDefaultApplicationURLForURL(url, 0xFFFFFFFF, ctypes.byref(err))
        if not app_url:
            return None
        buf = ctypes.create_string_buffer(4096)
        if not cf.CFURLGetFileSystemRepresentation(app_url, True, buf, len(buf)):
            return None
        app_path = buf.value.decode("utf-8", errors="replace")
        return AppInfo(name=Path(app_path).stem, path=app_path)
    finally:
        if app_url:
            cf.CFRelease(app_url)
        if err.value:
            cf.CFRelease(err.value)
        cf.CFRelease(url)


def _linux_default_app(path: Path) -> AppInfo | None:
    if not shutil.which("xdg-mime"):
        return None
    try:
        mt = subprocess.run(["xdg-mime", "query", "filetype", str(path)], capture_output=True, text=True, timeout=3)
        mime = mt.stdout.strip()
        if mt.returncode != 0 or not mime:
            return None
        df = subprocess.run(["xdg-mime", "query", "default", mime], capture_output=True, text=True, timeout=3)
        desktop = df.stdout.strip()
        if df.returncode != 0 or not desktop:
            return None
        return AppInfo(name=desktop.removesuffix(".desktop"), path=desktop)
    except (OSError, subprocess.TimeoutExpired):
        return None


def find_default_app(path: Path) -> AppInfo | None:
    """Detect whether an application is installed/registered on this OS for ``path``."""
    if not path.exists():
        return None
    if sys.platform == "darwin":
        return _macos_default_app(path)
    if sys.platform.startswith("linux"):
        return _linux_default_app(path)
    return None


def open_in_app(path: Path, allow_executable: bool = False) -> tuple[bool, str]:
    """Open ``path`` in its registered desktop application. Blocks executables unless confirmed."""
    if not path.exists():
        return False, f"File not found: {path}"
    ext = path.suffix.lower().lstrip(".")
    if ext in EXECUTABLE_EXTS and not allow_executable:
        return False, f"'.{ext}' is an installer or executable. Use Reveal in Folder instead."
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, f"Opened {path.name}"
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
            return True, f"Opened {path.name}"
        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, f"Opened {path.name}"
        return False, "No system file opener (xdg-open) available."
    except OSError as exc:
        return False, str(exc)


def quick_look(path: Path) -> tuple[bool, str]:
    """Launch macOS native Quick Look preview window for ``path``."""
    if sys.platform != "darwin" or not shutil.which("qlmanage"):
        return False, "Quick Look is only available on macOS."
    if not path.exists():
        return False, f"File not found: {path}"
    try:
        subprocess.Popen(["qlmanage", "-p", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, f"Quick Look opened for {path.name}"
    except OSError as exc:
        return False, str(exc)


def reveal_in_folder(path: Path) -> tuple[bool, str]:
    """Highlight ``path`` in Finder / Explorer / file manager without executing it."""
    if not path.exists():
        return False, f"File not found: {path}"
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, f"Revealed {path.name} in Finder"
        if os.name == "nt":
            subprocess.Popen(["explorer", f"/select,{path}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, f"Revealed {path.name} in Explorer"
        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", str(path.parent)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, f"Opened folder for {path.name}"
        return False, "No file manager launcher available."
    except OSError as exc:
        return False, str(exc)
