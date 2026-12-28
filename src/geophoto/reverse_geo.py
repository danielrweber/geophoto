"""Reverse geocode a pin and look up its elevation.

Nominatim fills city, state, country, and sublocation. When Nominatim has no
city, a named feature such as the place name or aeroway fills City. When
country or country code is missing, a second country lookup fills those two
fields. When that nearby lookup finds no place and the pin is offshore,
including when the geocoder returns an HTTP error, a farther search fills the
nearest coast. A closer place, including a city, still wins. Open-Meteo fills
elevation in meters.
Either lookup can fail without discarding the coordinates. A mixed selection
looks up each distinct pin once. Distinct pins can run together, except
Nominatim stays at one request per second. Elevation for several pins is one
Open-Meteo request. A looked-up coordinate is reused for the rest of the
process.
"""

from __future__ import annotations

import json
import math
import threading
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

from geophoto.geocode import USER_AGENT, GeocodeError, fetch_json, haversine_m, nominatim_get

# geocoding.sh stops at 30 km. The coast search looks past that.
COAST_RADII_M = (50_000, 120_000)
COAST_NAME_RADIUS_M = 15_000
OVERPASS_URLS = (
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
OPEN_WATER_TYPES = {"sea", "ocean", "bay", "strait", "fjord"}
# Distinct pins may overlap, but each of these services still sees one request
# at a time so a mixed Fill does not raise the load on that server.
_LOOKUP_WORKERS = 8

_cache_lock = threading.Lock()
_lookup_cache: dict[tuple[float, float], Place] = {}
_inflight: dict[tuple[float, float], threading.Event] = {}

_lookups_lock = threading.Lock()
_overpass_lock = threading.Lock()
_geocoding_sh_lock = threading.Lock()
_wikidata_lock = threading.Lock()
_open_meteo_lock = threading.Lock()

_elevation_batch_lock = threading.Lock()
_elevation_batch_keys: set[tuple[float, float]] | None = None
_elevation_batch_points: list[tuple[float, float]] | None = None
_elevation_batch_result: dict[tuple[float, float], tuple[float | None, str | None]] | None = None
_elevation_batch_ready: threading.Event | None = None
_elevation_batch_started = False


@dataclass
class Place:
    lat: float
    lon: float
    altitude: float | None = None
    city: str = ""
    state: str = ""
    country: str = ""
    country_code: str = ""
    sublocation: str = ""
    display_name: str = ""
    elevation_error: str | None = None
    reverse_error: str | None = None


def reverse_place(lat: float, lon: float) -> Place:
    """Look up city, state, country, country code, and sublocation. Elevation is left alone."""
    return _lookup_place(lat, lon)


def coordinate_key(lat: float, lon: float) -> tuple[float, float]:
    """Group coordinates that are the same pin, within about 10 cm."""
    return (round(float(lat), 6), round(float(lon), 6))


def clear_lookup_cache() -> None:
    """Drop process-lifetime reverse results. Tests use this between cases."""
    with _cache_lock:
        _lookup_cache.clear()


def reverse_lookups(points: list[tuple[float, float]]) -> dict[tuple[float, float], Place]:
    """Look up each distinct coordinate once. Shared pins reuse one result.

    Cached pins are returned without another network call. Remaining pins are
    looked up together. Elevation for those pins is one Open-Meteo request.
    Nominatim stays serialized at one request per second. One pin that fails
    does not stop the others.
    """
    distinct: list[tuple[float, float, tuple[float, float]]] = []
    seen: set[tuple[float, float]] = set()
    for lat, lon in points:
        key = coordinate_key(lat, lon)
        if key in seen:
            continue
        seen.add(key)
        distinct.append((lat, lon, key))

    found: dict[tuple[float, float], Place] = {}
    missing: list[tuple[float, float, tuple[float, float]]] = []
    for lat, lon, key in distinct:
        cached = _cached_place(key, lat, lon)
        if cached is not None:
            found[key] = cached
        else:
            missing.append((lat, lon, key))
    if not missing:
        return found

    def lookup_one(
        item: tuple[float, float, tuple[float, float]],
    ) -> tuple[tuple[float, float], Place]:
        lat, lon, key = item
        try:
            return key, reverse_lookup(lat, lon)
        except Exception as exc:
            failed = Place(lat=lat, lon=lon)
            failed.reverse_error = str(exc) or "Place lookup failed."
            return key, failed

    with _lookups_lock:
        batched = len(missing) > 1
        if batched:
            _begin_elevation_batch([(lat, lon) for lat, lon, _ in missing])
        try:
            if len(missing) == 1:
                key, place = lookup_one(missing[0])
                found[key] = place
            else:
                workers = min(len(missing), _LOOKUP_WORKERS)
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    for key, place in pool.map(lookup_one, missing):
                        found[key] = place
        finally:
            if batched:
                _end_elevation_batch()
    return found


def reverse_lookup(lat: float, lon: float) -> Place:
    key = coordinate_key(lat, lon)
    cached = _cached_place(key, lat, lon)
    if cached is not None:
        return cached
    owner, ready = _begin_lookup(key)
    if not owner:
        ready.wait()
        cached = _cached_place(key, lat, lon)
        if cached is not None:
            return cached
        owner, ready = _begin_lookup(key)
        if not owner:
            ready.wait()
            cached = _cached_place(key, lat, lon)
            if cached is not None:
                return cached
    try:
        place = _reverse_lookup_uncached(lat, lon)
        _store_place(key, place)
        return replace(place)
    finally:
        if owner:
            _finish_lookup(key, ready)


def _cached_place(key: tuple[float, float], lat: float, lon: float) -> Place | None:
    with _cache_lock:
        cached = _lookup_cache.get(key)
    if cached is None:
        return None
    return replace(cached, lat=lat, lon=lon)


def _store_place(key: tuple[float, float], place: Place) -> None:
    with _cache_lock:
        _lookup_cache[key] = replace(place)


def _begin_lookup(key: tuple[float, float]) -> tuple[bool, threading.Event]:
    with _cache_lock:
        ready = _inflight.get(key)
        if ready is not None:
            return False, ready
        ready = threading.Event()
        _inflight[key] = ready
        return True, ready


def _finish_lookup(key: tuple[float, float], ready: threading.Event) -> None:
    ready.set()
    with _cache_lock:
        current = _inflight.get(key)
        if current is ready:
            _inflight.pop(key, None)


def _reverse_lookup_uncached(lat: float, lon: float) -> Place:
    place = Place(lat=lat, lon=lon)
    with ThreadPoolExecutor(max_workers=2) as pool:
        geo_future = pool.submit(_lookup_place, lat, lon)
        elevation_future = pool.submit(_lookup_elevation, lat, lon)
        try:
            filled = geo_future.result()
        except Exception as exc:
            place.reverse_error = str(exc) or "Place lookup failed."
            filled = None
        try:
            place.altitude = elevation_future.result()
        except GeocodeError as exc:
            place.elevation_error = str(exc)
        except Exception as exc:
            place.elevation_error = str(exc) or "Elevation was not found."
    if filled is not None:
        place.city = filled.city
        place.state = filled.state
        place.country = filled.country
        place.country_code = filled.country_code
        place.sublocation = filled.sublocation
        place.display_name = filled.display_name
        place.reverse_error = filled.reverse_error
    return place


def _lookup_place(lat: float, lon: float) -> Place:
    """Nearby place first. A geocoder error does not end the lookup before the coast search."""
    nominatim_error = None
    place = None
    water = False
    try:
        place, water = _reverse_nominatim(lat, lon)
    except GeocodeError as exc:
        nominatim_error = str(exc)
    if place is not None and place.city:
        return place
    nearby = _nearby_place(lat, lon)
    if nearby is not None and nearby.city:
        return nearby
    landfall = _offshore_landfall(lat, lon, water)
    if landfall is not None:
        coast = _nearest_coast(lat, lon, landfall)
        if coast is not None and coast.city:
            return coast
    if place is not None:
        return place
    if nearby is not None:
        return nearby
    failed = Place(lat=lat, lon=lon)
    failed.reverse_error = nominatim_error
    return failed


def _reverse_nominatim(lat: float, lon: float) -> tuple[Place, bool]:
    data = nominatim_get(
        "reverse",
        {
            "lat": f"{lat:.7f}",
            "lon": f"{lon:.7f}",
            "format": "jsonv2",
            "addressdetails": "1",
            "zoom": "18",
        },
    )
    if not isinstance(data, dict) or data.get("error"):
        raise GeocodeError(str(data.get("error") if isinstance(data, dict) else "No place found."))
    address = data.get("address") or {}
    if not isinstance(address, dict):
        address = {}
    city = _first(address, "city", "town", "village", "municipality", "hamlet", "county")
    state = _first(address, "state", "region", "state_district")
    country = _first(address, "country")
    code = _first(address, "country_code").upper()
    sublocation = ""
    for key in (
        "suburb",
        "neighbourhood",
        "quarter",
        "city_district",
        "hamlet",
        "locality",
        "allotments",
    ):
        value = _first(address, key)
        if value and value != city:
            sublocation = value
            break
    if not city:
        city = _named_feature(data, address)
    if city and sublocation == city:
        sublocation = ""
    settlement = _first(address, "city", "town", "village", "municipality", "hamlet")
    water = _is_open_water(data, address)
    if water and not settlement:
        city = ""
        sublocation = ""
    if not country or not code:
        fallback_country, fallback_code = _country_lookup(lat, lon)
        if not country:
            country = fallback_country
        if not code:
            code = fallback_code
    return (
        Place(
            lat=lat,
            lon=lon,
            city=city,
            state=state,
            country=country,
            country_code=code,
            sublocation=sublocation,
            display_name=str(data.get("display_name") or ""),
        ),
        water,
    )


def _named_feature(data: dict, address: dict) -> str:
    """City stand-in when Nominatim has no settlement name."""
    name = str(data.get("name") or "").strip()
    if name:
        return name
    return _first(
        address,
        "aeroway",
        "amenity",
        "tourism",
        "leisure",
        "building",
        "historic",
        "natural",
        "shop",
        "railway",
        "aerialway",
    )


def _is_open_water(data: dict, address: dict) -> bool:
    """Sea, ocean, and similar open water. Lakes and rivers are not offshore."""
    kind = str(data.get("type") or "").strip().lower()
    category = str(data.get("category") or data.get("class") or "").strip().lower()
    if kind in OPEN_WATER_TYPES:
        return True
    if category == "natural" and kind in {"bay", "strait"}:
        return True
    if _first(address, "sea", "ocean") and not _first(
        address, "city", "town", "village", "hamlet", "municipality"
    ):
        return True
    return False


def _offshore_landfall(lat: float, lon: float, open_water: bool) -> tuple[float, float] | None:
    """Landfall for a coast search. Inland pins return None."""
    hit = _nearest_coastline_hit(lat, lon)
    if hit is None:
        return None
    land_lat, land_lon, on_water = hit
    if open_water or on_water:
        return land_lat, land_lon
    return None


def _nearby_place(lat: float, lon: float) -> Place | None:
    """City within the nearby lookup, used when Nominatim did not return a place."""
    data = _geocoding_sh(lat, lon)
    if data is None:
        return None
    city = str(data.get("city") or "").strip()
    if not city:
        return None
    return Place(
        lat=lat,
        lon=lon,
        city=city,
        state=str(data.get("region") or "").strip(),
        country=str(data.get("country") or "").strip(),
        country_code=str(data.get("country_code") or "").strip().upper(),
        display_name=city,
    )


def _nearest_coast(lat: float, lon: float, landfall: tuple[float, float]) -> Place | None:
    """Name the nearest coastline when the pin itself has no nearby place."""
    land_lat, land_lon = landfall
    feature = _nearest_coast_feature(land_lat, land_lon)
    if feature is None:
        return None
    name, feature_lat, feature_lon, wikidata_id = feature
    name = _coast_name(name, wikidata_id, feature_lat, feature_lon)
    if not name:
        return None
    region = _geocoding_sh(land_lat, land_lon) or _geocoding_sh(feature_lat, feature_lon) or {}
    return Place(
        lat=lat,
        lon=lon,
        city=name,
        state=str(region.get("region") or "").strip(),
        country=str(region.get("country") or "").strip(),
        country_code=str(region.get("country_code") or "").strip().upper(),
        display_name=name,
    )


def _nearest_coastline_hit(lat: float, lon: float) -> tuple[float, float, bool] | None:
    """Nearest coastline point, and whether the pin is on the water side."""
    for radius in COAST_RADII_M:
        query = (
            f"[out:json][timeout:40];"
            f'way(around:{radius},{lat:.7f},{lon:.7f})["natural"="coastline"];'
            f"out geom;"
        )
        try:
            data = _overpass(query)
        except GeocodeError:
            continue
        best = None
        geometries = []
        for element in data.get("elements") or []:
            geometry = element.get("geometry") or []
            geometries.append(geometry)
            found = _closest_on_geometry(lat, lon, geometry)
            if found is None:
                continue
            if best is None or found[0] < best[0]:
                best = found
        if best is not None:
            return best[1], best[2], _coast_water_side(lat, lon, best, geometries)
    return None


def _coast_water_side(
    lat: float,
    lon: float,
    best: tuple[float, float, float, float, float, float, float],
    geometries: list,
) -> bool:
    """At a corner, one incident edge can face land while the pin is still offshore."""
    incident = []
    for geometry in geometries:
        points = _geometry_points(geometry)
        for start, end in zip(points, points[1:]):
            if start == end:
                continue
            if _same_coast_point(best[1], best[2], start[0], start[1]) or _same_coast_point(
                best[1], best[2], end[0], end[1]
            ):
                incident.append((start, end))
    if not incident:
        return _on_water_side(lat, lon, best[3], best[4], best[5], best[6])
    return any(
        _on_water_side(lat, lon, start[0], start[1], end[0], end[1]) for start, end in incident
    )


def _geometry_points(geometry: list) -> list[tuple[float, float]]:
    points = []
    for point in geometry:
        try:
            points.append((float(point["lat"]), float(point["lon"])))
        except (KeyError, TypeError, ValueError):
            continue
    return points


def _same_coast_point(lat1: float, lon1: float, lat2: float, lon2: float) -> bool:
    return abs(lat1 - lat2) <= 1e-7 and abs(_unwrap_lon(lon1, lon2) - lon2) <= 1e-7


def _nearest_coast_feature(lat: float, lon: float) -> tuple[str, float, float, str] | None:
    query = (
        f"[out:json][timeout:25];("
        f'nwr(around:{COAST_NAME_RADIUS_M},{lat:.7f},{lon:.7f})["name"]["natural"~"^(cape|beach|cliff|peninsula|isthmus)$"];'
        f'nwr(around:{COAST_NAME_RADIUS_M},{lat:.7f},{lon:.7f})["name"]["place"~"^(city|town|village|hamlet|locality|island|islet|isolated_dwelling)$"];'
        f");out geom;"
    )
    try:
        data = _overpass(query)
    except GeocodeError:
        return None
    best = None
    for element in data.get("elements") or []:
        tags = element.get("tags") or {}
        name = str(tags.get("name") or "").strip()
        point = _feature_point(lat, lon, element)
        if not name or point is None:
            continue
        feature_lat, feature_lon = point
        distance = haversine_m(lat, lon, feature_lat, feature_lon)
        # An island outline through the landfall has distance 0 and would hide
        # a cape on that same shore. An island node keeps its distance.
        place = str(tags.get("place") or "").strip().lower()
        boundary_island = place in {"island", "islet"} and distance <= 5.0
        candidate = (
            1 if boundary_island else 0,
            distance,
            name,
            feature_lat,
            feature_lon,
            str(tags.get("wikidata") or "").strip(),
        )
        if best is None or candidate[:2] < best[:2]:
            best = candidate
    if best is None:
        return None
    return best[2], best[3], best[4], best[5]


def _feature_point(lat: float, lon: float, element: dict) -> tuple[float, float] | None:
    geometry = element.get("geometry") or []
    if geometry:
        found = _closest_on_geometry(lat, lon, geometry)
        if found is not None:
            return found[1], found[2]
    if "lat" in element and "lon" in element:
        try:
            return float(element["lat"]), float(element["lon"])
        except (TypeError, ValueError):
            return None
    best = None
    for member in element.get("members") or []:
        if not isinstance(member, dict):
            continue
        point = _feature_point(lat, lon, member)
        if point is None:
            continue
        distance = haversine_m(lat, lon, point[0], point[1])
        if best is None or distance < best[0]:
            best = (distance, point[0], point[1])
    if best is not None:
        return best[1], best[2]
    center = element.get("center") or {}
    if "lat" in center and "lon" in center:
        try:
            return float(center["lat"]), float(center["lon"])
        except (TypeError, ValueError):
            return None
    return None


def _coast_name(name: str, wikidata_id: str, lat: float, lon: float) -> str:
    """Use the primary name when the nearest coast label is an alias of that coast."""
    if wikidata_id:
        label = _wikidata_label(wikidata_id)
        if label:
            return label
    found = _wikidata_alias(name, lat, lon)
    return found or name


def _wikidata_label(wikidata_id: str) -> str:
    if not wikidata_id.startswith("Q") or not wikidata_id[1:].isdigit():
        return ""
    url = f"https://www.wikidata.org/wiki/Special:EntityData/{wikidata_id}.json"
    try:
        data = _wikidata_json(url)
    except GeocodeError:
        return ""
    entity = ((data.get("entities") or {}).get(wikidata_id) or {}) if isinstance(data, dict) else {}
    label = ((entity.get("labels") or {}).get("en") or {}).get("value") or ""
    return str(label).strip()


def _wikidata_alias(name: str, lat: float, lon: float) -> str:
    query = urllib.parse.urlencode(
        {
            "action": "wbsearchentities",
            "search": name,
            "language": "en",
            "uselang": "en",
            "type": "item",
            "limit": "5",
            "format": "json",
        }
    )
    url = "https://www.wikidata.org/w/api.php?" + query
    try:
        data = _wikidata_json(url)
    except GeocodeError:
        return ""
    hits = data.get("search") if isinstance(data, dict) else None
    if not isinstance(hits, list):
        return ""
    wanted = name.casefold()
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        match = hit.get("match") or {}
        matched = str(match.get("text") or hit.get("label") or "").strip()
        label = str(hit.get("label") or "").strip()
        entity_id = str(hit.get("id") or "").strip()
        if matched.casefold() != wanted or not label or not entity_id:
            continue
        if label.casefold() == wanted:
            return label
        if _wikidata_near(entity_id, lat, lon):
            return label
    return ""


def _wikidata_near(wikidata_id: str, lat: float, lon: float) -> bool:
    url = f"https://www.wikidata.org/wiki/Special:EntityData/{wikidata_id}.json"
    try:
        data = _wikidata_json(url)
    except GeocodeError:
        return False
    entity = ((data.get("entities") or {}).get(wikidata_id) or {}) if isinstance(data, dict) else {}
    claims = ((entity.get("claims") or {}).get("P625") or []) if isinstance(entity, dict) else []
    for claim in claims:
        value = (((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {})
        try:
            entity_lat = float(value["latitude"])
            entity_lon = float(value["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if haversine_m(lat, lon, entity_lat, entity_lon) <= 25_000:
            return True
    return False


def _country_lookup(lat: float, lon: float) -> tuple[str, str]:
    """Country and ISO code from a server-side lookup when Nominatim omitted them."""
    data = _geocoding_sh(lat, lon)
    if data is None:
        return "", ""
    country = str(data.get("country") or "").strip()
    code = str(data.get("country_code") or "").strip().upper()
    return country, code


def _wikidata_json(url: str):
    with _wikidata_lock:
        return fetch_json(url, {"User-Agent": USER_AGENT})


def _geocoding_sh(lat: float, lon: float) -> dict | None:
    url = "https://geocoding.sh/reverse-geocode?" + urllib.parse.urlencode(
        {
            "lat": f"{lat:.6f}",
            "lon": f"{lon:.6f}",
        }
    )
    try:
        with _geocoding_sh_lock:
            data = fetch_json(url, {"User-Agent": USER_AGENT})
    except GeocodeError:
        return None
    if not isinstance(data, dict):
        return None
    return data


def _overpass(query: str) -> dict:
    with _overpass_lock:
        return _overpass_unlocked(query)


def _overpass_unlocked(query: str) -> dict:
    payload = urllib.parse.urlencode({"data": query}).encode()
    last_error = "The coast lookup failed."
    for url in OVERPASS_URLS:
        request = urllib.request.Request(
            url,
            data=payload,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                raw = response.read()
        except Exception as exc:
            last_error = str(exc) or last_error
            continue
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            last_error = "The coast lookup returned something that was not JSON."
            continue
        if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
            last_error = "The coast lookup returned an unexpected response."
            continue
        remark = str(data.get("remark") or "").strip()
        if remark and not data["elements"]:
            last_error = remark
            continue
        return data
    raise GeocodeError(last_error)


def _closest_on_geometry(
    lat: float, lon: float, geometry: list
) -> tuple[float, float, float, float, float, float, float] | None:
    best = None
    previous = None
    for point in geometry:
        try:
            point_lat = float(point["lat"])
            point_lon = float(point["lon"])
        except (KeyError, TypeError, ValueError):
            previous = None
            continue
        if previous is None:
            distance = haversine_m(lat, lon, point_lat, point_lon)
            candidate = (distance, point_lat, point_lon, point_lat, point_lon, point_lat, point_lon)
            if best is None or candidate[0] < best[0]:
                best = candidate
            previous = (point_lat, point_lon)
            continue
        else:
            close_lat, close_lon = _closest_on_segment(
                lat, lon, previous[0], previous[1], point_lat, point_lon
            )
            candidate = (
                haversine_m(lat, lon, close_lat, close_lon),
                close_lat,
                close_lon,
                previous[0],
                previous[1],
                point_lat,
                point_lon,
            )
        if best is None or candidate[0] < best[0]:
            best = candidate
        previous = (point_lat, point_lon)
    if best is not None and best[3] == best[5] and best[4] == best[6]:
        best = _segment_through_vertex(geometry, best)
    return best


def _segment_through_vertex(
    geometry: list, best: tuple[float, float, float, float, float, float, float]
) -> tuple[float, float, float, float, float, float, float]:
    """A nearest vertex is not a segment. Use the neighboring coastline edge."""
    points = []
    for point in geometry:
        try:
            points.append((float(point["lat"]), float(point["lon"])))
        except (KeyError, TypeError, ValueError):
            continue
    for index, point in enumerate(points):
        if point != (best[1], best[2]):
            continue
        if index + 1 < len(points) and points[index + 1] != point:
            nxt = points[index + 1]
            return (best[0], best[1], best[2], point[0], point[1], nxt[0], nxt[1])
        if index > 0 and points[index - 1] != point:
            prev = points[index - 1]
            return (best[0], best[1], best[2], prev[0], prev[1], point[0], point[1])
    return best


def _on_water_side(
    lat: float, lon: float, lat1: float, lon1: float, lat2: float, lon2: float
) -> bool:
    """OSM coastlines keep land on the left and water on the right."""
    lon1 = _unwrap_lon(lon1, lon)
    lon2 = _unwrap_lon(lon2, lon)
    mean_lat = math.radians((lat1 + lat2) / 2.0)
    scale = math.cos(mean_lat) * 6_371_000.0

    def xy(point_lat: float, point_lon: float) -> tuple[float, float]:
        return (math.radians(point_lon) * scale, math.radians(point_lat) * 6_371_000.0)

    px, py = xy(lat, lon)
    ax, ay = xy(lat1, lon1)
    bx, by = xy(lat2, lon2)
    cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
    return cross < 0


def _closest_on_segment(
    lat: float, lon: float, lat1: float, lon1: float, lat2: float, lon2: float
) -> tuple[float, float]:
    lon1 = _unwrap_lon(lon1, lon)
    lon2 = _unwrap_lon(lon2, lon)
    mean_lat = math.radians((lat1 + lat2) / 2.0)
    scale = math.cos(mean_lat) * 6_371_000.0

    def xy(point_lat: float, point_lon: float) -> tuple[float, float]:
        return (math.radians(point_lon) * scale, math.radians(point_lat) * 6_371_000.0)

    px, py = xy(lat, lon)
    ax, ay = xy(lat1, lon1)
    bx, by = xy(lat2, lon2)
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 == 0:
        return lat1, _wrap_lon(lon1)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
    return lat1 + (lat2 - lat1) * t, _wrap_lon(lon1 + (lon2 - lon1) * t)


def _unwrap_lon(lon: float, ref: float) -> float:
    while lon - ref > 180:
        lon -= 360
    while lon - ref < -180:
        lon += 360
    return lon


def _wrap_lon(lon: float) -> float:
    return (lon + 180) % 360 - 180


def _begin_elevation_batch(points: list[tuple[float, float]]) -> None:
    global _elevation_batch_keys, _elevation_batch_points, _elevation_batch_result
    global _elevation_batch_ready, _elevation_batch_started
    with _elevation_batch_lock:
        _elevation_batch_points = list(points)
        _elevation_batch_keys = {coordinate_key(lat, lon) for lat, lon in points}
        _elevation_batch_result = None
        _elevation_batch_ready = threading.Event()
        _elevation_batch_started = False


def _end_elevation_batch() -> None:
    global _elevation_batch_keys, _elevation_batch_points, _elevation_batch_result
    global _elevation_batch_ready, _elevation_batch_started
    with _elevation_batch_lock:
        _elevation_batch_keys = None
        _elevation_batch_points = None
        _elevation_batch_result = None
        _elevation_batch_ready = None
        _elevation_batch_started = False


def _lookup_elevation(lat: float, lon: float) -> float:
    global _elevation_batch_started, _elevation_batch_result
    key = coordinate_key(lat, lon)
    with _elevation_batch_lock:
        in_batch = _elevation_batch_keys is not None and key in _elevation_batch_keys
        starter = False
        ready = None
        points: list[tuple[float, float]] | None = None
        if in_batch:
            starter = not _elevation_batch_started
            if starter:
                _elevation_batch_started = True
            ready = _elevation_batch_ready
            points = list(_elevation_batch_points or [])
    if not in_batch:
        return _elevation(lat, lon)
    if starter:
        try:
            result = _elevations(points or [(lat, lon)])
        except Exception as exc:
            error = str(exc) or "Elevation was not found."
            result = {
                coordinate_key(point_lat, point_lon): (None, error)
                for point_lat, point_lon in (points or [(lat, lon)])
            }
        with _elevation_batch_lock:
            _elevation_batch_result = result
        if ready is not None:
            ready.set()
    elif ready is not None:
        ready.wait()
    with _elevation_batch_lock:
        result = _elevation_batch_result or {}
    altitude, error = result.get(key, (None, "Elevation was not in the Open-Meteo response."))
    if error or altitude is None:
        raise GeocodeError(error or "Elevation was not in the Open-Meteo response.")
    return altitude


def _elevation(lat: float, lon: float) -> float:
    found = _elevations([(lat, lon)])
    altitude, error = found[coordinate_key(lat, lon)]
    if error or altitude is None:
        raise GeocodeError(error or "Elevation was not in the Open-Meteo response.")
    return altitude


def _elevations(
    points: list[tuple[float, float]],
) -> dict[tuple[float, float], tuple[float | None, str | None]]:
    ordered: list[tuple[float, float, tuple[float, float]]] = []
    seen: set[tuple[float, float]] = set()
    for lat, lon in points:
        key = coordinate_key(lat, lon)
        if key in seen:
            continue
        seen.add(key)
        ordered.append((lat, lon, key))
    if not ordered:
        return {}
    url = "https://api.open-meteo.com/v1/elevation?" + urllib.parse.urlencode(
        {
            "latitude": ",".join(f"{lat:.6f}" for lat, _, _ in ordered),
            "longitude": ",".join(f"{lon:.6f}" for _, lon, _ in ordered),
        }
    )
    result: dict[tuple[float, float], tuple[float | None, str | None]] = {}
    try:
        with _open_meteo_lock:
            data = fetch_json(url, {"User-Agent": USER_AGENT})
        values = data.get("elevation") if isinstance(data, dict) else None
        if not isinstance(values, list):
            raise GeocodeError("Elevation was not in the Open-Meteo response.")
    except GeocodeError as exc:
        error = str(exc)
        for _, _, key in ordered:
            result[key] = (None, error)
        return result
    except Exception as exc:
        error = str(exc) or "Elevation was not found."
        for _, _, key in ordered:
            result[key] = (None, error)
        return result
    for index, (_, _, key) in enumerate(ordered):
        if index >= len(values) or values[index] is None:
            result[key] = (None, "Elevation was not in the Open-Meteo response.")
            continue
        try:
            result[key] = (float(values[index]), None)
        except (TypeError, ValueError):
            result[key] = (None, "Elevation was not in the Open-Meteo response.")
    return result


def _first(address: dict, *keys: str) -> str:
    for key in keys:
        value = address.get(key)
        if value:
            return str(value).strip()
    return ""
