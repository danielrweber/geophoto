"""Read and write photo location metadata with ExifTool.

JPEG and TIFF get EXIF GPS, IPTC IIM, and XMP. HEIC and other non-raw
images get EXIF GPS and XMP, and no IPTC IIM. Raw files, including DNG,
are not modified. Their sidecar follows RapidRAW: IMG_0001.xmp.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from pathlib import Path

JPEG_EXT = {".jpg", ".jpeg", ".jpe", ".jfif"}
TIFF_EXT = {".tif", ".tiff"}
HEIC_EXT = {".heic", ".heif", ".hif"}
OTHER_EMBED_EXT = {".png", ".webp", ".avif", ".jxl", ".gif"}
RAW_EXT = {
    ".dng",
    ".cr2",
    ".cr3",
    ".nef",
    ".nrw",
    ".arw",
    ".srf",
    ".sr2",
    ".orf",
    ".rw2",
    ".pef",
    ".raf",
    ".raw",
    ".rwl",
    ".dcr",
    ".kdc",
    ".srw",
    ".x3f",
    ".erf",
    ".mef",
    ".mos",
    ".3fr",
    ".fff",
    ".iiq",
    ".rwz",
    ".gpr",
}
PHOTO_EXT = JPEG_EXT | TIFF_EXT | HEIC_EXT | OTHER_EMBED_EXT | RAW_EXT

_XMP_NS = {
    "exif": "http://ns.adobe.com/exif/1.0/",
    "photoshop": "http://ns.adobe.com/photoshop/1.0/",
    "iptcCore": "http://iptc.org/std/Iptc4xmpCore/1.0/xmlns/",
    "iptcExt": "http://iptc.org/std/Iptc4xmpExt/2008-02-29/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
}
_FIELD_PROPS = {
    "city": (("photoshop", "City"), ("iptcExt", "LocationCreatedCity")),
    "state": (("photoshop", "State"), ("iptcExt", "LocationCreatedProvinceState")),
    "country": (("photoshop", "Country"), ("iptcExt", "LocationCreatedCountryName")),
    "country_code": (("iptcCore", "CountryCode"), ("iptcExt", "LocationCreatedCountryCode")),
    "sublocation": (("iptcCore", "Location"), ("iptcExt", "LocationCreatedSublocation")),
    "altitude": (("exif", "GPSAltitude"), ("exif", "GPSAltitudeRef")),
    "heading": (("exif", "GPSImgDirection"), ("exif", "GPSImgDirectionRef")),
}
_PLACE_FIELDS = ("city", "state", "country", "country_code", "sublocation")

_TAKEN_RE = re.compile(
    r"(\d{4})[:\-](\d{2})[:\-](\d{2})(?:[ T](\d{2}):(\d{2}):(\d{2}))?"
)


class MetadataError(Exception):
    pass


@dataclass
class GeoInfo:
    lat: float | None = None
    lon: float | None = None
    altitude: float | None = None
    heading: float | None = None
    heading_ref: str | None = None
    city: str = ""
    state: str = ""
    country: str = ""
    country_code: str = ""
    sublocation: str = ""
    taken: str | None = None
    date: str | None = None

    @property
    def has_gps(self) -> bool:
        return self.lat is not None and self.lon is not None


@dataclass
class GeoUpdate:
    """Fields left as None are not changed. An empty string clears a place name.

    Numeric clears use the matching clear_* flag.
    """

    lat: float | None = None
    lon: float | None = None
    altitude: float | None = None
    write_altitude: bool = False
    clear_altitude: bool = False
    heading: float | None = None
    heading_ref: str | None = None
    write_heading: bool = False
    clear_heading: bool = False
    city: str | None = None
    state: str | None = None
    country: str | None = None
    country_code: str | None = None
    sublocation: str | None = None

    @property
    def writes_gps(self) -> bool:
        return self.lat is not None and self.lon is not None


def apply_written(info: GeoInfo, update: GeoUpdate) -> GeoInfo:
    """The location left on a file after update is written.

    Used when the write succeeded but a reread did not return the file, so the
    library can show the new place instead of the pre-write record.
    """
    merged = replace(info)
    if update.lat is not None and update.lon is not None:
        merged.lat = update.lat
        merged.lon = update.lon
    if update.clear_altitude:
        merged.altitude = None
    elif update.write_altitude and update.altitude is not None:
        merged.altitude = update.altitude
    if update.clear_heading:
        merged.heading = None
        merged.heading_ref = None
    elif update.write_heading and update.heading is not None:
        merged.heading = 0.0 if update.heading == 360 else update.heading
        merged.heading_ref = _direction_ref(update)
    for field in ("city", "state", "country", "country_code", "sublocation"):
        incoming = getattr(update, field)
        if incoming is not None:
            text = incoming.strip()
            setattr(merged, field, text.upper() if field == "country_code" else text)
    return merged


def exiftool_bin() -> str:
    return os.environ.get("EXIFTOOL") or "exiftool"


def exiftool_version() -> tuple[int, ...]:
    if shutil.which(exiftool_bin()) is None and os.environ.get("EXIFTOOL") is None:
        return ()
    try:
        completed = subprocess.run(
            [exiftool_bin(), "-ver"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ()
    parts = []
    for piece in (completed.stdout or "").strip().split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def require_exiftool() -> None:
    if shutil.which(exiftool_bin()) is None and not Path(exiftool_bin()).is_file():
        raise MetadataError(
            "ExifTool is not installed. On Arch: sudo pacman -S perl-image-exiftool. "
            "On Debian or Ubuntu: sudo apt install libimage-exiftool-perl."
        )


def classify(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in JPEG_EXT:
        return "jpeg"
    if ext in TIFF_EXT:
        return "tiff"
    if ext in HEIC_EXT:
        return "heic"
    if ext in RAW_EXT:
        return "raw"
    if ext in OTHER_EMBED_EXT:
        return "image"
    raise MetadataError(f"{path.name} is not a supported photo.")


def is_photo(path: Path) -> bool:
    return path.suffix.lower() in PHOTO_EXT


def sidecar_path(path: Path) -> Path:
    """RapidRAW sidecar name: stem plus .xmp, such as IMG_0001.xmp."""
    return path.with_suffix(".xmp")


def legacy_sidecar_path(path: Path) -> Path:
    """Older GeoPhoto sidecar name: full filename plus .xmp, such as IMG_0001.DNG.xmp."""
    return path.with_name(path.name + ".xmp")


def read_sidecar_path(path: Path) -> Path | None:
    """The sidecar GeoPhoto reads for a raw file.

    Prefer RapidRAW's IMG_0001.xmp. If that file is missing, fall back to an
    older GeoPhoto IMG_0001.DNG.xmp. JPEG and other embedded photos do not
    read a sidecar, because IMG_0001.xmp can belong to a raw with the same stem.
    """
    if classify(path) != "raw":
        return None
    preferred = sidecar_path(path)
    if preferred.is_file():
        return preferred
    legacy = legacy_sidecar_path(path)
    if legacy != preferred and legacy.is_file():
        return legacy
    return None


def read_info(path: Path) -> GeoInfo:
    require_exiftool()
    infos = read_many([path])
    return infos.get(str(path), GeoInfo())


def read_many(paths: list[Path]) -> dict[str, GeoInfo]:
    """Read embedded metadata. A missing file is omitted, not treated as empty.

    A RapidRAW IMG_0001.xmp overlays the location fields it actually has.
    Missing coordinates, altitude, heading, and place names still come from
    the raw file or from an older IMG_0001.DNG.xmp. An ExifTool toolkit stamp
    is not treated as a complete record. Empty location tags in IMG_0001.xmp
    are clears, so those fields stay empty instead of coming back from the
    raw file or from IMG_0001.DNG.xmp. If IMG_0001.xmp is missing, an older
    GeoPhoto IMG_0001.DNG.xmp is still read. JPEG and other embedded photos
    ignore sidecars, so a clear is not filled back in from a leftover file.
    """
    require_exiftool()
    unique: list[Path] = []
    seen: set[str] = set()
    sidecars: dict[str, tuple[Path | None, Path | None]] = {}
    for path in paths:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)
        if classify(path) == "raw":
            preferred = sidecar_path(path)
            preferred_file = preferred if preferred.is_file() else None
            legacy = legacy_sidecar_path(path)
            legacy_file = legacy if legacy != preferred and legacy.is_file() else None
            if preferred_file is not None or legacy_file is not None:
                sidecars[key] = (preferred_file, legacy_file)
    to_read = list(unique)
    for preferred_file, legacy_file in sidecars.values():
        if preferred_file is not None:
            to_read.append(preferred_file)
        if legacy_file is not None:
            to_read.append(legacy_file)
    raw = _exif_batch(to_read) if to_read else {}
    out: dict[str, GeoInfo] = {}
    for path in unique:
        tags = _tags_for(raw, path)
        if tags is None:
            continue
        info = _info_from_tags(tags)
        pair = sidecars.get(str(path))
        if pair is not None:
            info = _merge_raw_sidecars(info, raw, pair[0], pair[1])
        out[str(path)] = info
        out[str(path.resolve())] = info
    return out


def write_geo(path: Path, update: GeoUpdate) -> tuple[bool, str | None]:
    """Update location metadata in place. Returns whether anything changed, and a warning.

    Raw bytes are not opened for writing. The raw sidecar is RapidRAW's
    IMG_0001.xmp. An existing file is edited in place: ExifTool changes the
    GPS, elevation, heading, and place tags and leaves every other tag in the
    packet, including title, description, keywords, rating, and pick. If a raw
    file has no XMP yet, GeoPhoto creates IMG_0001.xmp as a normal XMP packet
    with the location fields. An older IMG_0001.DNG.xmp is not written or
    deleted. JPEG, HEIC, and the other embedded formats are updated in the
    photo itself. The warning is a note such as an old ExifTool on HEIC. A raw
    sidecar stays a complete location record so a later heading-only edit does
    not drop coordinates already stored beside the file.
    """
    require_exiftool()
    _validate(update)
    kind = classify(path)
    warning = None
    cleared = update
    prior_clears: set[str] = set()
    if kind == "raw":
        update = _complete_raw_update(path, update)
        target = sidecar_path(path)
        prior_clears = _sidecar_cleared_fields(target) if target.exists() else set()
        args = _xmp_args(update)
        if not target.exists() and not _raw_update_has_values(update):
            _write_empty_sidecar(target)
    else:
        target = path
        args = _embed_args(update, iptc=kind in {"jpeg", "tiff"})
        if kind == "heic":
            version = exiftool_version()
            if version and version < (13, 49):
                warning = (
                    f"ExifTool {'.'.join(str(part) for part in version)} wrote this HEIC. "
                    "iPhone motion photos are safer with ExifTool 13.49 or newer."
                )
    if not args:
        return False, warning
    _run_exiftool(
        [
            "-overwrite_original_in_place",
            "-m",
            "-charset",
            "utf8",
            "-charset",
            "filename=utf8",
            *args,
            str(target),
        ]
    )
    if kind == "raw":
        _persist_sidecar_clears(target, cleared, prior_clears)
    if kind in {"jpeg", "heic"}:
        from geophoto.rapidraw_cache import refresh_rrdata

        try:
            refresh_rrdata(path, read_info(path))
        except (MetadataError, OSError) as exc:
            cache_warning = f"Wrote the photo, but could not update the RapidRAW cache: {exc}"
            warning = f"{warning} {cache_warning}" if warning else cache_warning
    return True, warning


def _validate(update: GeoUpdate) -> None:
    if (update.lat is None) ^ (update.lon is None):
        raise MetadataError("Latitude and longitude are written together.")
    if update.lat is not None:
        if not -90 <= update.lat <= 90:
            raise MetadataError("Latitude must be between -90 and 90.")
        if not -180 <= update.lon <= 180:
            raise MetadataError("Longitude must be between -180 and 180.")
    if update.write_heading and update.heading is not None:
        if not 0 <= update.heading <= 360:
            raise MetadataError("Heading must be between 0 and 360 degrees.")
    if update.write_altitude and update.altitude is None and not update.clear_altitude:
        raise MetadataError("Altitude was marked for writing but had no value.")


def _embed_args(update: GeoUpdate, *, iptc: bool) -> list[str]:
    args: list[str] = []
    if update.lat is not None and update.lon is not None:
        lat_ref = "N" if update.lat >= 0 else "S"
        lon_ref = "E" if update.lon >= 0 else "W"
        args += [
            f"-GPSLatitude={abs(update.lat):.8f}",
            f"-GPSLatitudeRef={lat_ref}",
            f"-GPSLongitude={abs(update.lon):.8f}",
            f"-GPSLongitudeRef={lon_ref}",
            f"-XMP-exif:GPSLatitude={update.lat:.8f}",
            f"-XMP-exif:GPSLongitude={update.lon:.8f}",
        ]
    if update.clear_altitude:
        args += [
            "-GPSAltitude=",
            "-GPSAltitudeRef=",
            "-XMP-exif:GPSAltitude=",
            "-XMP-exif:GPSAltitudeRef=",
        ]
    elif update.write_altitude and update.altitude is not None:
        ref = "Above Sea Level" if update.altitude >= 0 else "Below Sea Level"
        args += [
            f"-GPSAltitude={abs(update.altitude):.3f}",
            f"-GPSAltitudeRef={ref}",
            f"-XMP-exif:GPSAltitude={abs(update.altitude):.3f}",
            f"-XMP-exif:GPSAltitudeRef={ref}",
        ]
    if update.clear_heading:
        args += [
            "-GPSImgDirection=",
            "-GPSImgDirectionRef=",
            "-XMP-exif:GPSImgDirection=",
            "-XMP-exif:GPSImgDirectionRef=",
        ]
    elif update.write_heading and update.heading is not None:
        heading = 0.0 if update.heading == 360 else update.heading
        ref = _direction_ref(update)
        args += [
            f"-GPSImgDirection={heading:.4f}",
            f"-GPSImgDirectionRef={ref}",
            f"-XMP-exif:GPSImgDirection={heading:.4f}",
            f"-XMP-exif:GPSImgDirectionRef={ref}",
        ]
    place_args, wrote_iptc = _place_args(update, iptc=iptc)
    args += place_args
    if wrote_iptc:
        args.append("-IPTC:CodedCharacterSet=UTF8")
    return args


def _xmp_args(update: GeoUpdate) -> list[str]:
    """Sidecar tags. ExifTool stores the hemisphere in the XMP GPS number."""
    args: list[str] = []
    if update.lat is not None and update.lon is not None:
        args += [
            f"-XMP-exif:GPSLatitude={update.lat:.8f}",
            f"-XMP-exif:GPSLongitude={update.lon:.8f}",
        ]
    if update.clear_altitude:
        args += ["-XMP-exif:GPSAltitude=", "-XMP-exif:GPSAltitudeRef="]
    elif update.write_altitude and update.altitude is not None:
        ref = "Above Sea Level" if update.altitude >= 0 else "Below Sea Level"
        args += [
            f"-XMP-exif:GPSAltitude={abs(update.altitude):.3f}",
            f"-XMP-exif:GPSAltitudeRef={ref}",
        ]
    if update.clear_heading:
        args += ["-XMP-exif:GPSImgDirection=", "-XMP-exif:GPSImgDirectionRef="]
    elif update.write_heading and update.heading is not None:
        heading = 0.0 if update.heading == 360 else update.heading
        ref = _direction_ref(update)
        args += [
            f"-XMP-exif:GPSImgDirection={heading:.4f}",
            f"-XMP-exif:GPSImgDirectionRef={ref}",
        ]
    place_args, _wrote = _place_args(update, iptc=False)
    args += place_args
    return args


def _place_args(update: GeoUpdate, *, iptc: bool) -> tuple[list[str], bool]:
    mapping = (
        (update.city, "IPTC:City", ("XMP-photoshop:City", "XMP-iptcExt:LocationCreatedCity")),
        (
            update.state,
            "IPTC:Province-State",
            ("XMP-photoshop:State", "XMP-iptcExt:LocationCreatedProvinceState"),
        ),
        (
            update.country,
            "IPTC:Country-PrimaryLocationName",
            ("XMP-photoshop:Country", "XMP-iptcExt:LocationCreatedCountryName"),
        ),
        (
            update.country_code,
            "IPTC:Country-PrimaryLocationCode",
            ("XMP-iptcCore:CountryCode", "XMP-iptcExt:LocationCreatedCountryCode"),
        ),
        (
            update.sublocation,
            "IPTC:Sub-location",
            ("XMP-iptcCore:Location", "XMP-iptcExt:LocationCreatedSublocation"),
        ),
    )
    args: list[str] = []
    wrote_iptc = False
    for value, iptc_tag, xmp_tags in mapping:
        if value is None:
            continue
        text = value.strip()
        for tag in xmp_tags:
            args.append(f"-{tag}={text}" if text else f"-{tag}=")
        if iptc:
            args.append(f"-{iptc_tag}={text}" if text else f"-{iptc_tag}=")
            wrote_iptc = True
    return args, wrote_iptc


def _run_exiftool(args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        completed = subprocess.run(
            [exiftool_bin(), *args],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise MetadataError("ExifTool timed out.") from exc
    except OSError as exc:
        raise MetadataError(f"Could not run ExifTool ({exc}).") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "exiftool failed").strip()
        raise MetadataError(detail)
    output = completed.stdout or ""
    updated = re.search(r"\b[1-9]\d* image files (?:updated|created)", output)
    wrote_nothing = re.search(r"\b0 image files (?:updated|created)", output)
    unchanged = "image files unchanged" in output
    if wrote_nothing and not updated and not unchanged:
        raise MetadataError(output.strip() or "ExifTool did not update the file.")
    return completed


def _exif_batch(paths: list[Path]) -> dict[str, dict]:
    found: dict[str, dict] = {}
    tags = [
        "-GPS:GPSLatitude",
        "-GPS:GPSLatitudeRef",
        "-GPS:GPSLongitude",
        "-GPS:GPSLongitudeRef",
        "-GPS:GPSAltitude",
        "-GPS:GPSAltitudeRef",
        "-GPS:GPSImgDirection",
        "-GPS:GPSImgDirectionRef",
        "-XMP-exif:GPSLatitude",
        "-XMP-exif:GPSLongitude",
        "-XMP-exif:GPSAltitude",
        "-XMP-exif:GPSAltitudeRef",
        "-XMP-exif:GPSImgDirection",
        "-XMP-exif:GPSImgDirectionRef",
        "-Composite:GPSAltitude",
        "-DateTimeOriginal",
        "-IPTC:City",
        "-IPTC:Province-State",
        "-IPTC:Country-PrimaryLocationName",
        "-IPTC:Country-PrimaryLocationCode",
        "-IPTC:Sub-location",
        "-XMP-photoshop:City",
        "-XMP-photoshop:State",
        "-XMP-photoshop:Country",
        "-XMP-iptcCore:Location",
        "-XMP-iptcCore:CountryCode",
        "-XMP-iptcExt:LocationCreatedCity",
        "-XMP-iptcExt:LocationCreatedProvinceState",
        "-XMP-iptcExt:LocationCreatedCountryName",
        "-XMP-iptcExt:LocationCreatedCountryCode",
        "-XMP-iptcExt:LocationCreatedSublocation",
    ]
    for start in range(0, len(paths), 80):
        chunk = paths[start : start + 80]
        completed = subprocess.run(
            [
                exiftool_bin(),
                "-json",
                "-n",
                "-G1",
                "-m",
                "-charset",
                "utf8",
                "-charset",
                "filename=utf8",
                *tags,
                *[str(path) for path in chunk],
            ],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if not completed.stdout.strip():
            if completed.returncode != 0:
                detail = (completed.stderr or "ExifTool could not read the files.").strip()
                raise MetadataError(detail)
            continue
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise MetadataError("ExifTool returned unreadable metadata.") from exc
        if isinstance(payload, dict):
            payload = [payload]
        for item in payload:
            source = item.get("SourceFile")
            if source:
                found[str(Path(source))] = item
                found[source] = item
    return found


def _first(data: dict, *keys: str):
    for key in keys:
        value = data.get(key)
        if value is None:
            continue
        if isinstance(value, str):
            value = value.strip()
            if not value:
                continue
        return value
    return None


def _signed_axis(data: dict, exif_value: str, exif_ref: str, xmp_value: str, negative: str) -> float | None:
    if exif_value in data and exif_ref in data:
        try:
            value = abs(float(data[exif_value]))
        except (TypeError, ValueError):
            value = None
        if value is not None:
            ref = str(data.get(exif_ref, "")).strip().upper()
            if ref.startswith(negative):
                value = -value
            return value
    raw = _first(data, xmp_value)
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _altitude(data: dict) -> float | None:
    composite = data.get("Composite:GPSAltitude")
    absolute = _first(data, "GPS:GPSAltitude", "XMP-exif:GPSAltitude")
    ref = _first(data, "GPS:GPSAltitudeRef", "XMP-exif:GPSAltitudeRef")
    if absolute is not None and ref is not None:
        try:
            value = abs(float(absolute))
        except (TypeError, ValueError):
            value = None
        if value is not None:
            ref_text = str(ref).strip().lower()
            if ref_text in {"1", "below sea level"}:
                return -value
            return value
    if composite is not None:
        try:
            return float(composite)
        except (TypeError, ValueError):
            return None
    return None


def _info_from_tags(data: dict) -> GeoInfo:
    if not data:
        return GeoInfo()
    taken_raw = None
    for key, value in data.items():
        if key == "DateTimeOriginal" or key.endswith(":DateTimeOriginal"):
            taken_raw = value
            break
    taken, date = _parse_taken(taken_raw)
    heading = _first(data, "GPS:GPSImgDirection", "XMP-exif:GPSImgDirection")
    heading_value = None
    if heading is not None:
        try:
            heading_value = float(heading)
        except (TypeError, ValueError):
            heading_value = None
    heading_ref = _first(data, "GPS:GPSImgDirectionRef", "XMP-exif:GPSImgDirectionRef")
    code = _first(
        data,
        "XMP-iptcExt:LocationCreatedCountryCode",
        "XMP-iptcCore:CountryCode",
        "IPTC:Country-PrimaryLocationCode",
    )
    return GeoInfo(
        lat=_signed_axis(data, "GPS:GPSLatitude", "GPS:GPSLatitudeRef", "XMP-exif:GPSLatitude", "S"),
        lon=_signed_axis(data, "GPS:GPSLongitude", "GPS:GPSLongitudeRef", "XMP-exif:GPSLongitude", "W"),
        altitude=_altitude(data),
        heading=heading_value,
        heading_ref=str(heading_ref).strip() if heading_ref else None,
        city=str(
            _first(data, "XMP-iptcExt:LocationCreatedCity", "XMP-photoshop:City", "IPTC:City") or ""
        ),
        state=str(
            _first(
                data,
                "XMP-iptcExt:LocationCreatedProvinceState",
                "XMP-photoshop:State",
                "IPTC:Province-State",
            )
            or ""
        ),
        country=str(
            _first(
                data,
                "XMP-iptcExt:LocationCreatedCountryName",
                "XMP-photoshop:Country",
                "IPTC:Country-PrimaryLocationName",
            )
            or ""
        ),
        country_code=str(code or "").strip().upper(),
        sublocation=str(
            _first(
                data,
                "XMP-iptcExt:LocationCreatedSublocation",
                "XMP-iptcCore:Location",
                "IPTC:Sub-location",
            )
            or ""
        ),
        taken=taken,
        date=date,
    )


def _tags_for(raw: dict[str, dict], path: Path) -> dict | None:
    for key in (str(path), str(path.resolve())):
        if key in raw:
            return raw[key]
    return None


def _complete_raw_update(path: Path, update: GeoUpdate) -> GeoUpdate:
    """Copy the current location into a sidecar update, then apply the edit.

    After a write, IMG_0001.xmp is the location record, so it has to carry
    coordinates that still live only in an older sidecar or in the raw file.
    """
    current = read_info(path) if path.exists() or read_sidecar_path(path) else GeoInfo()
    merged = GeoUpdate()
    if update.writes_gps:
        merged.lat = update.lat
        merged.lon = update.lon
    elif current.has_gps:
        merged.lat = current.lat
        merged.lon = current.lon
    if update.clear_altitude:
        merged.clear_altitude = True
    elif update.write_altitude and update.altitude is not None:
        merged.altitude = update.altitude
        merged.write_altitude = True
    elif current.altitude is not None:
        merged.altitude = current.altitude
        merged.write_altitude = True
    if update.clear_heading:
        merged.clear_heading = True
    elif update.write_heading and update.heading is not None:
        merged.heading = update.heading
        merged.heading_ref = update.heading_ref or "T"
        merged.write_heading = True
    elif current.heading is not None:
        merged.heading = current.heading
        merged.heading_ref = current.heading_ref or "T"
        merged.write_heading = True
    for field in _PLACE_FIELDS:
        incoming = getattr(update, field)
        if incoming is not None:
            setattr(merged, field, incoming)
            continue
        current_value = getattr(current, field)
        if current_value:
            setattr(merged, field, current_value)
    return merged


def _sidecar_tags(raw: dict[str, dict], sidecar: Path | None) -> dict | None:
    if sidecar is None:
        return None
    return _tags_for(raw, sidecar)


def _merge_raw_sidecars(
    info: GeoInfo,
    raw: dict[str, dict],
    preferred: Path | None,
    legacy: Path | None,
) -> GeoInfo:
    """Keep every location field that any raw sidecar or the photo still has.

    A photo.xmp only overrides the fields it stores. Empty location tags are
    clears, including clears of values that lived only on the raw file or on
    photo.dng.xmp. The ExifTool toolkit stamp is not used as proof that the
    sidecar is a complete record.
    """
    preferred_tags = _sidecar_tags(raw, preferred)
    legacy_tags = _sidecar_tags(raw, legacy)
    preferred_info = _info_from_tags(preferred_tags) if preferred_tags is not None else None
    legacy_info = _info_from_tags(legacy_tags) if legacy_tags is not None else None
    if preferred is None:
        if legacy_info is not None:
            return _prefer_sidecar(info, legacy_info)
        return info
    if preferred_info is not None:
        info = _overlay_sidecar(info, preferred_info)
    cleared = _sidecar_cleared_fields(preferred)
    info = _apply_sidecar_clears(info, cleared)
    if legacy_info is not None:
        info = _fill_missing_location(info, legacy_info, skip=cleared)
    return info


def _explicit_clears(update: GeoUpdate) -> list[str]:
    fields: list[str] = []
    if update.clear_altitude:
        fields.append("altitude")
    if update.clear_heading:
        fields.append("heading")
    for field in _PLACE_FIELDS:
        value = getattr(update, field)
        if value is not None and not str(value).strip():
            fields.append(field)
    return fields


def _raw_update_has_values(update: GeoUpdate) -> bool:
    if update.writes_gps or update.write_altitude or update.write_heading:
        return True
    return any(str(getattr(update, field) or "").strip() for field in _PLACE_FIELDS)


def _write_empty_sidecar(path: Path) -> None:
    path.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""/>
 </rdf:RDF>
</x:xmpmeta>
""",
        encoding="utf-8",
    )


