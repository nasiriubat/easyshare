"""Upload validation and private immutable storage.

Uploads are streamed to a private staging directory, validated, then moved into place
with one atomic rename. User-supplied names never become filesystem paths outside the
version's own bundle directory, and nothing here is reachable from a public URL.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import struct
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Optional

from PIL import Image

from ..config import Config
from ..models import ARTIFACT_KINDS
from . import ValidationError

MIB = 1024 * 1024
MAX_ZIP_ENTRIES = 2000
MAX_UNCOMPRESSED = 500 * MIB
MAX_RATIO = 100
MAX_IMAGE_PIXELS = 50_000_000
CHUNK = 64 * 1024

IMAGE_TYPES = {
    ".png": ("PNG", "image/png"),
    ".jpg": ("JPEG", "image/jpeg"),
    ".jpeg": ("JPEG", "image/jpeg"),
    ".webp": ("WEBP", "image/webp"),
    ".gif": ("GIF", "image/gif"),
}
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"   # older Office files (.doc, .xls, .ppt)
EBML_MAGIC = b"\x1a\x45\xdf\xa3"                    # WebM (and Matroska)
BINARY_MAGIC = (b"PK\x03\x04", b"%PDF", b"MZ", b"\x7fELF", b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"\xca\xfe\xba\xbe",
                OLE_MAGIC, EBML_MAGIC)
SERVER_EXECUTABLE = {
    ".php", ".phtml", ".php5", ".py", ".pyc", ".cgi", ".pl", ".rb", ".sh", ".bash", ".exe", ".dll", ".so",
    ".jsp", ".jspx", ".asp", ".aspx", ".bat", ".cmd", ".com", ".msi", ".jar", ".war", ".htaccess",
}
NESTED_ARCHIVES = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar"}
IGNORED_ENTRIES = re.compile(r"(^|/)(__MACOSX/|\.DS_Store$|Thumbs\.db$)")

# Every repeat is bounded (\s{0,16}; [^<>]{1,1024}, so one tag cannot run into the next) and
# no two unbounded repeats sit side by side, so a hostile file cannot make these searches slow.
# scan_compatibility also reads only the start of each file (SCAN_BYTES).
WARNING_PATTERNS = [
    ("external", re.compile(r"""(?:src|href)\s{0,16}=\s{0,16}["']?\s{0,16}(?:https?:)?//""", re.I)),
    ("external", re.compile(r"""@import\s{1,16}(?:url\()?["']?(?:https?:)?//|url\(\s{0,16}["']?(?:https?:)?//""", re.I)),
    ("module", re.compile(r"""<script\b[^<>]{1,1024}?\btype\s{0,16}=\s{0,16}["']?module""", re.I)),
    ("storage", re.compile(r"\b(?:localStorage|sessionStorage|indexedDB|document\.cookie)\b")),
    ("network", re.compile(r"\b(?:fetch\s{0,16}\(|XMLHttpRequest|WebSocket\s{0,16}\(|EventSource\s{0,16}\()")),
    ("worker", re.compile(r"\b(?:serviceWorker|new\s{1,16}(?:Shared)?Worker\s{0,16}\()")),
    ("form", re.compile(r"<form\b", re.I)),
    ("eval", re.compile(r"\b(?:eval\s{0,16}\(|new\s{1,16}Function\s{0,16}\()")),
]
SCAN_BYTES = 256 * 1024


@dataclass
class Ingested:
    kind: str
    mime: str
    original_name: str
    size_bytes: int
    sha256: str
    storage_key: str
    entry_path: Optional[str] = None
    preview_state: str = "ready"
    warnings: list[str] = field(default_factory=list)

    @property
    def warnings_json(self) -> Optional[str]:
        return json.dumps(self.warnings) if self.warnings else None


def blob_root(cfg: Config) -> Path:
    return cfg.data_dir / "blobs"


