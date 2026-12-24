from __future__ import annotations

import logging
import os
import re
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

CAPTURE_RE = re.compile(r"^DJI_(\d{8})\d{6}_(\d{4})_[A-Z]", re.IGNORECASE)
TIMELAPSE_DIR_RE = re.compile(r"^\d{3}_(\d{4})$")
DJI_CONTAINER_RE = re.compile(r"^DJI_\d{3}$", re.IGNORECASE)


@dataclass(frozen=True)
class SourceFile:
    path: Path
    relative: Path
    size: int
    mtime: float
    mountpoint: Path


@dataclass(frozen=True)
class TimelapseUnit:
    name: str
    seq: str
    files: tuple[SourceFile, ...]
    mtime_dates: frozenset[str]


@dataclass(frozen=True)
class DeviceScan:
    regular_files: tuple[SourceFile, ...]
    timelapse_units: tuple[TimelapseUnit, ...]


def parse_capture(filename: str) -> tuple[str, str] | None:
    """Return (YYYYMMDD, sequence) from DJI_YYYYMMDDHHMMSS_NNNN_X.ext."""
    match = CAPTURE_RE.match(filename)
    if match is None:
        return None
    date_digits, sequence = match.group(1), match.group(2)
    try:
        datetime.strptime(date_digits, "%Y%m%d")
    except ValueError:
        return None
    return date_digits, sequence


def local_date_from_timestamp(timestamp: float) -> str | None:
    try:
        value = datetime.fromtimestamp(timestamp)
    except (OverflowError, OSError, ValueError):
        return None
    current_year = datetime.now().year
    if value.year < 2000 or value.year > current_year + 1:
        return None
    return value.strftime("%Y%m%d")


def find_dcim(mountpoint: Path) -> Path | None:
    candidate = mountpoint / "DCIM"
    try:
        if candidate.is_dir():
            return candidate
        for entry in mountpoint.iterdir():
            if entry.name.casefold() == "dcim" and entry.is_dir():
                return entry
    except OSError as exc:
        logger.warning("cannot inspect %s: %s", mountpoint, exc)
    return None


def _is_timelapse_unit(relative_dir: Path) -> re.Match[str] | None:
    if not relative_dir.parts:
        return None
    match = TIMELAPSE_DIR_RE.match(relative_dir.name)
    if match is None:
        return None
    parent_names = [part.casefold() for part in relative_dir.parts[:-1]]
    if "timelapse" not in parent_names:
        return None
    return match


def _collect_tree(base: Path, relative_base: Path, mountpoint: Path) -> list[SourceFile]:
    files: list[SourceFile] = []

    def on_error(exc: OSError) -> None:
        logger.warning("cannot read %s: %s", getattr(exc, "filename", base), exc)

    for current, dirnames, filenames in os.walk(
        base, topdown=True, onerror=on_error, followlinks=False
    ):
        current_path = Path(current)
        dirnames.sort()
        filenames.sort()
        try:
            relative_dir = current_path.relative_to(relative_base)
        except ValueError:
            dirnames[:] = []
            continue
        for filename in filenames:
            path = current_path / filename
            try:
                file_stat = path.stat()
            except OSError as exc:
                logger.warning("skip (stat failed) %s: %s", path, exc)
                continue
            if not stat.S_ISREG(file_stat.st_mode):
                continue
            files.append(
                SourceFile(
                    path=path,
                    relative=relative_dir / filename,
                    size=file_stat.st_size,
                    mtime=file_stat.st_mtime,
                    mountpoint=mountpoint,
                )
            )
    return files