def _xml_local(name: str) -> str:
    return name.rsplit("}", 1)[-1]


def _sidecar_bytes_encoding(data: bytes) -> str:
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return "utf-16"
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return "utf-16"
    return "utf-8"


def _parse_sidecar_xml(path: Path) -> ET.Element:
    data = path.read_bytes()
    encoding = _sidecar_bytes_encoding(data)
    text = data.decode(encoding)
    return ET.fromstring(text)


def _sidecar_field_states(path: Path | None) -> dict[str, str]:
    """Return set, cleared, or missing for each location field in a sidecar."""
    states = {field: "missing" for field in _FIELD_PROPS}
    if path is None or not path.is_file():
        return states
    try:
        root = _parse_sidecar_xml(path)
    except (ET.ParseError, OSError, UnicodeDecodeError):
        return states
    values: dict[str, list[str]] = {field: [] for field in _FIELD_PROPS}
    present: dict[str, bool] = {field: False for field in _FIELD_PROPS}
    wanted = {
        local: field
        for field, props in _FIELD_PROPS.items()
        for _prefix, local in props
    }
    for element in root.iter():
        local = _xml_local(element.tag)
        field = wanted.get(local)
        if field is not None:
            present[field] = True
            values[field].append((element.text or "").strip())
        for attr, raw in element.attrib.items():
            field = wanted.get(_xml_local(attr))
            if field is not None:
                present[field] = True
                values[field].append(str(raw).strip())
    for field in _FIELD_PROPS:
        if any(values[field]):
            states[field] = "set"
        elif present[field]:
            states[field] = "cleared"
    return states