def version_dir(cfg: Config, storage_key: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", storage_key):
        raise ValueError("bad storage key")
    return blob_root(cfg) / storage_key[:2] / storage_key


def _private_dir(path: Path) -> Path:
    """Create a directory readable only by the service account."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def clean_name(filename: str) -> str:
    """Display name only. Strips any path and control characters."""
    name = PurePosixPath(filename.replace("\\", "/")).name
    name = "".join(ch for ch in unicodedata.normalize("NFC", name) if ch.isprintable()).strip()
    return name[:255] or "upload"


def ingest(cfg: Config, filename: str, stream: BinaryIO, entry_path: Optional[str] = None) -> Ingested:
    """Validate an upload and store it. Raises ValidationError; leaves nothing behind on failure."""
    name = clean_name(filename)
    ext = PurePosixPath(name).suffix.lower()
    key = secrets.token_hex(16)
    staging = _private_dir(cfg.data_dir / "staging") / key
    staging.mkdir(mode=0o700)
    try:
        original = staging / "original"
        size, digest = _write_stream(stream, original, cfg.max_upload_mb * MIB)
        if size == 0:
            raise ValidationError("upload.error.empty")
        result = Ingested(kind="", mime="", original_name=name, size_bytes=size, sha256=digest, storage_key=key)
        _classify(result, ext, original, staging, entry_path)
        if result.kind == "docx":
            result.preview_state = "pending" if cfg.docx_preview else "unsupported"
        if result.kind in ("html", "site"):
            result.warnings = scan_compatibility(staging / "bundle")
        final = version_dir(cfg, key)
        _private_dir(blob_root(cfg))
        _private_dir(final.parent)
        staging.rename(final)
        return result
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _write_stream(stream: BinaryIO, dest: Path, limit: int) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with open(dest, "wb") as out:
        while True:
            chunk = stream.read(CHUNK)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                raise ValidationError("upload.error.too_large", limit=limit // MIB)
            digest.update(chunk)
            out.write(chunk)
    return size, digest.hexdigest()


def _classify(result: Ingested, ext: str, original: Path, staging: Path, entry_path: Optional[str]) -> None:
    with open(original, "rb") as handle:
        head = handle.read(4096)

    if ext in (".html", ".htm"):
        if head.startswith(BINARY_MAGIC) or b"\x00" in head:
            raise ValidationError("upload.error.mismatch")
        bundle = staging / "bundle"
        bundle.mkdir()
        shutil.copyfile(original, bundle / "index.html")
        result.kind, result.mime, result.entry_path = "html", "text/html", "index.html"
    elif ext == ".zip":
        if not zipfile.is_zipfile(original):
            raise ValidationError("upload.error.mismatch")
        files = extract_site(original, staging / "bundle")
        result.kind, result.mime = "site", "application/zip"
        result.entry_path = _pick_entry(files, entry_path)
    elif ext == ".pdf":
        if not head.startswith(b"%PDF-"):
            raise ValidationError("upload.error.mismatch")
        result.kind, result.mime = "pdf", "application/pdf"
    elif ext == ".docx":
        _check_ooxml(original, "word/document.xml")
        result.kind = "docx"
        result.mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        result.preview_state = "unsupported"
    elif ext in OFFICE_TYPES:
        # Excel and PowerPoint are never opened by the server or shown in a page: download only.
        part, mime = OFFICE_TYPES[ext]
        _check_ooxml(original, part)
        result.kind, result.mime, result.preview_state = "office", mime, "unsupported"
    elif ext in OLD_OFFICE_TYPES:
        # Older Word, Excel and PowerPoint files: download only. The Word converter only
        # takes .docx, so a .doc is never previewed either.
        streams, mime = OLD_OFFICE_TYPES[ext]
        _check_ole(original, streams)
        result.kind, result.mime, result.preview_state = "office", mime, "unsupported"
    elif ext in OPENDOCUMENT_TYPES:
        # LibreOffice / OpenDocument files: download only, never opened by the server.
        mime = OPENDOCUMENT_TYPES[ext]
        _check_opendocument(original, mime)
        result.kind, result.mime, result.preview_state = "office", mime, "unsupported"
    elif ext in VIDEO_TYPES and "video" in ARTIFACT_KINDS:
        # Download only: the server never decodes a video. The upload size limit applies as for any file.
        check, mime = VIDEO_TYPES[ext]
        if not check(head):
            raise ValidationError("upload.error.mismatch")
        result.kind, result.mime, result.preview_state = "video", mime, "unsupported"
    elif ext in TEXT_TYPES:
        _check_text(original)
        result.kind, result.mime = "text", TEXT_TYPES[ext]
        # Shown as escaped text by the content host; a very large file is download only.
        result.preview_state = "ready" if result.size_bytes <= MAX_TEXT_PREVIEW else "unsupported"
    elif ext in IMAGE_TYPES:
        fmt, mime = IMAGE_TYPES[ext]
        _check_image(original, fmt)
        result.kind, result.mime = "image", mime
    else:
        raise ValidationError("upload.error.type")


def _check_image(path: Path, expected_format: str) -> None:
    try:
        with Image.open(path) as image:
            if image.format != expected_format:
                raise ValidationError("upload.error.mismatch")
            width, height = image.size
            if width * height > MAX_IMAGE_PIXELS:
                raise ValidationError("upload.error.image_too_large")
            image.verify()
    except ValidationError:
        raise
    except Exception as exc:  # Pillow raises many types for malformed input
        raise ValidationError("upload.error.mismatch") from exc


OFFICE_TYPES = {
    ".xlsx": ("xl/workbook.xml", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ".pptx": ("ppt/presentation.xml", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
}
OLD_OFFICE_TYPES = {
    # The stream that names the type inside the compound file, and the type sent with downloads.
    ".doc": (("WordDocument",), "application/msword"),
    ".xls": (("Workbook", "Book"), "application/vnd.ms-excel"),
    ".ppt": (("PowerPoint Document",), "application/vnd.ms-powerpoint"),
}
OLE_MACRO_STREAMS = {"macros", "_vba_project_cur", "vba", "_vba_project"}
OPENDOCUMENT_TYPES = {
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".odp": "application/vnd.oasis.opendocument.presentation",
}
TEXT_TYPES = {".csv": "text/csv", ".txt": "text/plain", ".md": "text/markdown"}
MAX_TEXT_PREVIEW = 2 * 1024 * 1024


def _check_text(path: Path) -> None:
    """Text has no zero bytes and does not start like a known binary format."""
    with open(path, "rb") as handle:
        head = handle.read(8)
        if head.startswith(BINARY_MAGIC):
            raise ValidationError("upload.error.mismatch")
        handle.seek(0)
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            if b"\x00" in chunk:
                raise ValidationError("upload.error.mismatch")


def _check_ooxml(path: Path, main_part: str) -> None:
    """A Word, Excel or PowerPoint file: a ZIP with the part that names its type, no macros, sane size."""
    if not zipfile.is_zipfile(path):
        raise ValidationError("upload.error.mismatch")
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        if main_part not in names or "[Content_Types].xml" not in names:
            raise ValidationError("upload.error.mismatch")
        if any(n.lower().endswith("vbaproject.bin") for n in names):
            raise ValidationError("upload.error.macros")
        if sum(i.file_size for i in archive.infolist()) > MAX_UNCOMPRESSED:
            raise ValidationError("upload.error.zip_too_large")


def _check_opendocument(path: Path, mime: str) -> None:
    """An OpenDocument file: a ZIP whose "mimetype" entry names exactly this type, with its
    content and manifest, no macros, sane size."""
    if not zipfile.is_zipfile(path):
        raise ValidationError("upload.error.mismatch")
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        if not {"mimetype", "content.xml", "META-INF/manifest.xml"} <= names:
            raise ValidationError("upload.error.mismatch")
        if archive.getinfo("mimetype").file_size > 200 or archive.read("mimetype").strip() != mime.encode():
            raise ValidationError("upload.error.mismatch")
        if any(n.startswith(("Basic/", "Scripts/")) for n in names):
            raise ValidationError("upload.error.macros")
        if sum(i.file_size for i in archive.infolist()) > MAX_UNCOMPRESSED:
            raise ValidationError("upload.error.zip_too_large")


def ole_stream_names(path: Path) -> set[str]:
    """Names of the streams and storages in an OLE2 compound file (older Office formats),
    read from its directory without opening any stream. Raises ValidationError when the
    file is not a well-formed compound file."""
    def bad() -> ValidationError:
        return ValidationError("upload.error.mismatch")

    size = path.stat().st_size
    with open(path, "rb") as handle:
        header = handle.read(512)
        if len(header) < 512 or not header.startswith(OLE_MAGIC):
            raise bad()
        shift = struct.unpack_from("<H", header, 30)[0]
        if shift not in (9, 12):
            raise bad()
        sector = 1 << shift
        first_dir, first_difat, difat_count = (struct.unpack_from("<i", header, off)[0] for off in (48, 68, 72))
        max_sectors = size // sector + 1

        def read_sector(number: int) -> bytes:
            if not 0 <= number < max_sectors:
                raise bad()
            handle.seek((number + 1) * sector)
            data = handle.read(sector)
            if len(data) != sector:
                raise bad()
            return data

        # Where the allocation table lives: 109 places in the header, then a chain of extra sectors.
        fat_sectors = [n for n in struct.unpack_from("<109i", header, 76) if n >= 0]
        nxt, hops = first_difat, 0
        while nxt >= 0 and hops < max(difat_count, 0) and hops < max_sectors:
            entries = struct.unpack(f"<{sector // 4}i", read_sector(nxt))
            fat_sectors += [n for n in entries[:-1] if n >= 0]
            nxt, hops = entries[-1], hops + 1
        per_sector = sector // 4

        def next_in_chain(number: int) -> int:
            """The allocation-table entry for one sector, read only when needed."""
            if number // per_sector >= len(fat_sectors):
                raise bad()
            return struct.unpack_from("<i", read_sector(fat_sectors[number // per_sector]), (number % per_sector) * 4)[0]

        names: set[str] = set()
        current, seen = first_dir, set()
        while current >= 0:   # negative values mark the end of the chain
            if current in seen or len(seen) > max_sectors:
                raise bad()
            seen.add(current)
            data = read_sector(current)
            for offset in range(0, sector, 128):
                length = struct.unpack_from("<H", data, offset + 64)[0]
                if 2 <= length <= 64 and length % 2 == 0 and data[offset + 66] in (1, 2):   # storage or stream
                    names.add(data[offset:offset + length - 2].decode("utf-16-le", errors="replace"))
            current = next_in_chain(current)
        if not names:
            raise bad()
        return names


def _check_ole(path: Path, streams: tuple[str, ...]) -> None:
    """An older Word, Excel or PowerPoint file: a compound file holding that program's main
    stream (so a .doc renamed to .xls is refused), and no macro project."""
    names = {name.lower() for name in ole_stream_names(path)}
    if not any(stream.lower() in names for stream in streams):
        raise ValidationError("upload.error.mismatch")
    if names & OLE_MACRO_STREAMS:
        raise ValidationError("upload.error.macros")


# Image formats that use the same "ftyp" box as MP4 and QuickTime video.
_IMAGE_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1", b"avif", b"avis", b"crx "}


def _ftyp_brands(head: bytes) -> Optional[set[bytes]]:
    """Major and compatible brands of an ISO media file (MP4, QuickTime), or None when the
    file does not start with an "ftyp" box."""
    if len(head) < 16 or head[4:8] != b"ftyp":
        return None
    box = struct.unpack_from(">I", head, 0)[0]
    if not 16 <= box <= len(head) or box % 4:
        return None
    return {head[8:12]} | {head[i:i + 4] for i in range(16, box, 4)}


def _is_mp4(head: bytes) -> bool:
    brands = _ftyp_brands(head)
    return brands is not None and not brands <= _IMAGE_BRANDS and head[8:12] not in _IMAGE_BRANDS


def _is_mov(head: bytes) -> bool:
    brands = _ftyp_brands(head)
    return brands is not None and b"qt  " in brands


def _is_webm(head: bytes) -> bool:
    """EBML header whose DocType element (0x4282) says "webm" (Matroska .mkv says "matroska")."""
    if not head.startswith(EBML_MAGIC):
        return False
    at = head.find(b"\x42\x82", 4, 64)
    return at > 0 and head[at + 3:at + 7] == b"webm" and head[at + 2] == 0x84


VIDEO_TYPES = {
    ".mp4": (_is_mp4, "video/mp4"),
    ".mov": (_is_mov, "video/quicktime"),
    ".webm": (_is_webm, "video/webm"),
}


def _safe_member(name: str) -> PurePosixPath:
    if not name or name.startswith("/") or "\\" in name or "\x00" in name or re.match(r"^[A-Za-z]:", name):
        raise ValidationError("upload.error.zip_path")
    path = PurePosixPath(name)
    if any(part in ("..", ".") for part in path.parts) or not path.parts:
        raise ValidationError("upload.error.zip_path")
    return path


def extract_site(zip_path: Path, dest: Path) -> list[str]:
    """Extract a static site archive after strict checks. Returns relative file paths."""
    with zipfile.ZipFile(zip_path) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValidationError("upload.error.zip_entries", limit=MAX_ZIP_ENTRIES)
        declared = sum(i.file_size for i in infos)
        packed = sum(i.compress_size for i in infos) or 1
        if declared > MAX_UNCOMPRESSED:
            raise ValidationError("upload.error.zip_too_large")
        if declared > MIB and declared / packed > MAX_RATIO:
            raise ValidationError("upload.error.zip_bomb")

        members: list[tuple[zipfile.ZipInfo, PurePosixPath]] = []
        seen: set[str] = set()
        for info in infos:
            if IGNORED_ENTRIES.search(info.filename):
                continue
            # Unix file type bits, when present, must say regular file or directory.
            file_type = stat.S_IFMT(info.external_attr >> 16)
            if file_type and file_type not in (stat.S_IFREG, stat.S_IFDIR):
                raise ValidationError("upload.error.zip_special")
            path = _safe_member(info.filename.rstrip("/") if info.is_dir() else info.filename)
            if info.is_dir():
                continue
            folded = unicodedata.normalize("NFC", str(path)).casefold()
            if folded in seen:
                raise ValidationError("upload.error.zip_duplicate")
            seen.add(folded)
            suffix = path.suffix.lower() or path.name.lower()
            if suffix in NESTED_ARCHIVES:
                raise ValidationError("upload.error.zip_nested")
            if suffix in SERVER_EXECUTABLE:
                raise ValidationError("upload.error.zip_executable", name=path.name)
            members.append((info, path))
        if not members:
            raise ValidationError("upload.error.empty")

        # A single wrapping folder (common when zipping a directory) is removed.
        tops = {path.parts[0] for _info, path in members}
        if len(tops) == 1 and all(len(path.parts) > 1 for _info, path in members):
            members = [(info, PurePosixPath(*path.parts[1:])) for info, path in members]

        dest.mkdir(mode=0o700)
        root = dest.resolve()
        written = 0
        files: list[str] = []
        for info, path in members:
            target = (dest / path).resolve()
            if root not in target.parents:
                raise ValidationError("upload.error.zip_path")
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                out = open(target, "wb")
            except OSError as exc:  # e.g. the archive has both a file "a" and a file "a/b"
                raise ValidationError("upload.error.zip_duplicate") from exc
            with archive.open(info) as source, out:
                while True:
                    chunk = source.read(CHUNK)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_UNCOMPRESSED:
                        raise ValidationError("upload.error.zip_too_large")
                    out.write(chunk)
            files.append(str(path))
        return files


def _pick_entry(files: list[str], requested: Optional[str]) -> str:
    lookup = {f.casefold(): f for f in files}
    if requested:
        wanted = requested.strip().lstrip("/")
        if wanted.casefold() in lookup and wanted.lower().endswith((".html", ".htm")):
            return lookup[wanted.casefold()]
        raise ValidationError("upload.error.entry_missing", name=wanted)
    for candidate in ("index.html", "index.htm"):
        if candidate in lookup:
            return lookup[candidate]
    pages = [f for f in files if f.lower().endswith((".html", ".htm"))]
    if len(pages) == 1:
        return pages[0]
    raise ValidationError("upload.error.no_entry")


def scan_compatibility(bundle: Path) -> list[str]:
    """Best-effort hints about features the isolated viewer blocks. Not a security scan."""
    found: list[str] = []
    checked = 0
    for path in sorted(bundle.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in (".html", ".htm", ".js", ".mjs", ".css"):
            continue
        if checked >= 200 or path.stat().st_size > 5 * MIB:
            continue
        checked += 1
        with open(path, "rb") as handle:   # only the start of each file: hints, not a full scan
            text = handle.read(SCAN_BYTES).decode("utf-8", errors="ignore")
        for code, pattern in WARNING_PATTERNS:
            if code not in found and pattern.search(text):
                found.append(code)
    return found


def copy_version_files(cfg: Config, storage_key: str) -> str:
    """Duplicate one version's stored files under a new key and return that key."""
    key = secrets.token_hex(16)
    final = version_dir(cfg, key)
    _private_dir(final.parent)
    try:
        shutil.copytree(version_dir(cfg, storage_key), final, symlinks=True)
        final.chmod(0o700)
    except BaseException:
        shutil.rmtree(final, ignore_errors=True)
        raise
    return key


def stored_size(cfg: Optional[Config], version) -> int:
    """Bytes a version takes on disk: the original plus, for a website, its unpacked files.
    Without a configuration (or when the files are gone) the recorded upload size is used."""
    if cfg is None:
        try:
            from flask import current_app

            cfg = current_app.config["ES"]
        except (RuntimeError, KeyError):
            return version.size_bytes
    try:
        folder = version_dir(cfg, version.storage_key)
    except ValueError:
        return version.size_bytes
    if not folder.is_dir():
        return version.size_bytes
    total = 0
    for root, _dirs, names in os.walk(folder):   # does not follow links
        for name in names:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def remove_version_files(cfg: Config, storage_key: str) -> None:
    shutil.rmtree(version_dir(cfg, storage_key), ignore_errors=True)


def cleanup_staging(cfg: Config) -> int:
    """Remove leftovers from crashed uploads."""
    staging = cfg.data_dir / "staging"
    count = 0
    if staging.is_dir():
        for child in staging.iterdir():
            shutil.rmtree(child, ignore_errors=True)
            count += 1
    return count
