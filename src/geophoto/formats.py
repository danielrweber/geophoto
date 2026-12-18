"""Coordinate display formats.

dd is signed decimal degrees. ddh, dms, and ddm use hemisphere letters.
"""

from __future__ import annotations

FORMATS = ("dd", "ddh", "dms", "ddm")


def format_coord(lat: float, lon: float, fmt: str = "dd") -> str:
    if fmt not in FORMATS:
        raise ValueError(f"Unknown format {fmt!r}. Use one of: {', '.join(FORMATS)}")
    if fmt == "dd":
        return f"{lat:.6f}, {lon:.6f}"
    if fmt == "ddh":
        return f"{_ddh(lat, 'N', 'S')}, {_ddh(lon, 'E', 'W')}"
    if fmt == "dms":
        return f"{_dms(lat, 'N', 'S')}, {_dms(lon, 'E', 'W')}"
    return f"{_ddm(lat, 'N', 'S')}, {_ddm(lon, 'E', 'W')}"


def _hemi(value: float, pos: str, neg: str) -> tuple[float, str]:
    return abs(value), pos if value >= 0 else neg


def _ddh(value: float, pos: str, neg: str) -> str:
    mag, hemi = _hemi(value, pos, neg)
    return f"{mag:.6f}° {hemi}"


def _dms_parts(value: float) -> tuple[int, int, float]:
    mag = abs(value)
    degrees = int(mag)
    minutes_float = (mag - degrees) * 60
    minutes = int(minutes_float)
    seconds = round((minutes_float - minutes) * 60, 2)
    if seconds >= 60:
        seconds = 0.0
        minutes += 1
    if minutes >= 60:
        minutes = 0
        degrees += 1
    return degrees, minutes, seconds


def _dms(value: float, pos: str, neg: str) -> str:
    _, hemi = _hemi(value, pos, neg)
    degrees, minutes, seconds = _dms_parts(value)
    return f"{degrees}°{minutes:02d}'{seconds:05.2f}\" {hemi}"


def _ddm(value: float, pos: str, neg: str) -> str:
    mag, hemi = _hemi(value, pos, neg)
    degrees = int(mag)
    minutes = round((mag - degrees) * 60, 3)
    if minutes >= 60:
        minutes = 0.0
        degrees += 1
    return f"{degrees}°{minutes:06.3f}' {hemi}"