def _sidecar_cleared_fields(path: Path | None) -> set[str]:
    return {field for field, state in _sidecar_field_states(path).items() if state == "cleared"}


def _apply_sidecar_clears(info: GeoInfo, cleared: set[str]) -> GeoInfo:
    if "altitude" in cleared:
        info.altitude = None
    if "heading" in cleared:
        info.heading = None
        info.heading_ref = None
    for field in _PLACE_FIELDS:
        if field in cleared:
            setattr(info, field, "")
    return info


def _clears_to_keep(update: GeoUpdate, prior_clears: set[str]) -> list[str]:
    """Clears from this edit, plus earlier clears the edit does not replace."""
    fields = list(_explicit_clears(update))
    seen = set(fields)
    for field in prior_clears:
        if field in seen:
            continue
        if field == "altitude" and update.write_altitude and not update.clear_altitude:
            continue
        if field == "heading" and update.write_heading and not update.clear_heading:
            continue
        if field in _PLACE_FIELDS:
            incoming = getattr(update, field)
            if incoming is not None and str(incoming).strip():
                continue
        fields.append(field)
        seen.add(field)
    return fields


def _persist_sidecar_clears(path: Path, update: GeoUpdate, prior_clears: set[str] | None = None) -> None:
    """Keep cleared location fields on photo.xmp, including clears a later edit does not mention."""
    fields = _clears_to_keep(update, prior_clears or set())
    if not fields:
        return
    if not path.exists():
        _write_empty_sidecar(path)
    states = _sidecar_field_states(path)
    pending = [field for field in fields if states.get(field) != "cleared"]
    if not pending:
        return
    try:
        data = path.read_bytes()
        encoding = _sidecar_bytes_encoding(data)
        text = data.decode(encoding)
    except (OSError, UnicodeDecodeError) as exc:
        raise MetadataError(f"Could not record a cleared location in {path.name}.") from exc
    updated = _insert_clear_markers(text, pending)
    if encoding == "utf-16":
        path.write_bytes(updated.encode("utf-16"))
    else:
        path.write_text(updated, encoding="utf-8")


