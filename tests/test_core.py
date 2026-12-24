from __future__ import annotations

import os
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path

from action5_backup.archive import (
    SourceFile,
    TimelapseUnit,
    build_sequence_dates,
    date_directory,
    date_for_regular_file,
    parse_capture,
    resolve_timelapse_date,
    scan_mounts,
    target_relative_for_regular,
)
from action5_backup.config import Config
from action5_backup.copying import (
    PART_SUFFIX,
    ShutdownRequested,
    copy_file,
    find_target_path,
)
from action5_backup.discovery import (
    DjiDevice,
    Volume,
    derive_model_and_sn,
    is_dji_brand,
    parse_mountinfo,
)
from action5_backup.service import BackupService
from action5_backup.state import StateStore


def touch(path: Path, content: bytes, when: datetime) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    timestamp = when.timestamp()
    os.utime(path, (timestamp, timestamp))


def make_config(root: Path) -> Config:
    return Config(
        target_root=root / "target",
        source_mount_root=root / "vol00",
        data_dir=root / "data",
        puid=0,
        pgid=0,
        poll_seconds=1.0,
        settle_seconds=0.0,
        rescan_seconds=0.0,
        retry_seconds=1.0,
        min_free_bytes=0,
        log_level="DEBUG",
    )


def make_device(mountpoint: Path) -> DjiDevice:
    return DjiDevice(
        sys_path=Path("/sys/fake/usb/2-3"),
        vendor_id="0506",
        product_id="8002",
        manufacturer="DJI",
        product="OsmoAction5pro_SN:TEST",
        serial="123456789ABCDEF",
        model="OsmoAction5pro",
        sn="TEST",
        volumes=(
            Volume(
                mountpoint=mountpoint,
                source="/dev/sdz",
                major_minor="8:99",
                fstype="exfat",
            ),
        ),
    )


class ArchiveRulesTest(unittest.TestCase):
    def test_parse_capture(self) -> None:
        self.assertEqual(parse_capture("DJI_20261224223032_0001_D.MP4"), ("20261224", "0001"))
        self.assertEqual(parse_capture("DJI_20261224223032_0001_D.LRF"), ("20261224", "0001"))
        self.assertIsNone(parse_capture("DJI_20261340223032_0001_D.MP4"))
        self.assertIsNone(parse_capture("TIMELAPSE_0001.JPG"))

    def test_resolve_timelapse_dates(self) -> None:
        def unit(seq: str, dates: frozenset[str]) -> TimelapseUnit:
            return TimelapseUnit(name=f"001_{seq}", seq=seq, files=(), mtime_dates=dates)

        self.assertEqual(
            resolve_timelapse_date(unit("0002", frozenset({"20260821"})), {"0002": {"20260821"}}),
            ("20260821", "sequence-mtime"),
        )
        self.assertEqual(
            resolve_timelapse_date(unit("0002", frozenset({"20260821"})), {"0002": {"20260901"}}),
            ("20260821", "mtime-over-video"),
        )
        self.assertEqual(
            resolve_timelapse_date(unit("0002", frozenset({"20260821"})), {}),
            ("20260821", "mtime"),
        )
        self.assertEqual(
            resolve_timelapse_date(unit("0009", frozenset()), {}),
            (None, "undetermined"),
        )

    def test_target_relative_rules(self) -> None:
        def item(relative: str) -> SourceFile:
            return SourceFile(
                path=Path("/vol00/x") / relative,
                relative=Path(relative),
                size=1,
                mtime=0.0,
                mountpoint=Path("/vol00/x"),
            )

        self.assertEqual(target_relative_for_regular(item("DJI_001/a.MP4")), Path("a.MP4"))
        self.assertEqual(target_relative_for_regular(item("a.MP4")), Path("a.MP4"))
        self.assertEqual(
            target_relative_for_regular(item("OTHER/sub/a.txt")), Path("OTHER/sub/a.txt")
        )
        self.assertEqual(date_directory(Path("/target"), "Cam", "20261224"), Path("/target/Cam/2026/12/24"))


