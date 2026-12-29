"""Recolor OpenStreetMap tiles from the live Omarchy palette.

Theme style still starts from the street tiles. Each pixel is classed as land,
water, park, built, road, or label, then painted with background, foreground,
accent, and the other colors.toml colors the window already loads.
"""

from __future__ import annotations

import colorsys
import hashlib
import io
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image

from geophoto.theme import _contrast, _hex, _mix, _rgb, load_palette, readable_palette

OSM_TILE = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
USER_AGENT = "GeoPhoto/0.1 (theme map; localhost)"
MAX_ZOOM = 19
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_TILE_LOCK = threading.Lock()
_TILE_CACHE: dict[tuple[int, int, int], bytes] = {}
_CACHE_LIMIT = 256


class TileError(Exception):
    """The street tile could not be loaded or decoded."""


def tile_cache_dir() -> Path:
    override = os.environ.get("GEOPHOTO_CACHE_DIR")
    if override:
        return Path(override) / "tiles"
    return Path.home() / ".cache" / "geophoto" / "tiles"


def palette_stamp(palette: dict[str, str] | None = None) -> str:
    data = palette if palette is not None else readable_palette(load_palette())
    keys = (
        "background",
        "foreground",
        "accent",
        "mode",
        "muted",
        "blue",
        "cyan",
        "green",
        "color2",
        "color4",
        "color6",
        "lighter_background",
        "dark_background",
        "selection",
        "source",
    )
    raw = "|".join(str(data.get(key) or "") for key in keys)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def map_colors(palette: dict[str, str] | None = None) -> dict[str, str]:
    """Land, water, roads, parks, and labels taken from the live palette."""
    source = dict(palette) if palette is not None else load_palette()
    readable = readable_palette(source)
    background = readable["background"]
    foreground = readable["foreground"]
    accent = readable["accent"]
    mode = readable["mode"]
    cyan = _first_color(source, readable, "cyan", "color6", "bright_cyan")
    blue = _first_color(source, readable, "blue", "color4", "bright_blue")
    green = _first_color(source, readable, "green", "color2", "bright_green")
    lighter = _hex(source.get("lighter_background") or readable.get("lighter_background")) or background
    water_src = _water_source(cyan, blue, accent, background)
    park_src = green or accent
    if mode == "dark":
        land = background
        water = _mix(water_src, background, 0.58)
        park = _mix(park_src, background, 0.34)
        built = _mix(lighter, background, 0.72)
        road = _mix(accent, lighter, 0.58)
        major = accent
    else:
        land = background
        water = _mix(water_src, background, 0.42)
        park = _mix(park_src, background, 0.30)
        built = lighter if lighter != background else _mix(foreground, background, 0.08)
        road = _mix(accent, background, 0.40)
        major = _mix(accent, background, 0.72)
    if _contrast(water, land) < 1.28:
        water = _mix(water_src, foreground if mode == "dark" else "#24557a", 0.55)
    if _contrast(road, land) < 1.22:
        road = _mix(accent, foreground if mode == "dark" else background, 0.7)
    label = foreground
    if _contrast(label, land) < 4.5:
        label = readable["foreground"]
    halo = land
    muted = readable.get("muted") or foreground
    return {
        "land": land,
        "water": water,
        "park": park,
        "built": built,
        "road": road,
        "major": major,
        "label": label,
        "halo": halo,
        "muted": muted,
        "mode": mode,
    }