_RDF_CLOSE_RE = re.compile(r"</(?:([A-Za-z_][\w.-]*):)?RDF\s*>")


def _insert_clear_markers(text: str, fields: list[str]) -> str:
    """Insert empty location tags without rewriting the rest of the sidecar."""
    matches = list(_RDF_CLOSE_RE.finditer(text))
    if not matches:
        raise MetadataError("The sidecar is not a readable XMP packet.")
    close = matches[-1]
    prefix = close.group(1)
    if prefix:
        tag = f"{prefix}:Description"
        about = f'{prefix}:about=""'
        xmlns = []
        if f"xmlns:{prefix}=" not in text:
            xmlns.append(f'xmlns:{prefix}="{_XMP_NS["rdf"]}"')
    else:
        tag = "Description"
        about = 'about=""'
        xmlns = [f'xmlns="{_XMP_NS["rdf"]}"']
    seen_ns = {prefix} if prefix else set()
    attrs = [about]
    for field in fields:
        for ns_prefix, local in _FIELD_PROPS[field]:
            if ns_prefix not in seen_ns:
                xmlns.append(f'xmlns:{ns_prefix}="{_XMP_NS[ns_prefix]}"')
                seen_ns.add(ns_prefix)
            attrs.append(f'{ns_prefix}:{local}=""')
    block = f" <{tag} {' '.join(attrs)} {' '.join(xmlns)}/>\n"
    return text[: close.start()] + block + text[close.start() :]



