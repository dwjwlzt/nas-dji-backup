from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

from . import settings

logger = logging.getLogger(__name__)

_USB_DEVICES_DIR = Path("/sys/bus/usb/devices")
_SYSFS_DEV_BLOCK = Path("/sys/dev/block")
_MOUNTINFO_ESCAPE = re.compile(r"\\([0-7]{3})")
_WINDOWS_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


@dataclass(frozen=True)
class MountRecord:
    mountpoint: Path
    source: str
    major_minor: str
    fstype: str


@dataclass(frozen=True)
class Volume:
    mountpoint: Path
    source: str
    major_minor: str
    fstype: str


@dataclass(frozen=True)
class DjiDevice:
    sys_path: Path
    vendor_id: str
    product_id: str
    manufacturer: str
    product: str
    serial: str
    model: str
    sn: str
    volumes: tuple[Volume, ...] = ()


def _unescape_mountinfo(value: str) -> str:
    return _MOUNTINFO_ESCAPE.sub(lambda match: chr(int(match.group(1), 8)), value)


def parse_mountinfo(text: str, source_root: Path) -> tuple[MountRecord, ...]:
    """Return mounted filesystems below source_root (the bind-mounted USB root)."""
    records: list[MountRecord] = []
    for line in text.splitlines():
        if " - " not in line:
            continue
        left, right = line.split(" - ", 1)
        left_parts = left.split()
        right_parts = right.split()
        if len(left_parts) < 7 or len(right_parts) < 3:
            continue
        try:
            mountpoint = Path(_unescape_mountinfo(left_parts[4]))
        except ValueError:
            continue
        if mountpoint == source_root or not mountpoint.is_relative_to(source_root):
            continue
        records.append(
            MountRecord(
                mountpoint=mountpoint,
                source=_unescape_mountinfo(right_parts[1]),
                major_minor=left_parts[2],
                fstype=right_parts[0],
            )
        )
    return tuple(records)


def is_dji_brand(manufacturer: str, product: str) -> bool:
    """Brand-level whitelist: DJI-manufactured devices and Osmo/DJI products."""
    manufacturer_folded = manufacturer.strip().casefold()
    product_folded = product.strip().casefold()
    keywords = settings.USB_MANUFACTURER_KEYWORDS
    prefixes = settings.USB_PRODUCT_PREFIXES
    if isinstance(keywords, str):
        keywords = (keywords,)
    if isinstance(prefixes, str):
        prefixes = (prefixes,)
    return any(keyword.casefold() in manufacturer_folded for keyword in keywords) or any(
        product_folded.startswith(prefix.casefold()) for prefix in prefixes
    )


def clean_path_component(value: str, fallback: str) -> str:
    value = value.strip()
    value = _WINDOWS_INVALID.sub("_", value)
    value = value.rstrip(" .")
    if value in {"", ".", ".."}:
        return fallback
    return value[:120]


def derive_model_and_sn(product: str, usb_serial: str) -> tuple[str, str]:
    """Split 'OsmoAction5pro_SN:F65E3AD8' into ('OsmoAction5pro', 'F65E3AD8')."""
    product = product.strip()
    if "_SN:" in product:
        model_part, sn_part = product.split("_SN:", 1)
    else:
        model_part, sn_part = product, usb_serial
    model = clean_path_component(model_part, "DJI_Device")
    sn = clean_path_component(sn_part, "")
    return model, sn


def _read_sysfs_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def list_dji_usb_devices() -> list[DjiDevice]:
    try:
        entries = list(_USB_DEVICES_DIR.iterdir())
    except OSError as exc:
        logger.warning("cannot list USB devices: %s", exc)
        return []
    devices: list[DjiDevice] = []
    for entry in entries:
        vendor_id = _read_sysfs_text(entry / "idVendor")
        product_id = _read_sysfs_text(entry / "idProduct")
        if not vendor_id or not product_id:
            continue
        manufacturer = _read_sysfs_text(entry / "manufacturer")
        product = _read_sysfs_text(entry / "product")
        if not is_dji_brand(manufacturer, product):
            continue
        try:
            sys_path = entry.resolve()
        except OSError:
            continue
        serial = _read_sysfs_text(entry / "serial")
        model, sn = derive_model_and_sn(product, serial)
        devices.append(
            DjiDevice(
                sys_path=sys_path,
                vendor_id=vendor_id,
                product_id=product_id,
                manufacturer=manufacturer,
                product=product,
                serial=serial,
                model=model,
                sn=sn,
            )
        )
    return devices


def read_mounts(source_root: Path) -> tuple[MountRecord, ...]:
    try:
        text = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        logger.warning("cannot read /proc/self/mountinfo: %s", exc)
        return ()
    return parse_mountinfo(text, source_root)


def discover_devices(source_root: Path) -> tuple[DjiDevice, ...]:
    """Find DJI USB devices that have at least one mounted volume under source_root."""
    usb_devices = list_dji_usb_devices()
    if not usb_devices:
        return ()
    mounts = read_mounts(source_root)
    volumes_by_usb: dict[Path, list[MountRecord]] = {device.sys_path: [] for device in usb_devices}
    for mount in mounts:
        block_path = Path(os.path.realpath(str(_SYSFS_DEV_BLOCK / mount.major_minor)))
        for device in usb_devices:
            if block_path.is_relative_to(device.sys_path):
                volumes_by_usb[device.sys_path].append(mount)
                break

    result: list[DjiDevice] = []
    for device in usb_devices:
        records = volumes_by_usb[device.sys_path]
        if not records:
            logger.debug("DJI USB device %s has no mounted volume", device.product)
            continue
        unique: dict[tuple[str, str], Volume] = {}
        for record in records:
            key = (record.major_minor, str(record.mountpoint))
            unique[key] = Volume(
                mountpoint=record.mountpoint,
                source=record.source,
                major_minor=record.major_minor,
                fstype=record.fstype,
            )
        volumes = tuple(sorted(unique.values(), key=lambda volume: str(volume.mountpoint)))
        result.append(replace(device, volumes=volumes))
    return tuple(sorted(result, key=lambda device: str(device.sys_path)))


def signature(devices: tuple[DjiDevice, ...]) -> tuple[object, ...]:
    return tuple(
        (
            str(device.sys_path),
            device.model,
            device.sn,
            tuple(sorted((volume.major_minor, str(volume.mountpoint)) for volume in device.volumes)),
        )
        for device in devices
    )