class BackupIntegrationTest(unittest.TestCase):
    def test_backup_dates_timelapse_conflict_and_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            volume = root / "vol00" / "SD_Card"
            dcim = volume / "DCIM"
            day = datetime(2026, 12, 24, 22, 30, 32)
            touch(dcim / "DJI_001" / "DJI_20261224223032_0001_D.MP4", b"0123456789ab", day)
            touch(dcim / "DJI_001" / "DJI_20261224223032_0001_D.LRF", b"12345", day)
            touch(dcim / "DJI_001" / "extra.flac", b"music!", datetime(2026, 12, 24, 12, 0, 0))
            touch(
                dcim / "TIMELAPSE" / "001_0001" / "TIMELAPSE_0001.JPG",
                b"jpg1",
                datetime(2026, 12, 24, 22, 31, 0),
            )
            touch(
                dcim / "TIMELAPSE" / "001_0001" / "TIMELAPSE_0002.JPG",
                b"jpg2",
                datetime(2026, 12, 24, 22, 31, 3),
            )
            touch(
                dcim / "TIMELAPSE" / "001_9999" / "TIMELAPSE_0001.JPG",
                b"jpg3",
                datetime(2026, 7, 4, 10, 0, 0),
            )
            touch(dcim / "OTHER" / "readme.txt", b"abc", datetime(2026, 12, 24, 9, 0, 0))
            touch(volume / "MISC" / "JUNK.bin", b"junk", datetime(2026, 12, 24, 9, 0, 0))

            config = make_config(root)
            target_root = config.target_root
            original = (
                target_root
                / "OsmoAction5pro"
                / "2026"
                / "12"
                / "24"
                / "DJI_20261224223032_0001_D.MP4"
            )
            touch(original, b"old", day)

            service = BackupService(config)
            stats = service.backup_device(make_device(volume))
            self.assertEqual(stats.failed, 0)
            self.assertEqual(stats.copied, 7)
            self.assertEqual(original.read_bytes(), b"old")
            self.assertEqual(
                original.with_name("DJI_20261224223032_0001_D_1.MP4").read_bytes(),
                b"0123456789ab",
            )
            date_dir = target_root / "OsmoAction5pro" / "2026" / "12" / "24"
            self.assertTrue((date_dir / "DJI_20261224223032_0001_D.LRF").is_file())
            self.assertTrue((date_dir / "extra.flac").is_file())
            self.assertTrue((date_dir / "001_0001" / "TIMELAPSE_0001.JPG").is_file())
            self.assertTrue((date_dir / "001_0001" / "TIMELAPSE_0002.JPG").is_file())
            self.assertTrue(
                (
                    target_root
                    / "OsmoAction5pro"
                    / "2026"
                    / "07"
                    / "04"
                    / "001_9999"
                    / "TIMELAPSE_0001.JPG"
                ).is_file()
            )
            self.assertTrue((date_dir / "OTHER" / "readme.txt").is_file())
            self.assertFalse(any(path.name.startswith("JUNK") for path in target_root.rglob("*")))
            self.assertFalse(list(target_root.rglob(f"*{PART_SUFFIX}")))

            second = service.backup_device(make_device(volume))
            self.assertEqual(second.failed, 0)
            self.assertEqual(second.copied, 0)
            self.assertEqual(second.skipped, 7)
            self.assertEqual(len(list(target_root.rglob("*.MP4"))), 2)


