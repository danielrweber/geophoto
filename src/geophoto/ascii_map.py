"""ASCII map of Natural Earth 1:110m land, countries, states, and lakes.

Quadrant block characters draw the land. /map zoom fits the hits and draws
state borders when the longitude span is under 90 degrees.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from rich.text import Text

from geophoto.geocode import Hit

DATA_DIR = Path(__file__).resolve().parent / "data"

# Bit order: upper-left, upper-right, lower-left, lower-right.
_QUADRANT = [
    " ",
    "▘",
    "▝",
    "▀",
    "▖",
    "▌",
    "▞",
    "▛",
    "▗",
    "▚",
    "▐",
    "▜",
    "▄",
    "▙",
    "▟",
    "█",
]


class MapDataError(Exception):
    pass


@lru_cache(maxsize=8)
def _geometries(name: str) -> tuple:
    path = DATA_DIR / name
    if not path.is_file():
        raise MapDataError(f"Map data is missing: {path.name}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MapDataError(f"Could not read {path.name}.") from exc
    geometries = []
    for feature in payload.get("features") or []:
        geometry = feature.get("geometry")
        if geometry:
            geometries.append(geometry)
    return tuple(geometries)


def covers_land(lon: float, lat: float) -> bool:
    for geometry in _geometries("ne_110m_land.geojson"):
        if _geometry_contains(geometry, lon, lat):
            return True
    return False


def render_map(hits: list[Hit], *, zoom: bool, pick: int, cols: int = 78, rows: int = 22) -> list[Text]:
    cols = max(20, cols)
    rows = max(8, rows)
    lon0, lon1, lat0, lat1, draw_states = _view(hits, zoom, cols, rows)
    width, height = cols * 2, rows * 2
    land = [[0] * width for _ in range(height)]
    border = [[0] * width for _ in range(height)]
    project = _projector(lon0, lon1, lat0, lat1, width, height)
    for geometry in _geometries("ne_110m_land.geojson"):
        _fill(land, geometry, project, 1)
    try:
        lakes = _geometries("ne_110m_lakes.geojson")
    except MapDataError:
        lakes = ()
    for geometry in lakes:
        _fill(land, geometry, project, 0)
    for geometry in _geometries("ne_110m_admin_0_countries.geojson"):
        _stroke(border, geometry, project)
    if draw_states:
        try:
            states = _geometries("ne_110m_admin_1_states_provinces.geojson")
        except MapDataError:
            states = ()
        for geometry in states:
            _stroke(border, geometry, project)

    lines: list[Text] = []
    hit_cells: dict[tuple[int, int], list[int]] = {}
    for index, hit in enumerate(hits, start=1):
        if not lon0 <= hit.lon <= lon1 or not lat0 <= hit.lat <= lat1:
            continue
        cx = int((hit.lon - lon0) / (lon1 - lon0) * (cols - 1))
        cy = int((lat1 - hit.lat) / (lat1 - lat0) * (rows - 1))
        hit_cells.setdefault((cx, cy), []).append(index)

    for cy in range(rows):
        line = Text()
        for cx in range(cols):
            indexes = hit_cells.get((cx, cy))
            if indexes:
                chosen = pick if pick in indexes else indexes[0]
                style = "map_hit" if chosen == pick else "coord"
                line.append(str(chosen), style=style)
                continue
            mask = 0
            touched = False
            for dy in (0, 1):
                for dx in (0, 1):
                    px, py = cx * 2 + dx, cy * 2 + dy
                    if border[py][px] and land[py][px]:
                        touched = True
                    if land[py][px]:
                        bit = dy * 2 + dx
                        mask |= 1 << bit
            if touched and mask:
                line.append("░", style="map_border")
            else:
                line.append(_QUADRANT[mask], style="map_land" if mask else "map_water")
        lines.append(line)
    return lines


def _view(hits: list[Hit], zoom: bool, cols: int, rows: int) -> tuple[float, float, float, float, bool]:
    if not zoom or not hits:
        return -180.0, 180.0, -90.0, 90.0, False
    lons = [hit.lon for hit in hits]
    lats = [hit.lat for hit in hits]
    span_lon = max(lons) - min(lons)
    if span_lon > 180:
        return -180.0, 180.0, -90.0, 90.0, False
    draw_states = span_lon < 90
    mid_lon = (max(lons) + min(lons)) / 2
    mid_lat = (max(lats) + min(lats)) / 2
    half_lon = max(span_lon / 2, 1.0) * 1.35
    half_lat = max((max(lats) - min(lats)) / 2, 1.0) * 1.35
    # Terminal cells are about twice as tall as they are wide, and each cell
    # holds a 2x2 pixel block, so a pixel is roughly square. Match degrees
    # to that pixel grid.
    aspect = cols / rows
    if (half_lon * 2) / (half_lat * 2) < aspect:
        half_lon = half_lat * aspect
    else:
        half_lat = half_lon / aspect
    lon0 = max(-180.0, mid_lon - half_lon)
    lon1 = min(180.0, mid_lon + half_lon)
    lat0 = max(-90.0, mid_lat - half_lat)
    lat1 = min(90.0, mid_lat + half_lat)
    if lon1 - lon0 < 0.5:
        lon0, lon1 = mid_lon - 0.25, mid_lon + 0.25
    if lat1 - lat0 < 0.5:
        lat0, lat1 = mid_lat - 0.25, mid_lat + 0.25
    return lon0, lon1, lat0, lat1, draw_states


def _projector(lon0: float, lon1: float, lat0: float, lat1: float, width: int, height: int):
    def project(lon: float, lat: float) -> tuple[float, float]:
        x = (lon - lon0) / (lon1 - lon0) * (width - 1)
        y = (lat1 - lat) / (lat1 - lat0) * (height - 1)
        return x, y

    return project


def _iter_polygons(geometry: dict):
    kind = geometry.get("type")
    coordinates = geometry.get("coordinates") or []
    if kind == "Polygon":
        yield coordinates
    elif kind == "MultiPolygon":
        yield from coordinates


def _fill(grid, geometry: dict, project, value: int) -> None:
    height = len(grid)
    width = len(grid[0]) if height else 0
    for polygon in _iter_polygons(geometry):
        if not polygon:
            continue
        _fill_ring(grid, polygon[0], project, value, width, height)
        for hole in polygon[1:]:
            _fill_ring(grid, hole, project, 0, width, height)


def _fill_ring(grid, ring, project, value: int, width: int, height: int) -> None:
    if len(ring) < 3:
        return
    points = [project(lon, lat) for lon, lat in _valid_ring(ring)]
    if len(points) < 3:
        return
    for y in range(height):
        crossings: list[float] = []
        for start, end in zip(points, points[1:] + points[:1]):
            x1, y1 = start
            x2, y2 = end
            if y1 == y2:
                continue
            if (y1 <= y < y2) or (y2 <= y < y1):
                crossings.append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
        crossings.sort()
        for left, right in zip(crossings[0::2], crossings[1::2]):
            begin = max(0, int(left + 0.5))
            finish = min(width - 1, int(right + 0.5))
            for x in range(begin, finish + 1):
                grid[y][x] = value


def _stroke(grid, geometry: dict, project) -> None:
    height = len(grid)
    width = len(grid[0]) if height else 0
    for polygon in _iter_polygons(geometry):
        for ring in polygon:
            points = [project(lon, lat) for lon, lat in _valid_ring(ring)]
            for start, end in zip(points, points[1:] + points[:1]):
                _line(grid, start, end, width, height)


def _valid_ring(ring):
    cleaned = []
    previous = None
    for point in ring:
        if len(point) < 2:
            continue
        lon, lat = float(point[0]), float(point[1])
        if previous is not None and abs(lon - previous[0]) > 180:
            previous = (lon, lat)
            cleaned.append((lon, lat))
            continue
        cleaned.append((lon, lat))
        previous = (lon, lat)
    return cleaned


def _line(grid, start, end, width: int, height: int) -> None:
    x1, y1 = start
    x2, y2 = end
    steps = int(max(abs(x2 - x1), abs(y2 - y1))) + 1
    if steps > 5000:
        return
    for step in range(steps + 1):
        t = step / steps if steps else 0
        x = int(round(x1 + (x2 - x1) * t))
        y = int(round(y1 + (y2 - y1) * t))
        if 0 <= x < width and 0 <= y < height:
            grid[y][x] = 1


def _geometry_contains(geometry: dict, lon: float, lat: float) -> bool:
    for polygon in _iter_polygons(geometry):
        if not polygon:
            continue
        if not _ring_contains(polygon[0], lon, lat):
            continue
        if any(_ring_contains(hole, lon, lat) for hole in polygon[1:]):
            continue
        return True
    return False


def _ring_contains(ring, lon: float, lat: float) -> bool:
    inside = False
    points = _valid_ring(ring)
    for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1]):
        if (y1 > lat) == (y2 > lat):
            continue
        cross = (x2 - x1) * (lat - y1) / (y2 - y1) + x1
        if lon < cross:
            inside = not inside
    return inside