def classify_pixel(red: int, green: int, blue: int) -> str:
    hue, sat, value = colorsys.rgb_to_hsv(red / 255.0, green / 255.0, blue / 255.0)
    hue_deg = hue * 360.0
    lum = (0.2126 * red + 0.7152 * green + 0.0722 * blue) / 255.0
    low, high = min(red, green, blue), max(red, green, blue)
    if blue > red + 6 and blue + 8 >= green and 165 <= hue_deg <= 230 and 0.08 <= sat <= 0.55 and lum > 0.35:
        return "water"
    if 225 <= hue_deg <= 255 and sat >= 0.28 and value >= 0.55 and blue > red + 20 and blue > green + 8:
        return "road"
    if green > red + 6 and green > blue + 2 and 70 <= hue_deg <= 165 and sat >= 0.08 and lum > 0.50:
        return "park"
    if 70 <= hue_deg <= 165 and sat >= 0.45 and green > red + 10 and green >= blue and 0.25 <= lum <= 0.55:
        return "label"
    if 55 <= hue_deg <= 80 and sat >= 0.40 and value <= 0.75:
        return "road"
    if 58 <= hue_deg <= 72 and sat >= 0.12 and lum >= 0.90:
        return "road"
    if 58 <= hue_deg <= 80 and sat >= 0.12 and lum > 0.55:
        return "park"
    if (hue_deg <= 18 or hue_deg >= 330) and sat >= 0.28 and value >= 0.50:
        return "major"
    if (hue_deg <= 20 or hue_deg >= 330) and sat >= 0.08 and lum >= 0.80:
        return "built"
    if 18 < hue_deg <= 55 and sat >= 0.30 and value >= 0.40:
        return "road"
    if 25 <= hue_deg <= 50 and sat >= 0.50 and 0.28 <= lum <= 0.55:
        return "road"
    if lum < 0.40 and sat < 0.80:
        return "label"
    if 28 <= hue_deg <= 55 and sat < 0.30 and lum >= 0.80:
        return "land"
    if high == low and lum >= 0.84:
        return "road"
    if 220 <= hue_deg <= 255 and 0.02 <= sat <= 0.10 and lum >= 0.82:
        return "road"
    if 15 <= hue_deg <= 40 and 0.04 <= sat <= 0.14 and 0.74 <= lum <= 0.86:
        return "built"
    if 22 <= hue_deg <= 58 and sat <= 0.12 and lum >= 0.80:
        return "land"
    if sat <= 0.08 and 0.38 <= lum < 0.84:
        return "built"
    if sat <= 0.08 and lum >= 0.72:
        return "built"
    return "land"


def recolor_tile(image: Image.Image, colors: dict[str, str] | None = None) -> Image.Image:
    palette = colors or map_colors()
    source = image.convert("RGB")
    width, height = source.size
    pixels = source.load()
    kinds = [[classify_pixel(*pixels[x, y]) for x in range(width)] for y in range(height)]
    painted = {name: _rgb(value) or (0, 0, 0) for name, value in palette.items() if name != "mode"}
    out = Image.new("RGB", (width, height))
    dest = out.load()
    for y in range(height):
        for x in range(width):
            kind = kinds[y][x]
            red, green, blue = pixels[x, y]
            lum = (0.2126 * red + 0.7152 * green + 0.0722 * blue) / 255.0
            if kind in {"road", "built", "land"} and lum > 0.82 and _near_label(kinds, x, y, width, height):
                kind = "halo"
            base = painted.get(kind) or painted["land"]
            if kind in {"land", "built", "park", "water"}:
                delta = int((lum - 0.88) * 28)
                dest[x, y] = tuple(max(0, min(255, channel + delta)) for channel in base)
            else:
                dest[x, y] = base
    return out


def render_theme_tile(zoom: int, column: int, row: int, palette: dict[str, str] | None = None) -> bytes:
    zoom, column, row = normalize_tile(zoom, column, row)
    raw = _osm_tile(zoom, column, row)
    if raw is None:
        raise TileError("The street tile could not be loaded.")
    colors = map_colors(palette)
    try:
        image = recolor_tile(Image.open(io.BytesIO(raw)), colors)
    except Exception as exc:
        _forget_tile(zoom, column, row, expected=raw)
        raise TileError("The street tile could not be decoded.") from exc
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def normalize_tile(zoom: int, column: int, row: int) -> tuple[int, int, int]:
    if zoom < 0 or zoom > MAX_ZOOM:
        raise ValueError("Map zoom is out of range.")
    span = 1 << zoom
    if row < 0 or row >= span:
        raise ValueError("Map tile is out of range.")
    return zoom, column % span, row


