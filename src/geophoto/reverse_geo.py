"""Reverse geocode a pin and look up its elevation.

Nominatim fills city, state, country, and sublocation. When Nominatim has no
city, a named feature such as the place name or aeroway fills City. When
country or country code is missing, a second country lookup fills those two
fields. Open-Meteo fills elevation in meters. Either lookup can fail without
discarding the coordinates. A mixed selection looks up each distinct pin once.
"""

from __future__ import annotations

import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from geophoto.geocode import USER_AGENT, GeocodeError, fetch_json, nominatim_get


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
    place = Place(lat=lat, lon=lon)
    try:
        filled = _reverse_nominatim(lat, lon)
    except GeocodeError as exc:
        place.reverse_error = str(exc)
        return place
    place.city = filled.city
    place.state = filled.state
    place.country = filled.country
    place.country_code = filled.country_code
    place.sublocation = filled.sublocation
    place.display_name = filled.display_name
    return place


def coordinate_key(lat: float, lon: float) -> tuple[float, float]:
    """Group coordinates that are the same pin, within about 10 cm."""
    return (round(float(lat), 6), round(float(lon), 6))


def reverse_lookups(points: list[tuple[float, float]]) -> dict[tuple[float, float], Place]:
    """Look up each distinct coordinate once. Shared pins reuse one result.

    One pin that fails does not stop the others.
    """
    found: dict[tuple[float, float], Place] = {}
    for lat, lon in points:
        key = coordinate_key(lat, lon)
        if key in found:
            continue
        try:
            found[key] = reverse_lookup(lat, lon)
        except Exception as exc:
            failed = Place(lat=lat, lon=lon)
            failed.reverse_error = str(exc) or "Place lookup failed."
            found[key] = failed
    return found


def reverse_lookup(lat: float, lon: float) -> Place:
    place = Place(lat=lat, lon=lon)
    with ThreadPoolExecutor(max_workers=2) as pool:
        geo_future = pool.submit(_reverse_nominatim, lat, lon)
        elevation_future = pool.submit(_elevation, lat, lon)
        try:
            filled = geo_future.result()
        except GeocodeError as exc:
            place.reverse_error = str(exc)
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
    return place


def _reverse_nominatim(lat: float, lon: float) -> Place:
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
    if not country or not code:
        fallback_country, fallback_code = _country_lookup(lat, lon)
        if not country:
            country = fallback_country
        if not code:
            code = fallback_code
    return Place(
        lat=lat,
        lon=lon,
        city=city,
        state=state,
        country=country,
        country_code=code,
        sublocation=sublocation,
        display_name=str(data.get("display_name") or ""),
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


def _country_lookup(lat: float, lon: float) -> tuple[str, str]:
    """Country and ISO code from a server-side lookup when Nominatim omitted them."""
    url = "https://geocoding.sh/reverse-geocode?" + urllib.parse.urlencode(
        {
            "lat": f"{lat:.6f}",
            "lon": f"{lon:.6f}",
        }
    )
    try:
        data = fetch_json(url, {"User-Agent": USER_AGENT})
    except GeocodeError:
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    country = str(data.get("country") or "").strip()
    code = str(data.get("country_code") or "").strip().upper()
    return country, code


def _elevation(lat: float, lon: float) -> float:
    url = "https://api.open-meteo.com/v1/elevation?" + urllib.parse.urlencode(
        {"latitude": f"{lat:.6f}", "longitude": f"{lon:.6f}"}
    )
    data = fetch_json(url, {"User-Agent": USER_AGENT})
    values = data.get("elevation") if isinstance(data, dict) else None
    if not isinstance(values, list) or not values or values[0] is None:
        raise GeocodeError("Elevation was not in the Open-Meteo response.")
    try:
        return float(values[0])
    except (TypeError, ValueError) as exc:
        raise GeocodeError("Elevation was not in the Open-Meteo response.") from exc


def _first(address: dict, *keys: str) -> str:
    for key in keys:
        value = address.get(key)
        if value:
            return str(value).strip()
    return ""
