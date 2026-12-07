"""DOCX previews.

The application never opens a Word file itself. It drops a copy into an exchange folder,
a separate locked-down converter turns it into a PDF, and the result is checked and
stored next to the original. The PDF is then shown by the sandboxed PDF viewer, so even
a converter that was tricked can only produce something that is treated as untrusted.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import time
from pathlib import Path

from sqlalchemy import select

from ..config import Config
from ..db import db
from ..models import Artifact, Version
from . import audit
from .uploads import version_dir

_failures: list[tuple[str, str]] = []
MAX_PDF_BYTES = 200 * 1024 * 1024
GIVE_UP_AFTER_S = 300
_KEY = re.compile(r"^[0-9a-f]{32}$")


def exchange(cfg: Config) -> tuple[Path, Path]:
    root = cfg.data_dir / "convert"
    inbox, outbox = root / "in", root / "out"
    for folder in (inbox, outbox):
        folder.mkdir(parents=True, exist_ok=True)
    return inbox, outbox


def preview_path(cfg: Config, version: Version) -> Path:
    return version_dir(cfg, version.storage_key) / "preview.pdf"


def _finish(version: Version, state: str, reason: str = "") -> None:
    version.preview_state = state
    if state == "failed":
        _failures.append((version.original_name, reason))
    audit.record("version.preview_" + state, actor_type="system", artifact_id=version.artifact_id,
                 version_id=version.id, result="ok" if state == "ready" else "error", reason_code=reason or None)


def _discard(path: Path) -> None:
    """Remove whatever sits at this name in the exchange folder, without following links."""
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def _collect(done: Path, target: Path) -> bool:
    """Copy a converter result into place. The converter is treated as hostile: the file
    is opened once without following links, checked through that same handle (regular
    file, size, PDF header) and copied from it, so it cannot be swapped in between."""
    try:
        fd = os.open(done, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 5 <= info.st_size <= MAX_PDF_BYTES:
            return False
        with os.fdopen(fd, "rb", closefd=False) as source:
            if source.read(5) != b"%PDF-":
                return False
            source.seek(0)
            part = target.with_suffix(".part")
            copied = 0
            with open(part, "wb") as out:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    copied += len(chunk)
                    if copied > MAX_PDF_BYTES:
                        part.unlink(missing_ok=True)
                        return False
                    out.write(chunk)
            part.replace(target)
            return True
    finally:
        os.close(fd)


def _submit(original: Path, inbox: Path, key: str) -> bool:
    """Put a copy in the inbox. The temporary name is created exclusively and never
    through a link, so a planted link cannot redirect the write."""
    part, source = inbox / f".{key}.part", inbox / f"{key}.docx"
    _discard(part)
    try:
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    except OSError:
        return False
    try:
        with os.fdopen(fd, "wb") as out, open(original, "rb") as data:
            shutil.copyfileobj(data, out)
        os.rename(part, source)  # replaces a link at the destination rather than following it
        return True
    except OSError:
        _discard(part)
        return False


def step(cfg: Config) -> dict[str, int]:
    """One pass: hand new documents to the converter and collect finished ones."""
    inbox, outbox = exchange(cfg)
    counts = {"submitted": 0, "ready": 0, "failed": 0}
    if inbox.is_symlink() or outbox.is_symlink() or (cfg.data_dir / "convert").is_symlink():
        return counts  # the exchange folders must be real directories
    pending = db.scalars(select(Version).join(Artifact, Artifact.id == Version.artifact_id)
                         .where(Version.preview_state == "pending", Artifact.kind == "docx"))
    for version in pending:
        key = version.storage_key
        if not _KEY.match(key):
            continue
        source, done, failed = inbox / f"{key}.docx", outbox / f"{key}.pdf", outbox / f"{key}.failed"
        if os.path.lexists(done):
            if _collect(done, preview_path(cfg, version)):
                _finish(version, "ready")
                counts["ready"] += 1
            else:
                _finish(version, "failed", "bad_output")
                counts["failed"] += 1
            _discard(done)
            _discard(source)
        elif os.path.lexists(failed):
            _finish(version, "failed", "conversion_failed")
            counts["failed"] += 1
            _discard(failed)
            _discard(source)
        elif os.path.lexists(source):
            try:
                age = time.time() - os.lstat(source).st_mtime
            except OSError:
                age = GIVE_UP_AFTER_S + 1
            if age > GIVE_UP_AFTER_S or not source.is_file() or source.is_symlink():
                _finish(version, "failed", "timeout")
                counts["failed"] += 1
                _discard(source)
        else:
            original = version_dir(cfg, key) / "original"
            if not original.is_file():
                _finish(version, "failed", "missing_original")
                counts["failed"] += 1
            elif _submit(original, inbox, key):
                counts["submitted"] += 1
    db.commit()
    from . import errors

    while _failures:
        name, reason = _failures.pop()
        errors.record("preview", f"A Word document could not be converted for viewing ({reason})", name[:200])
    return counts
