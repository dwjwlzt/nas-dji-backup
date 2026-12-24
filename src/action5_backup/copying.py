from __future__ import annotations

import logging
import os
import shutil
import stat
from pathlib import Path

logger = logging.getLogger(__name__)

CHUNK_SIZE = 4 * 1024 * 1024
PROGRESS_BYTES = 256 * 1024 * 1024
PART_SUFFIX = ".part"


class CopyError(RuntimeError):
    """A file could not be copied."""


class SourceUnavailable(RuntimeError):
    """The source volume disappeared, most likely because the camera was unplugged."""


class ShutdownRequested(RuntimeError):
    """The container is stopping."""


class InsufficientSpace(RuntimeError):
    """The target filesystem is too full to copy the file safely."""


def format_size(value: int) -> str:
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{value} B"


def best_effort_chown(path: Path, uid: int, gid: int) -> None:
    if not hasattr(os, "chown"):
        return
    try:
        os.chown(path, uid, gid)
    except OSError as exc:
        logger.debug("chown %s to %s:%s failed: %s", path, uid, gid, exc)


def ensure_dir(path: Path, uid: int, gid: int) -> None:
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    for candidate in reversed(missing):
        try:
            candidate.mkdir()
        except FileExistsError:
            if not candidate.is_dir():
                raise CopyError(f"not a directory: {candidate}") from None
        except OSError as exc:
            raise CopyError(f"cannot create directory {candidate}: {exc}") from exc
        best_effort_chown(candidate, uid, gid)


def find_target_path(target_dir: Path, filename: str, size: int) -> Path | None:
    """Return the path to copy to, or None when an identical-size file already exists."""
    stem, extension = os.path.splitext(filename)
    index = 0
    while index < 100000:
        name = filename if index == 0 else f"{stem}_{index}{extension}"
        candidate = target_dir / name
        try:
            candidate_stat = candidate.stat()
        except FileNotFoundError:
            return candidate
        except OSError as exc:
            raise CopyError(f"cannot stat target {candidate}: {exc}") from exc
        if stat.S_ISREG(candidate_stat.st_mode) and candidate_stat.st_size == size:
            return None
        index += 1
    raise CopyError(f"too many name conflicts for {filename}")


def copy_file(
    src: Path,
    dst: Path,
    expected_size: int,
    *,
    stop_event=None,
    uid: int = 0,
    gid: int = 0,
) -> int:
    try:
        src_stat = src.stat()
    except FileNotFoundError as exc:
        raise SourceUnavailable(f"source disappeared: {src}") from exc
    except OSError as exc:
        raise CopyError(f"cannot stat source {src}: {exc}") from exc
    if not stat.S_ISREG(src_stat.st_mode):
        raise CopyError(f"source is not a regular file: {src}")
    if src_stat.st_size != expected_size:
        raise CopyError(
            f"source size changed: {src} ({src_stat.st_size} != {expected_size})"
        )
    ensure_dir(dst.parent, uid, gid)
    tmp_path = dst.with_name(dst.name + PART_SUFFIX)
    bytes_written = 0
    try:
        with src.open("rb") as source_file, tmp_path.open("wb") as target_file:
            next_report = PROGRESS_BYTES
            while True:
                if stop_event is not None and stop_event.is_set():
                    raise ShutdownRequested()
                chunk = source_file.read(CHUNK_SIZE)
                if not chunk:
                    break
                target_file.write(chunk)
                bytes_written += len(chunk)
                if expected_size >= PROGRESS_BYTES and bytes_written >= next_report:
                    percent = bytes_written * 100.0 / expected_size
                    logger.info(
                        "  %s: %.0f%% (%s)",
                        dst.name,
                        percent,
                        format_size(bytes_written),
                    )
                    next_report += PROGRESS_BYTES
            target_file.flush()
            os.fsync(target_file.fileno())
        if bytes_written != expected_size:
            raise CopyError(
                f"short read: {src} ({bytes_written} != {expected_size})"
            )
        try:
            shutil.copystat(src, tmp_path)
        except OSError as exc:
            logger.warning("could not preserve metadata for %s: %s", dst.name, exc)
        os.replace(tmp_path, dst)
    except Exception as exc:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
        if isinstance(exc, OSError):
            if not src.exists():
                raise SourceUnavailable(f"source disappeared during copy: {src}") from exc
            raise CopyError(f"copy failed for {src}: {exc}") from exc
        raise
    best_effort_chown(dst, uid, gid)
    return bytes_written
