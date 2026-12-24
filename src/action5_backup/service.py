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
    TimelapseUnit,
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


@dataclass(frozen=True)
class CopyJob:
    source: SourceFile
    target: Path
    target_dir: Path


@dataclass
class TimelapsePlan:
    unit: TimelapseUnit
    date_digits: str
    jobs: list[CopyJob]


class BackupService:
    def __init__(self, config: Config, stop_event: threading.Event | None = None) -> None:
        self.config = config
        self.stop_event = stop_event or threading.Event()
        self.state = StateStore(config.state_file, uid=config.puid, gid=config.pgid)
        self.state.load()

    @staticmethod
    def _device_key(device: DjiDevice) -> str:
        return f"{device.sys_path}|{device.sn}|{device.product}"

    def _plan_copy(
        self,
        item: SourceFile,
        target_dir: Path,
        filename: str,
        reserved: set[Path],
        stats: RunStats,
    ) -> CopyJob | None:
        try:
            target = find_target_path(target_dir, filename, item.size, reserved)
        except (CopyError, OSError) as exc:
            stats.failed += 1
            logger.error("❌ 无法处理文件 %s：%s", item.path.name, exc)
            return None
        if target is None:
            stats.skipped += 1
            logger.debug("已存在且大小相同，跳过：%s", item.path)
            return None
        reserved.add(target)
        return CopyJob(source=item, target=target, target_dir=target_dir)

    def _execute_copy(self, job: CopyJob, stats: RunStats) -> bool:
        item = job.source
        if not item.path.exists():
            raise SourceUnavailable(f"相机上的文件已不可用：{item.path}")
        target_dir = job.target_dir
        try:
            ensure_dir(target_dir, self.config.puid, self.config.pgid)
            free_bytes = shutil.disk_usage(target_dir).free
            if free_bytes < item.size + self.config.min_free_bytes:
                raise InsufficientSpace(
                    f"目标盘剩余空间不足：{target_dir}（剩余 {format_size(free_bytes)}，"
                    f"至少需要 {format_size(item.size + self.config.min_free_bytes)}）"
                )
            written = copy_file(
                item.path,
                job.target,
                item.size,
                stop_event=self.stop_event,
                uid=self.config.puid,
                gid=self.config.pgid,
            )
        except (SourceUnavailable, ShutdownRequested, InsufficientSpace):
            raise
        except (CopyError, OSError) as exc:
            stats.failed += 1
            logger.error("❌ 备份失败：%s（%s）", item.path.name, exc)
            return False
        stats.copied += 1
        stats.bytes_copied += written
        return True

    def backup_device(self, device: DjiDevice) -> RunStats:
        started = time.monotonic()
        stats = RunStats()
        logger.debug("开始扫描相机 %s（SN %s）", device.model, device.sn or "未知")
        if not device.volumes:
            logger.info("ℹ️ 相机没有可用的存储")
            return stats

        scan = scan_mounts(volume.mountpoint for volume in device.volumes)
        total_files = len(scan.regular_files) + sum(
            len(unit.files) for unit in scan.timelapse_units
        )
        if total_files == 0:
            logger.info("ℹ️ 相机已连接，但存储卡里没有可备份的文件")
            return stats
        total_bytes = sum(item.size for item in scan.regular_files) + sum(
            item.size for unit in scan.timelapse_units for item in unit.files
        )
        logger.info("🔍 找到 %d 个文件，共 %s", total_files, format_size(total_bytes))

        device_dir = self.state.resolve_directory(
            self.config.target_root, device.model, device.sn
        )
        self.state.save()
        today = datetime.now().strftime("%Y%m%d")
        seq_dates = build_sequence_dates(scan.regular_files)
        reserved: set[Path] = set()
        regular_jobs: list[CopyJob] = []
        unit_plans: list[TimelapsePlan] = []

        for item in scan.regular_files:
            date_digits, reason = date_for_regular_file(item, today)
            if reason == "today-fallback":
                logger.warning(
                    "⚠️ 无法判断 %s 的拍摄时间，暂按今天（%s）归档",
                    item.path.name,
                    date_digits,
                )
            relative = target_relative_for_regular(item)
            target_dir = date_directory(self.config.target_root, device_dir, date_digits)
            if relative.parent != Path("."):
                target_dir = target_dir / relative.parent
            job = self._plan_copy(item, target_dir, relative.name, reserved, stats)
            if job is not None:
                regular_jobs.append(job)

        for unit in scan.timelapse_units:
            date_digits, reason = resolve_timelapse_date(unit, seq_dates)
            if date_digits is None:
                date_digits = today
                logger.warning(
                    "⚠️ 无法判断延时摄影 %s 的日期，暂按今天（%s）归档",
                    unit.name,
                    date_digits,
                )
            elif reason == "mtime-over-video":
                logger.info(
                    "ℹ️ 延时摄影 %s 的日期以照片时间为准：%s",
                    unit.name,
                    date_digits,
                )
            elif reason == "multiple-matches":
                logger.warning(
                    "⚠️ 延时摄影 %s 匹配到多个日期，使用最早的 %s",
                    unit.name,
                    date_digits,
                )
            unit_jobs: list[CopyJob] = []
            for item in unit.files:
                relative = target_relative_for_unit(unit, item)
                target_dir = date_directory(
                    self.config.target_root, device_dir, date_digits
                )
                if relative.parent != Path("."):
                    target_dir = target_dir / relative.parent
                job = self._plan_copy(item, target_dir, relative.name, reserved, stats)
                if job is not None:
                    unit_jobs.append(job)
            unit_plans.append(
                TimelapsePlan(unit=unit, date_digits=date_digits, jobs=unit_jobs)
            )

        total_new = len(regular_jobs) + sum(len(plan.jobs) for plan in unit_plans)
        if total_new == 0:
            if stats.failed:
                logger.warning(
                    "⚠️ 没有可备份的新文件，但有 %d 个文件处理失败，稍后会重试",
                    stats.failed,
                )
            else:
                logger.info(
                    "✅ 相机里的 %d 个文件都已经备份过，本次无需复制",
                    total_files,
                )
            logger.debug("相机 %s 检查结束，用时 %.1f 秒", device.model, time.monotonic() - started)
            return stats

        new_bytes = sum(job.source.size for job in regular_jobs) + sum(
            job.source.size for plan in unit_plans for job in plan.jobs
        )
        if stats.skipped:
            logger.info(
                "📥 需要备份 %d 个文件，共 %s（已存在 %d 个会自动跳过）",
                total_new,
                format_size(new_bytes),
                stats.skipped,
            )
        else:
            logger.info("📥 需要备份 %d 个文件，共 %s", total_new, format_size(new_bytes))

        for index, job in enumerate(regular_jobs, 1):
            logger.info(
                "⬇️ 正在备份 %d/%d：%s（%s）",
                index,
                total_new,
                job.source.path.name,
                format_size(job.source.size),
            )
            self._execute_copy(job, stats)

        for plan in unit_plans:
            if not plan.jobs:
                continue
            date_digits = plan.date_digits
            unit_bytes = sum(job.source.size for job in plan.jobs)
            logger.info(
                "📁 正在备份延时摄影 %s → %s/%s/%s：共 %d 个文件，新备份 %d 个，共 %s",
                plan.unit.name,
                date_digits[:4],
                date_digits[4:6],
                date_digits[6:8],
                len(plan.unit.files),
                len(plan.jobs),
                format_size(unit_bytes),
            )
            for job in plan.jobs:
                self._execute_copy(job, stats)

        elapsed = time.monotonic() - started
        if stats.failed:
            logger.warning(
                "⚠️ 备份结束：新备份 %d 个，跳过 %d 个，失败 %d 个，共 %s，用时 %.1f 秒；"
                "失败的文件会在 %.0f 秒后重试",
                stats.copied,
                stats.skipped,
                stats.failed,
                format_size(stats.bytes_copied),
                elapsed,
                self.config.retry_seconds,
            )
        else:
            logger.info(
                "✅ 备份完成：新备份 %d 个，跳过 %d 个，失败 %d 个，共 %s，用时 %.1f 秒",
                stats.copied,
                stats.skipped,
                stats.failed,
                format_size(stats.bytes_copied),
                elapsed,
            )
        return stats

    def backup_all(self, devices: tuple[DjiDevice, ...]) -> RunStats:
        total = RunStats()
        for device in devices:
            try:
                stats = self.backup_device(device)
            except InsufficientSpace as exc:
                logger.error("❌ %s", exc)
                total.failed += 1
                continue
            except (SourceUnavailable, ShutdownRequested):
                raise
            except Exception as exc:
                logger.error("❌ 备份 %s 时出现异常：%s", device.model, exc)
                logger.debug("异常详情", exc_info=True)
                total.failed += 1
                continue
            total.add(stats)
        return total

    def run(self) -> None:
        logger.info("📦 自动备份服务已启动（版本 %s）", __version__)
        logger.info("📁 备份位置：%s", self.config.target_root)
        logger.debug(
            "配置：source=%s poll=%.1fs settle=%.1fs rescan=%.0fs retry=%.0fs",
            self.config.source_mount_root,
            self.config.poll_seconds,
            self.config.settle_seconds,
            self.config.rescan_seconds,
            self.config.retry_seconds,
        )
        last_signature: tuple[object, ...] | None = None
        last_scanned_signature: tuple[object, ...] | None = None
        last_change = time.monotonic()
        retry_at: float | None = None
        periodic_at: float | None = None
        announced: set[str] = set()
        pending_removal: dict[str, float] = {}
        first_poll = True

        while not self.stop_event.is_set():
            try:
                devices = discover_devices(self.config.source_mount_root)
                current_signature = signature(devices)
                now = time.monotonic()
                current_devices = {self._device_key(device): device for device in devices}
                for key, device in current_devices.items():
                    if key not in announced:
                        announced.add(key)
                        pending_removal.pop(key, None)
                        logger.info(
                            "📷 检测到相机：%s（SN %s）",
                            device.model,
                            device.sn or "未知",
                        )
                        logger.info("⏳ 正在等待存储卡就绪...")
                for key in list(announced):
                    if key in current_devices:
                        pending_removal.pop(key, None)
                        continue
                    if key not in pending_removal:
                        pending_removal[key] = now
                    elif now - pending_removal[key] >= self.config.settle_seconds:
                        logger.info("⏏️ 相机已拔出，等待重新插入")
                        announced.discard(key)
                        pending_removal.pop(key, None)
                if first_poll:
                    first_poll = False
                    if not devices:
                        logger.info("📷 当前没有连接相机，等待插入")
                if current_signature != last_signature:
                    logger.debug("设备/挂载变化：%s", current_signature)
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
                        logger.debug(
                            "本轮总计：新备份 %d 个，跳过 %d 个，失败 %d 个，共 %s",
                            stats.copied,
                            stats.skipped,
                            stats.failed,
                            format_size(stats.bytes_copied),
                        )
            except SourceUnavailable as exc:
                logger.warning("⚠️ 相机连接中断，本次备份停止：%s", exc)
                last_signature = None
                last_scanned_signature = None
                retry_at = None
                periodic_at = None
            except ShutdownRequested:
                logger.info("⏹️ 收到停止请求，正在结束当前任务")
                last_signature = None
                last_scanned_signature = None
                retry_at = None
                periodic_at = None
            except Exception as exc:
                logger.error("❌ 程序发生异常，但会继续运行：%s", exc)
                logger.debug("异常详情", exc_info=True)
            if self.stop_event.wait(self.config.poll_seconds):
                break
        logger.info("👋 自动备份服务已停止")


def main() -> int:
    os.environ["TZ"] = settings.TIMEZONE
    if hasattr(time, "tzset"):
        time.tzset()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        force=True,
    )
    try:
        config = Config.load()
    except ConfigError as exc:
        logger.error("❌ 配置错误：%s", exc)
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
