from __future__ import annotations

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)


class StateStore:
    """Persistent mapping of model/serial to a device directory name."""

    def __init__(self, path: Path, uid: int = 0, gid: int = 0) -> None:
        self.path = path
        self.uid = uid
        self.gid = gid
        self._devices: dict[str, dict[str, str]] = {}
        self._dirty = False

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            raw_devices = payload.get("devices", {}) if isinstance(payload, dict) else {}
            if not isinstance(raw_devices, dict):
                raise ValueError("'devices' is not an object")
            devices: dict[str, dict[str, str]] = {}
            for model, serials in raw_devices.items():
                if not isinstance(model, str) or not isinstance(serials, dict):
                    continue
                devices[model] = {
                    str(serial): str(directory)
                    for serial, directory in serials.items()
                    if isinstance(serial, str) and isinstance(directory, str)
                }
            self._devices = devices
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            logger.error("cannot read state file %s: %s", self.path, exc)
            if isinstance(exc, (json.JSONDecodeError, ValueError)):
                corrupt = self.path.with_name(self.path.name + ".corrupt")
                try:
                    os.replace(self.path, corrupt)
                    logger.error("moved unreadable state file to %s", corrupt)
                except OSError:
                    pass
            self._devices = {}

    def save(self) -> None:
        if not self._dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "devices": self._devices}
        tmp_path = self.path.with_name(self.path.name + ".tmp")
        try:
            with tmp_path.open("w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.path)
        finally:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
        if hasattr(os, "chown"):
            try:
                os.chown(self.path, self.uid, self.gid)
            except OSError:
                logger.debug("chown state file failed", exc_info=True)
        self._dirty = False

    @staticmethod
    def _unique_name(base: str, taken: set[str]) -> str:
        candidate = base
        index = 2
        while candidate in taken:
            candidate = f"{base}_{index}"
            index += 1
        return candidate

    def resolve_directory(self, target_root: Path, model: str, sn: str) -> str:
        serials = self._devices.setdefault(model, {})
        if sn in serials:
            return serials[sn]
        if not serials:
            serials[sn] = model
            self._dirty = True
            return model

        if len(serials) == 1:
            existing_sn, existing_dir = next(iter(serials.items()))
            if existing_dir == model:
                suffix = existing_sn or "1"
                new_existing_dir = self._unique_name(f"{model}_{suffix}", set())
                if new_existing_dir != existing_dir:
                    source = target_root / existing_dir
                    destination = target_root / new_existing_dir
                    if destination.exists():
                        logger.warning(
                            "cannot rename %s to %s: destination already exists",
                            source,
                            destination,
                        )
                    else:
                        if source.exists():
                            try:
                                source.rename(destination)
                                logger.info(
                                    "renamed device directory %s -> %s",
                                    existing_dir,
                                    new_existing_dir,
                                )
                            except OSError as exc:
                                logger.warning(
                                    "cannot rename %s to %s: %s",
                                    source,
                                    destination,
                                    exc,
                                )
                                new_existing_dir = existing_dir
                        serials[existing_sn] = new_existing_dir
                        self._dirty = True

        taken = set(serials.values())
        suffix = sn or str(len(serials) + 1)
        new_dir = self._unique_name(f"{model}_{suffix}", taken)
        serials[sn] = new_dir
        self._dirty = True
        return new_dir

    def snapshot(self) -> dict[str, dict[str, str]]:
        return {model: dict(serials) for model, serials in self._devices.items()}