def scan_dcim(dcim_root: Path, mountpoint: Path) -> tuple[list[SourceFile], list[TimelapseUnit]]:
    regular: list[SourceFile] = []
    units: list[TimelapseUnit] = []

    def on_error(exc: OSError) -> None:
        logger.warning("cannot read %s: %s", getattr(exc, "filename", dcim_root), exc)

    for current, dirnames, filenames in os.walk(
        dcim_root, topdown=True, onerror=on_error, followlinks=False
    ):
        current_path = Path(current)
        try:
            relative_dir = current_path.relative_to(dcim_root)
        except ValueError:
            dirnames[:] = []
            continue
        dirnames.sort()
        filenames.sort()
        unit_match = _is_timelapse_unit(relative_dir)
        if unit_match is not None:
            files = _collect_tree(current_path, current_path, mountpoint)
            mtime_dates = frozenset(
                date
                for item in files
                if (date := local_date_from_timestamp(item.mtime)) is not None
            )
            units.append(
                TimelapseUnit(
                    name=current_path.name,
                    seq=unit_match.group(1),
                    files=tuple(files),
                    mtime_dates=mtime_dates,
                )
            )
            dirnames[:] = []
            continue
        for filename in filenames:
            path = current_path / filename
            try:
                file_stat = path.stat()
            except OSError as exc:
                logger.warning("skip (stat failed) %s: %s", path, exc)
                continue
            if not stat.S_ISREG(file_stat.st_mode):
                continue
            relative = relative_dir / filename if relative_dir.parts else Path(filename)
            regular.append(
                SourceFile(
                    path=path,
                    relative=relative,
                    size=file_stat.st_size,
                    mtime=file_stat.st_mtime,
                    mountpoint=mountpoint,
                )
            )
    return regular, units


def scan_mounts(mountpoints: Iterable[Path]) -> DeviceScan:
    regular: list[SourceFile] = []
    units: list[TimelapseUnit] = []
    for mountpoint in mountpoints:
        dcim = find_dcim(mountpoint)
        if dcim is None:
            logger.debug("no DCIM directory under %s", mountpoint)
            continue
        logger.info("scanning %s", dcim)
        found_regular, found_units = scan_dcim(dcim, mountpoint)
        regular.extend(found_regular)
        units.extend(found_units)
    regular.sort(key=lambda item: (str(item.relative).casefold(), str(item.path)))
    units.sort(
        key=lambda unit: (
            unit.name.casefold(),
            unit.seq,
            str(unit.files[0].path) if unit.files else "",
        )
    )
    return DeviceScan(tuple(regular), tuple(units))


def build_sequence_dates(files: Iterable[SourceFile]) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for item in files:
        parsed = parse_capture(item.path.name)
        if parsed is None:
            continue
        date_digits, sequence = parsed
        result.setdefault(sequence, set()).add(date_digits)
    return result


def resolve_timelapse_date(
    unit: TimelapseUnit, seq_dates: dict[str, set[str]]
) -> tuple[str | None, str]:
    candidates = seq_dates.get(unit.seq, set())
    mtime_dates = set(unit.mtime_dates)
    if candidates:
        matched = candidates & mtime_dates
        if matched:
            return min(matched), "multiple-matches" if len(matched) > 1 else "sequence-mtime"
        if mtime_dates:
            return min(mtime_dates), "mtime-over-video"
        if len(candidates) == 1:
            return next(iter(candidates)), "sequence"
        return None, "ambiguous-sequence"
    if mtime_dates:
        return min(mtime_dates), "mtime"
    return None, "undetermined"


def date_for_regular_file(item: SourceFile, today: str) -> tuple[str, str]:
    parsed = parse_capture(item.path.name)
    if parsed is not None:
        return parsed[0], "filename"
    date_digits = local_date_from_timestamp(item.mtime)
    if date_digits is not None:
        return date_digits, "mtime"
    return today, "today-fallback"


def date_directory(target_root: Path, device_dir: str, date_digits: str) -> Path:
    if len(date_digits) != 8 or not date_digits.isdigit():
        raise ValueError(f"invalid date: {date_digits!r}")
    return target_root / device_dir / date_digits[:4] / date_digits[4:6] / date_digits[6:8]


def target_relative_for_regular(item: SourceFile) -> Path:
    parts = item.relative.parts
    if not parts:
        return Path(item.path.name)
    if len(parts) == 1 or DJI_CONTAINER_RE.match(parts[0]):
        return Path(parts[-1])
    return item.relative


def target_relative_for_unit(unit: TimelapseUnit, item: SourceFile) -> Path:
    return Path(unit.name) / item.relative
