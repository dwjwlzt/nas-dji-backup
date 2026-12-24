from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from . import settings


class ConfigError(RuntimeError):
    """Raised when the environment configuration is invalid."""


def _env_int(name: str, default: int, minimum: int | None = None) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if minimum is not None and value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


def _env_float(name: str, default: float, minimum: float | None = None) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if minimum is not None and value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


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
    def from_env(cls) -> Config:
        target_root = Path(settings.TARGET_ROOT)
        source_mount_root = Path(settings.SOURCE_MOUNT_ROOT)
        data_dir = Path(os.environ.get("DATA_DIR", "/app/data"))
        log_level = os.environ.get("LOG_LEVEL", "INFO").strip().upper()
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
            puid=_env_int("PUID", 1000, minimum=0),
            pgid=_env_int("PGID", 1001, minimum=0),
            poll_seconds=_env_float("POLL_INTERVAL", 3.0, minimum=0.5),
            settle_seconds=_env_float("SETTLE_SECONDS", 8.0, minimum=0.0),
            rescan_seconds=_env_float("RESCAN_INTERVAL", 300.0, minimum=0.0),
            retry_seconds=_env_float("RETRY_SECONDS", 30.0, minimum=1.0),
            min_free_bytes=_env_int("MIN_FREE_BYTES", 512 * 1024 * 1024, minimum=0),
            log_level=log_level,
        )
