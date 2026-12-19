"""Local settings. The Immich API key stays in this file, mode 0600, never the repo."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path


def config_dir() -> Path:
    override = os.environ.get("GEOPHOTO_CONFIG_DIR")
    if override:
        return Path(override)
    return Path.home() / ".config" / "geophoto"


def settings_path() -> Path:
    return config_dir() / "settings.json"


@dataclass
class Settings:
    immich_url: str = ""
    immich_api_key: str = ""
    path_prefix_local: str = ""
    path_prefix_remote: str = ""
    last_folder: str = ""
    map_style: str = "theme"

    @property
    def immich_configured(self) -> bool:
        return bool(self.immich_url.strip() and self.immich_api_key.strip())


MAP_STYLES = ("street", "terrain", "theme")


def normalize_map_style(value: object) -> str:
    style = str(value or "").strip().lower()
    return style if style in MAP_STYLES else "theme"


def load_settings() -> Settings:
    path = settings_path()
    if not path.is_file():
        return Settings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return Settings()
    if not isinstance(raw, dict):
        return Settings()
    return Settings(
        immich_url=str(raw.get("immich_url") or ""),
        immich_api_key=str(raw.get("immich_api_key") or ""),
        path_prefix_local=str(raw.get("path_prefix_local") or ""),
        path_prefix_remote=str(raw.get("path_prefix_remote") or ""),
        last_folder=str(raw.get("last_folder") or ""),
        map_style=normalize_map_style(raw.get("map_style")),
    )


def save_settings(settings: Settings) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "immich_url": settings.immich_url.strip(),
        "immich_api_key": settings.immich_api_key.strip(),
        "path_prefix_local": settings.path_prefix_local.strip(),
        "path_prefix_remote": settings.path_prefix_remote.strip(),
        "last_folder": settings.last_folder.strip(),
        "map_style": normalize_map_style(settings.map_style),
    }
    temporary = path.with_suffix(".json.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    descriptor = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    os.chmod(path, 0o600)
