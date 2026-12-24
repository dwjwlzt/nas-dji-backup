from __future__ import annotations

import logging
import os
import shutil
import signal
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import __version__, settings
from .archive import (
    SourceFile,
    build_sequence_dates,
    date_directory,
    date_for_regular_file,
    resolve_timelapse_date,
    scan_mounts,
    target_relative_for_regular,
    target_relative_for_unit,
)
from .config import Config, ConfigError
from .copying import (
    CopyError,
    InsufficientSpace,
    ShutdownRequested,
    SourceUnavailable,
    copy_file,
    ensure_dir,
    find_target_path,
    format_size,
)
from .discovery import DjiDevice, discover_devices, signature
from .state import StateStore

logger = logging.getLogger(__name__)


@dataclass
class RunStats:
    copied: int = 0
    skipped: int = 0
    failed: int = 0
    bytes_copied: int = 0

    def add(self, other: RunStats) -> None:
        self.copied += other.copied
        self.skipped += other.skipped
        self.failed += other.failed
        self.bytes_copied += other.bytes_copied


class BackupService:
    def __init__(self, config: Config, stop_event: threading.Event | None = None) -> None:
        self.config = config
        self.stop_event = stop_event or threading.Event()
        self.state = StateStore(config.state_file, uid=config.puid, gid=config.pgid)
        self.state.load()

    def _source_file(self, item: SourceFile, target_dir: Path, filename: str, stats: RunStats) -> None:
        if not item.path.exists():
            raise SourceUnavailable(f"source disappeared: {item.path}")
        target = find_target_path(target_dir, filename, item.size)
        if target is None:
            stats.skipped += 1
            logger.debug("skip (already present, same size): %s", item.path)
            return
        ensure_dir(target_dir, self.config.puid, self.config.pgid)
        free_bytes = shutil.disk_usage(target_dir).free
        if free_bytes < item.size + self.config.min_free_bytes:
            raise InsufficientSpace(
                f"not enough free space on {target_dir}: "
                f"{format_size(free_bytes)} free, need "
                f"{format_size(item.size + self.config.min_free_bytes)}"
            )
        try:
            written = copy_file(
                item.path,
                target,
                item.size,
                stop_event=self.stop_event,
                uid=self.config.puid,
                gid=self.config.pgid,
            )
        except (SourceUnavailable, ShutdownRequested):
            raise
        except (CopyError, OSError) as exc:
            stats.failed += 1
            logger.error("copy failed: %s -> %s: %s", item.path, target, exc)
            return
        stats.copied += 1
        stats.bytes_copied += written
        logger.info("copied %s -> %s (%s)", item.path, target, format_size(written))

    def backup_device(self, device: DjiDevice) -> RunStats:
        stats = RunStats()
        logger.info(
            "scanning camera %s (SN %s): %d volume(s)",
            device.model,
            device.sn or "?",
            len(device.volumes),
        )
        if not device.volumes:
            logger.info("camera %s exposes no mounted storage", device.model)
            return stats
        scan = scan_mounts(volume.mountpoint for volume in device.volumes)
        total_files = len(scan.regular_files) + sum(len(unit.files) for unit in scan.timelapse_units)
        logger.info(
            "found %d regular files and %d timelapse folder(s), %d files total",
            len(scan.regular_files),
            len(scan.timelapse_units),
            total_files,
        )
        if total_files == 0:
            logger.info("DCIM is empty; nothing to copy")
            return stats

        device_dir = self.state.resolve_directory(
            self.config.target_root, device.model, device.sn
        )
        self.state.save()
        today = datetime.now().strftime("%Y%m%d")
        seq_dates = build_sequence_dates(scan.regular_files)

        for item in scan.regular_files:
            date_digits, reason = date_for_regular_file(item, today)
            if reason == "today-fallback":
                logger.warning(
                    "cannot determine capture date for %s; using today (%s)",
                    item.path,
                    date_digits,
                )
            relative = target_relative_for_regular(item)
            target_dir = date_directory(self.config.target_root, device_dir, date_digits)
            if relative.parent != Path("."):
                target_dir = target_dir / relative.parent
            self._source_file(item, target_dir, relative.name, stats)

        for unit in scan.timelapse_units:
            date_digits, reason = resolve_timelapse_date(unit, seq_dates)
            if date_digits is None:
                date_digits = today
                logger.warning(
                    "cannot determine date for timelapse %s (%s); using today (%s)",
                    unit.name,
                    reason,
                    date_digits,
                )
            elif reason == "mtime":
                logger.info("timelapse %s: no matching video, using mtime date %s", unit.name, date_digits)
            elif reason == "mtime-over-video":
                logger.warning(
                    "timelapse %s: video date and file mtime disagree; using mtime date %s",
                    unit.name,
                    date_digits,
                )
            elif reason == "multiple-matches":
                logger.warning(
                    "timelapse %s: multiple matching dates, using earliest %s",
                    unit.name,
                    date_digits,
                )
            logger.info(
                "timelapse %s -> %s (%d file(s))",
                unit.name,
                date_digits,
                len(unit.files),
            )
            for item in unit.files:
                relative = target_relative_for_unit(unit, item)
                target_dir = date_directory(self.config.target_root, device_dir, date_digits)
                if relative.parent != Path("."):
                    target_dir = target_dir / relative.parent
                self._source_file(item, target_dir, relative.name, stats)
        logger.info(
            "camera %s finished: copied=%d skipped=%d failed=%d copied_bytes=%s",
            device.model,
            stats.copied,
            stats.skipped,
            stats.failed,
            format_size(stats.bytes_copied),
        )
        return stats

    def backup_all(self, devices: tuple[DjiDevice, ...]) -> RunStats:
        total = RunStats()
        for device in devices:
            try:
                stats = self.backup_device(device)
            except InsufficientSpace as exc:
                logger.error("%s", exc)
                total.failed += 1
                continue
            except (SourceUnavailable, ShutdownRequested):
                raise
            except Exception:
                logger.exception("unexpected error while backing up %s", device.model)
                total.failed += 1
                continue
            total.add(stats)
        return total

    def run(self) -> None:
        logger.info("action5-backup %s starting", __version__)
        logger.info(
            "target=%s source=%s poll=%.1fs settle=%.1fs rescan=%.0fs",
            self.config.target_root,
            self.config.source_mount_root,
            self.config.poll_seconds,
            self.config.settle_seconds,
            self.config.rescan_seconds,
        )
        last_signature: tuple[object, ...] | None = None
        last_scanned_signature: tuple[object, ...] | None = None
        last_change = time.monotonic()
        retry_at: float | None = None
        periodic_at: float | None = None

        while not self.stop_event.is_set():
            try:
                devices = discover_devices(self.config.source_mount_root)
                current_signature = signature(devices)
                now = time.monotonic()
                if current_signature != last_signature:
                    if current_signature:
                        for device in devices:
                            logger.info(
                                "camera detected: %s (SN %s, USB product %s), volumes=%s",
                                device.model,
                                device.sn or "?",
                                device.product,
                                [str(volume.mountpoint) for volume in device.volumes],
                            )
                    elif last_signature:
                        logger.info("no supported camera connected")
                    last_signature = current_signature
                    last_change = now
                    retry_at = None
                    periodic_at = None
                    if not current_signature:
                        last_scanned_signature = None

                if current_signature and now - last_change >= self.config.settle_seconds:
                    due = (
                        current_signature != last_scanned_signature
                        or (retry_at is not None and now >= retry_at)
                        or (periodic_at is not None and now >= periodic_at)
                    )
                    if due:
                        stats = self.backup_all(devices)
                        last_scanned_signature = current_signature
                        after = time.monotonic()
                        retry_at = after + self.config.retry_seconds if stats.failed else None
                        periodic_at = (
                            after + self.config.rescan_seconds
                            if self.config.rescan_seconds > 0
                            else None
                        )
                        logger.info(
                            "backup run finished: copied=%d skipped=%d failed=%d bytes=%s",
                            stats.copied,
                            stats.skipped,
                            stats.failed,
                            format_size(stats.bytes_copied),
                        )
            except (SourceUnavailable, ShutdownRequested) as exc:
                logger.warning("backup interrupted: %s", exc)
                last_signature = None
                last_scanned_signature = None
                retry_at = None
                periodic_at = None
            except Exception:
                logger.exception("unexpected error in main loop")
            if self.stop_event.wait(self.config.poll_seconds):
                break
        logger.info("action5-backup stopped")


def main() -> int:
    os.environ["TZ"] = settings.TIMEZONE
    if hasattr(time, "tzset"):
        time.tzset()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    try:
        config = Config.load()
    except ConfigError as exc:
        logger.error("configuration error: %s", exc)
        return 2
    logging.getLogger().setLevel(config.log_level)
    config.data_dir.mkdir(parents=True, exist_ok=True)
    stop_event = threading.Event()

    def handle_signal(_signum, _frame) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    service = BackupService(config, stop_event)
    service.run()
    return 0
