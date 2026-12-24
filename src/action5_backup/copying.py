from __future__ import annotations

import logging
import os
import shutil
import stat
from pathlib import Path

logger = logging.getLogger(__name__)

CHUNK_SIZE = 4 * 1024 * 1024
PROGRESS_THRESHOLD = 64 * 1024 * 1024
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
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{value} B"


def best_effort_chown(path: Path, uid: int, gid: int) -> None:
    if not hasattr(os, "chown"):
        return
    try:
        os.chown(path, uid, gid)
    except OSError as exc:
        logger.debug("无法设置 %s 的所有者为 %s:%s：%s", path, uid, gid, exc)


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
                raise CopyError(f"目标路径已存在但不是文件夹：{candidate}") from None
        except OSError as exc:
            raise CopyError(f"无法创建目录：{candidate}：{exc}") from exc
        best_effort_chown(candidate, uid, gid)


def find_target_path(
    target_dir: Path,
    filename: str,
    size: int,
    reserved: set[Path] | None = None,
) -> Path | None:
    """Return the path to copy to, or None when an identical-size file already exists."""
    if reserved is None:
        reserved = set()
    stem, extension = os.path.splitext(filename)
    index = 0
    while index < 100000:
        name = filename if index == 0 else f"{stem}_{index}{extension}"
        candidate = target_dir / name
        if candidate in reserved:
            index += 1
            continue
        try:
            candidate_stat = candidate.stat()
        except FileNotFoundError:
            return candidate
        except OSError as exc:
            raise CopyError(f"无法读取目标文件信息：{candidate}：{exc}") from exc
        if stat.S_ISREG(candidate_stat.st_mode) and candidate_stat.st_size == size:
            return None
        index += 1
    raise CopyError(f"同名文件过多，无法确定保存名称：{filename}")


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
        raise SourceUnavailable(f"相机上的文件已不可用：{src}") from exc
    except OSError as exc:
        raise CopyError(f"无法读取源文件信息：{src}：{exc}") from exc
    if not stat.S_ISREG(src_stat.st_mode):
        raise CopyError(f"源路径不是普通文件：{src}")
    if src_stat.st_size != expected_size:
        raise CopyError(
            f"源文件大小发生变化：{src}（现在 {src_stat.st_size}，预期 {expected_size}）"
        )
    ensure_dir(dst.parent, uid, gid)
    tmp_path = dst.with_name(dst.name + PART_SUFFIX)
    bytes_written = 0
    try:
        with src.open("rb") as source_file, tmp_path.open("wb") as target_file:
            next_percent = 25
            while True:
                if stop_event is not None and stop_event.is_set():
                    raise ShutdownRequested()
                chunk = source_file.read(CHUNK_SIZE)
                if not chunk:
                    break
                target_file.write(chunk)
                bytes_written += len(chunk)
                if expected_size >= PROGRESS_THRESHOLD:
                    while next_percent < 100 and bytes_written >= expected_size * next_percent // 100:
                        logger.info(
                            "   ⏳ 已复制 %d%%（%s）",
                            next_percent,
                            format_size(bytes_written),
                        )
                        next_percent += 25
            target_file.flush()
            os.fsync(target_file.fileno())
        if bytes_written != expected_size:
            raise CopyError(
                f"读取的数据不完整：{src}（写入 {bytes_written}，预期 {expected_size}）"
            )
        try:
            shutil.copystat(src, tmp_path)
        except OSError as exc:
            logger.warning("⚠️ 无法保留文件时间信息（不影响内容）：%s：%s", dst.name, exc)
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
                raise SourceUnavailable(f"复制过程中相机连接中断：{src}") from exc
            raise CopyError(f"写入失败：{src}：{exc}") from exc
        raise
    best_effort_chown(dst, uid, gid)
    return bytes_written
