from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import settings


class ConfigError(RuntimeError):
    """Raised when settings.py contains an invalid value."""


def _int_setting(name: str, value: object, minimum: int | None = None) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"settings.py: {name} must be an integer, got {value!r}") from exc
    if minimum is not None and parsed < minimum:
        raise ConfigError(f"settings.py: {name} must be >= {minimum}, got {parsed}")
    return parsed


def _float_setting(name: str, value: object, minimum: float | None = None) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"settings.py: {name} must be a number, got {value!r}") from exc
    if minimum is not None and parsed < minimum:
        raise ConfigError(f"settings.py: {name} must be >= {minimum}, got {parsed}")
    return parsed


@dataclass(frozen=True)
class Config:
    target_root: Path
    source_mount_root: Path
    data_dir: Path
    puid: int
    pgid: int
    poll_seconds: float
    settle_seconds: float
    rescan_seconds: float
    retry_seconds: float
    min_free_bytes: int
    log_level: str

    @property
    def state_file(self) -> Path:
        return self.data_dir / "state.json"

    @classmethod
    def load(cls) -> Config:
        target_root = Path(str(settings.TARGET_ROOT))
        source_mount_root = Path(str(settings.SOURCE_MOUNT_ROOT))
        data_dir = Path(str(settings.DATA_DIR))
        log_level = str(settings.LOG_LEVEL).strip().upper()
        if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ConfigError(f"LOG_LEVEL must be DEBUG/INFO/WARNING/ERROR, got {log_level!r}")
        if not target_root.is_dir():
            raise ConfigError(
                f"TARGET_ROOT (settings.py) does not exist or is not a directory: {target_root}"
            )
        if not source_mount_root.is_dir():
            raise ConfigError(
                f"SOURCE_MOUNT_ROOT (settings.py) does not exist or is not a directory: "
                f"{source_mount_root}"
            )
        return cls(
            target_root=target_root,
            source_mount_root=source_mount_root,
            data_dir=data_dir,
            puid=_int_setting("PUID", settings.PUID, minimum=0),
            pgid=_int_setting("PGID", settings.PGID, minimum=0),
            poll_seconds=_float_setting("POLL_INTERVAL", settings.POLL_INTERVAL, minimum=0.5),
            settle_seconds=_float_setting(
                "SETTLE_SECONDS", settings.SETTLE_SECONDS, minimum=0.0
            ),
            rescan_seconds=_float_setting(
                "RESCAN_INTERVAL", settings.RESCAN_INTERVAL, minimum=0.0
            ),
            retry_seconds=_float_setting("RETRY_SECONDS", settings.RETRY_SECONDS, minimum=1.0),
            min_free_bytes=_int_setting(
                "MIN_FREE_BYTES", settings.MIN_FREE_BYTES, minimum=0
            ),
            log_level=log_level,
        )
