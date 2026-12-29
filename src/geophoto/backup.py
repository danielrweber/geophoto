"""One backup of a file before the first time GeoPhoto writes it."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from pathlib import Path

_lock = threading.Lock()


class BackupError(Exception):
    pass


def backup_root() -> Path:
    override = os.environ.get("GEOPHOTO_BACKUP_DIR")
    if override:
        return Path(override)
    data = os.environ.get("GEOPHOTO_DATA_DIR")
    base = Path(data) if data else Path.home() / ".local" / "share" / "geophoto"
    return base / "backups"


def backup_once(path: Path) -> Path | None:
    """Copy path if it has never been backed up. Missing files are not an error."""
    if not path.is_file():
        return None
    path = path.resolve()
    key = str(path)
    with _lock:
        index = _load_index()
        existing = index.get(key)
        if existing:
            return Path(existing)
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        dest = backup_root() / digest[:2] / digest[2:] / path.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        partial = dest.with_name(dest.name + ".partial")
        try:
            shutil.copy2(path, partial)
            os.replace(partial, dest)
        except OSError as exc:
            partial.unlink(missing_ok=True)
            raise BackupError(f"Could not back up {path.name}: {exc}") from exc
        index[key] = str(dest)
        _save_index(index)
        return dest


def _index_path() -> Path:
    return backup_root() / "index.json"


def _load_index() -> dict:
    path = _index_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_index(index: dict) -> None:
    path = _index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(index, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)
