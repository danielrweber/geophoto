"""Keep an existing RapidRAW .rrdata cache in step with a JPEG or HEIC write.

RapidRAW stores a sidecar named like photo.jpg.rrdata. When that file is
present, RapidRAW shows its cached EXIF and does not re-read the photo.
GeoPhoto updates GPS and place fields in that cache after a successful
write. It does not create a cache that RapidRAW has not already written.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from geophoto.metadata import GeoInfo

_GPS_EXIF_KEYS = (
    "GPSLatitude",
    "GPSLatitudeRef",
    "GPSLongitude",
    "GPSLongitudeRef",
    "GPSAltitude",
    "GPSAltitudeRef",
    "GPSVersionID",
    "GPSImgDirection",
    "GPSImgDirectionRef",
)
_PLACE_EXIF = {
    "city": ("City",),
    "state": ("State", "Province-State"),
    "country": ("Country", "Country-PrimaryLocationName"),
    "country_code": ("CountryCode", "Country-PrimaryLocationCode"),
    "sublocation": ("Location", "Sub-location", "Sublocation"),
}


def rrdata_path(path: Path) -> Path:
    """RapidRAW names the cache after the photo file, including its extension."""
    return path.with_name(path.name + ".rrdata")


def refresh_rrdata(path: Path, info: GeoInfo) -> bool:
    """Update a sibling .rrdata when one already exists. Returns whether it changed."""
    cache = rrdata_path(path)
    if not cache.is_file():
        return False
    try:
        payload = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    if not isinstance(payload, dict):
        return False
    updated = _apply_geo(payload, info)
    if updated == payload:
        return False
    _write_cache(cache, updated)
    return True


def _apply_geo(payload: dict, info: GeoInfo) -> dict:
    updated = dict(payload)
    if info.has_gps:
        gps = {"lat": info.lat, "lon": info.lon}
        if info.altitude is not None:
            gps["alt"] = info.altitude
        updated["gps"] = gps
    else:
        updated.pop("gps", None)
    location = {
        "city": info.city,
        "state": info.state,
        "country": info.country,
        "country_code": info.country_code,
        "sublocation": info.sublocation,
    }
    if any(location.values()):
        updated["location"] = location
    else:
        updated.pop("location", None)
    exif = payload.get("exif")
    if isinstance(exif, dict):
        updated["exif"] = _apply_exif(dict(exif), info)
    return updated


def _apply_exif(exif: dict, info: GeoInfo) -> dict:
    for key in _GPS_EXIF_KEYS:
        exif.pop(key, None)
    if info.has_gps:
        assert info.lat is not None and info.lon is not None
        lat_ref = "N" if info.lat >= 0 else "S"
        lon_ref = "E" if info.lon >= 0 else "W"
        exif["GPSLatitude"] = f"{_dms(info.lat)} {lat_ref}"
        exif["GPSLatitudeRef"] = lat_ref
        exif["GPSLongitude"] = f"{_dms(info.lon)} {lon_ref}"
        exif["GPSLongitudeRef"] = lon_ref
        exif["GPSVersionID"] = "2.3.0.0"
        if info.altitude is not None:
            above = info.altitude >= 0
            meters = _meters(abs(info.altitude))
            exif["GPSAltitude"] = (
                f"{meters} meters above sea level" if above else f"{meters} meters below sea level"
            )
            exif["GPSAltitudeRef"] = "above sea level" if above else "below sea level"
        if info.heading is not None:
            exif["GPSImgDirection"] = _heading(info.heading)
            ref = (info.heading_ref or "T").strip().upper()
            exif["GPSImgDirectionRef"] = "T" if ref.startswith("T") else "M"
    for field, keys in _PLACE_EXIF.items():
        value = getattr(info, field)
        for key in keys:
            if value:
                exif[key] = value
            else:
                exif.pop(key, None)
    return exif


def _dms(value: float) -> str:
    absolute = abs(value)
    degrees = int(absolute)
    minutes_full = (absolute - degrees) * 60
    minutes = int(minutes_full)
    seconds = round((minutes_full - minutes) * 60, 4)
    if seconds >= 60:
        seconds = 0.0
        minutes += 1
    if minutes >= 60:
        minutes = 0
        degrees += 1
    second_text = f"{seconds:.4f}".rstrip("0").rstrip(".")
    return f"{degrees} deg {minutes} min {second_text} sec"


def _meters(value: float) -> str:
    if abs(value - round(value)) < 1e-6:
        return str(int(round(value)))
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _heading(value: float) -> str:
    if abs(value - round(value)) < 1e-6:
        return str(int(round(value)))
    return f"{value:.4f}".rstrip("0").rstrip(".")


def _write_cache(cache: Path, payload: dict) -> None:
    mode = cache.stat().st_mode
    temporary = cache.with_name(f"{cache.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    try:
        temporary.write_text(text, encoding="utf-8")
        os.chmod(temporary, mode)
        os.replace(temporary, cache)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