def _prefer_sidecar(base: GeoInfo, sidecar: GeoInfo) -> GeoInfo:
    """The preferred sidecar is the location record, including empty fields."""
    base.lat = sidecar.lat
    base.lon = sidecar.lon
    base.altitude = sidecar.altitude
    base.heading = sidecar.heading
    base.heading_ref = sidecar.heading_ref
    for field in ("city", "state", "country", "country_code", "sublocation"):
        setattr(base, field, getattr(sidecar, field) or "")
    if sidecar.taken:
        base.taken = sidecar.taken
        base.date = sidecar.date
    return base


def _direction_ref(update: GeoUpdate) -> str:
    """A heading the user types is true north. A copied heading keeps its ref."""
    ref = (update.heading_ref or "T").strip().upper()
    return "M" if ref.startswith("M") else "T"


def _overlay_sidecar(base: GeoInfo, sidecar: GeoInfo) -> GeoInfo:
    if sidecar.has_gps:
        base.lat = sidecar.lat
        base.lon = sidecar.lon
    if sidecar.altitude is not None:
        base.altitude = sidecar.altitude
    if sidecar.heading is not None:
        base.heading = sidecar.heading
        base.heading_ref = sidecar.heading_ref
    for field in ("city", "state", "country", "country_code", "sublocation"):
        value = getattr(sidecar, field)
        if value:
            setattr(base, field, value)
    if sidecar.taken and not base.taken:
        base.taken = sidecar.taken
        base.date = sidecar.date
    return base