class CopyingTest(unittest.TestCase):
    def test_find_target_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "a.mp4").write_bytes(b"0123456789")
            self.assertIsNone(find_target_path(directory, "a.mp4", 10))
            self.assertEqual(find_target_path(directory, "a.mp4", 5), directory / "a_1.mp4")
            (directory / "a_1.mp4").write_bytes(b"1234")
            self.assertEqual(find_target_path(directory, "a.mp4", 5), directory / "a_2.mp4")

    def test_find_target_path_with_planned_reservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            reserved = {directory / "a.mp4"}
            self.assertEqual(
                find_target_path(directory, "a.mp4", 10, reserved),
                directory / "a_1.mp4",
            )

    def test_copy_file_stop_removes_partial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.bin"
            source.write_bytes(b"x" * (5 * 1024 * 1024))
            destination = root / "target" / "source.bin"
            stop_event = threading.Event()
            stop_event.set()
            with self.assertRaises(ShutdownRequested):
                copy_file(source, destination, source.stat().st_size, stop_event=stop_event)
            self.assertFalse(destination.exists())
            self.assertFalse(destination.with_name(destination.name + PART_SUFFIX).exists())


class StateTest(unittest.TestCase):
    def test_same_model_two_serials_are_separated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target_root = root / "target"
            state = StateStore(root / "state.json")
            self.assertEqual(state.resolve_directory(target_root, "Cam", "SN1"), "Cam")
            (target_root / "Cam").mkdir(parents=True)
            (target_root / "Cam" / "file.txt").write_text("x", encoding="utf-8")
            state.save()

            self.assertEqual(state.resolve_directory(target_root, "Cam", "SN2"), "Cam_SN2")
            self.assertFalse((target_root / "Cam").exists())
            self.assertTrue((target_root / "Cam_SN1" / "file.txt").is_file())
            self.assertEqual(
                state.snapshot()["Cam"],
                {"SN1": "Cam_SN1", "SN2": "Cam_SN2"},
            )
            state.save()

            reloaded = StateStore(root / "state.json")
            reloaded.load()
            self.assertEqual(reloaded.resolve_directory(target_root, "Cam", "SN1"), "Cam_SN1")
            self.assertEqual(reloaded.resolve_directory(target_root, "Cam", "SN2"), "Cam_SN2")


class DiscoveryPureTest(unittest.TestCase):
    def test_parse_mountinfo(self) -> None:
        text = (
            "55 30 8:48 / /vol00/File-Stor_Gadget rw,relatime shared:1 - exfat /dev/sdd rw\n"
            "56 30 8:32 / /vol00/File-Stor_Gadget_1 rw,relatime shared:1 - exfat /dev/sdc rw\n"
            "57 30 8:64 / /vol00/My\\040Disk rw,relatime shared:1 - exfat /dev/sde rw\n"
            "58 30 0:5 / /other rw,relatime shared:1 - tmpfs tmpfs rw\n"
        )
        records = parse_mountinfo(text, Path("/vol00"))
        self.assertEqual([record.mountpoint.as_posix() for record in records], [
            "/vol00/File-Stor_Gadget",
            "/vol00/File-Stor_Gadget_1",
            "/vol00/My Disk",
        ])
        self.assertEqual(records[0].source, "/dev/sdd")
        self.assertEqual(records[2].major_minor, "8:64")

    def test_brand_and_identity(self) -> None:
        self.assertTrue(is_dji_brand("DJI", "OsmoAction5pro_SN:F65E3AD8"))
        self.assertTrue(is_dji_brand("DJI Technology Co., Ltd.", "Osmo360_SN:E5EEF33E"))
        self.assertTrue(is_dji_brand("", "OsmoAction5pro_SN:F65E3AD8"))
        self.assertFalse(is_dji_brand("Linux", "File-Stor Gadget"))
        self.assertEqual(
            derive_model_and_sn("OsmoAction5pro_SN:F65E3AD8", "123456789ABCDEF"),
            ("OsmoAction5pro", "F65E3AD8"),
        )
        self.assertEqual(derive_model_and_sn("Osmo360_SN:E5EEF33E", ""), ("Osmo360", "E5EEF33E"))


if __name__ == "__main__":
    unittest.main()
