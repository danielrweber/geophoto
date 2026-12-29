"""Decide which selected photos to write, then back up and write them."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from geophoto.backup import backup_once
from geophoto.metadata import GeoInfo, GeoUpdate, classify, sidecar_path, write_geo

# About 10 cm. A rewrite of the same pin is not an overwrite prompt.
GPS_EPSILON = 1e-6


@dataclass
class PhotoRef:
    id: str
    path: Path
    info: GeoInfo


@dataclass
class WritePlan:
    ready: list[PhotoRef] = field(default_factory=list)
    confirm: list[PhotoRef] = field(default_factory=list)


def needs_confirm(info: GeoInfo, update: GeoUpdate) -> bool:
    if not update.writes_gps or not info.has_gps:
        return False
    assert update.lat is not None and update.lon is not None
    assert info.lat is not None and info.lon is not None
    return abs(info.lat - update.lat) > GPS_EPSILON or abs(info.lon - update.lon) > GPS_EPSILON


def plan_writes(photos: list[PhotoRef], update: GeoUpdate, overwrite: str) -> WritePlan:
    """overwrite is ask, overwrite, or skip.

    ask writes nothing when any photo already has a different coordinate.
    skip leaves those files alone. overwrite writes the whole selection.
    """
    if overwrite not in {"ask", "overwrite", "skip"}:
        raise ValueError(f"Unknown overwrite mode {overwrite!r}")
    confirm = [photo for photo in photos if needs_confirm(photo.info, update)]
    clean = [photo for photo in photos if photo not in confirm]
    if overwrite == "ask" and confirm:
        return WritePlan(ready=[], confirm=confirm)
    if overwrite == "skip":
        return WritePlan(ready=clean, confirm=[])
    return WritePlan(ready=clean + confirm, confirm=[])


def commit(path: Path, update: GeoUpdate) -> tuple[bool, str | None]:
    """Back up the file that will change, then write. A new sidecar has no original to keep.

    Raw writes change RapidRAW's photo.xmp. An older photo.dng.xmp is left alone.
    """
    target = sidecar_path(path) if classify(path) == "raw" else path
    if target.is_file():
        backup_once(target)
    return write_geo(path, update)