def _fill_missing_location(base: GeoInfo, sidecar: GeoInfo, skip: set[str] | None = None) -> GeoInfo:
    """Copy location fields the current record does not already have."""
    skipped = skip or set()
    if not base.has_gps and sidecar.has_gps:
        base.lat = sidecar.lat
        base.lon = sidecar.lon
    if "altitude" not in skipped and base.altitude is None and sidecar.altitude is not None:
        base.altitude = sidecar.altitude
    if "heading" not in skipped and base.heading is None and sidecar.heading is not None:
        base.heading = sidecar.heading
        base.heading_ref = sidecar.heading_ref
    for field in _PLACE_FIELDS:
        if field not in skipped and not getattr(base, field) and getattr(sidecar, field):
            setattr(base, field, getattr(sidecar, field))
    if sidecar.taken and not base.taken:
        base.taken = sidecar.taken
        base.date = sidecar.date
    return base


def _parse_taken(value) -> tuple[str | None, str | None]:
    if not value or not isinstance(value, str):
        return None, None
    match = _TAKEN_RE.match(value.strip())
    if not match:
        return None, None
    year, month, day, hour, minute, second = match.groups()
    date = f"{year}-{month}-{day}"
    if hour is None:
        return date, date
    return f"{date}T{hour}:{minute}:{second}", date