def _near_label(kinds: list[list[str]], x: int, y: int, width: int, height: int) -> bool:
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            nx, ny = x + dx, y + dy
            if 0 <= nx < width and 0 <= ny < height and kinds[ny][nx] == "label":
                return True
    return False


def _water_source(cyan: str, blue: str, accent: str, background: str) -> str:
    # Prefer cyan so water stays distinct when the accent is the palette blue.
    if cyan and _is_watery(cyan):
        return cyan
    if blue and _is_watery(blue):
        return blue
    if cyan:
        return cyan
    if blue:
        return blue
    return _mix("#4a90b8", accent or background, 0.18)


def _is_watery(color: str) -> bool:
    rgb = _rgb(color)
    if rgb is None:
        return False
    hue, sat, _value = colorsys.rgb_to_hsv(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    hue_deg = hue * 360.0
    return sat >= 0.12 and 160 <= hue_deg <= 250


def _first_color(source: dict[str, str], readable: dict[str, str], *keys: str) -> str:
    for key in keys:
        color = _hex(source.get(key) or readable.get(key))
        if color:
            return color
    return ""


def _osm_tile(zoom: int, column: int, row: int) -> bytes | None:
    key = (zoom, column, row)
    with _TILE_LOCK:
        cached = _TILE_CACHE.get(key)
    if cached is not None:
        if _valid_png(cached):
            return cached
        _forget_tile(zoom, column, row, expected=cached)
        with _TILE_LOCK:
            cached = _TILE_CACHE.get(key)
        if cached is not None and _valid_png(cached):
            return cached
    path = _tile_path(zoom, column, row)
    raw = _read_tile(path)
    if _valid_png(raw):
        _remember(key, raw)
        return raw
    if raw:
        _forget_tile(zoom, column, row, expected=raw)
        raw = _read_tile(path)
        if _valid_png(raw):
            _remember(key, raw)
            return raw
    request = urllib.request.Request(
        OSM_TILE.format(z=zoom, x=column, y=row),
        headers={"User-Agent": USER_AGENT, "Accept": "image/png"},
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            raw = response.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        return None
    if not _valid_png(raw):
        return None
    _write_tile(path, raw)
    _remember(key, raw)
    return raw


def _tile_path(zoom: int, column: int, row: int) -> Path:
    return tile_cache_dir() / str(zoom) / str(column) / f"{row}.png"


def _read_tile(path: Path) -> bytes:
    if not path.is_file():
        return b""
    try:
        return path.read_bytes()
    except OSError:
        return b""


def _valid_png(raw: bytes) -> bool:
    if not raw.startswith(PNG_MAGIC):
        return False
    try:
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
        return True
    except Exception:
        return False


def _write_tile(path: Path, raw: bytes) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(raw)
        tmp.replace(path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def _forget_tile(zoom: int, column: int, row: int, expected: bytes | None = None) -> None:
    key = (zoom, column, row)
    path = _tile_path(zoom, column, row)
    with _TILE_LOCK:
        cached = _TILE_CACHE.get(key)
        if expected is None or cached == expected:
            _TILE_CACHE.pop(key, None)
        try:
            if path.is_file():
                current = path.read_bytes()
                if expected is None or current == expected:
                    path.unlink()
        except OSError:
            pass


def _remember(key: tuple[int, int, int], raw: bytes) -> None:
    with _TILE_LOCK:
        if len(_TILE_CACHE) >= _CACHE_LIMIT:
            _TILE_CACHE.pop(next(iter(_TILE_CACHE)))
        _TILE_CACHE[key] = raw
