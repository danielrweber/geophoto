"""Place-name lookup.

The default provider is auto: Nominatim and Photon together, unless
GOOGLE_MAPS_API_KEY is set, in which case the lookup goes to Google.
osm keeps Nominatim's order, labels a Photon hit within 100 m as osm+photon
without moving Nominatim's point, appends the rest, and returns five hits.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

USER_AGENT = "geo-cli/1.2"
FETCH_LIMIT = 8
MAX_HITS = 5
DEDUP_METERS = 100.0
# Tests set this to 0. Nominatim's usage policy is one request per second.
NOMINATIM_MIN_INTERVAL = 1.05

PROVIDERS = ("auto", "osm", "nominatim", "photon", "google")

_nominatim_lock = threading.Lock()
_nominatim_last = 0.0


class GeocodeError(Exception):
    pass


@dataclass
class Hit:
    lat: float
    lon: float
    name: str
    source: str
    kind: str = ""

    def as_dict(self) -> dict:
        return {
            "lat": self.lat,
            "lon": self.lon,
            "name": self.name,
            "source": self.source,
            "kind": self.kind,
        }


@dataclass
class LookupResult:
    hits: list[Hit]
    provider: str
    requested: str


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6_371_000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(min(1.0, a)))


def resolve_provider(provider: str) -> str:
    if provider not in PROVIDERS:
        raise GeocodeError(f"Unknown provider {provider!r}. Use one of: {', '.join(PROVIDERS)}")
    if provider != "auto":
        return provider
    if os.environ.get("GOOGLE_MAPS_API_KEY", "").strip():
        return "google"
    return "osm"


def lookup(query: str, provider: str = "auto") -> LookupResult:
    query = " ".join(query.split())
    if not query:
        raise GeocodeError("Enter a place name.")
    requested = provider
    provider = resolve_provider(provider)
    if provider == "google":
        hits = _google(query)
    elif provider == "nominatim":
        hits, err = _nominatim_hits(query)
        if err and not hits:
            raise GeocodeError(err)
    elif provider == "photon":
        hits, err = _photon_hits(query)
        if err and not hits:
            raise GeocodeError(err)
    else:
        hits = _osm(query)
    return LookupResult(hits=hits[:MAX_HITS], provider=provider, requested=requested)


def merge_osm(nominatim: list[Hit], photon: list[Hit]) -> list[Hit]:
    """Nominatim order wins. A Photon hit within 100 m labels the kept hit."""
    kept = list(nominatim)
    for hit in photon:
        match = None
        for existing in kept:
            if haversine_m(existing.lat, existing.lon, hit.lat, hit.lon) <= DEDUP_METERS:
                match = existing
                break
        if match is not None:
            match.source = "osm+photon"
        else:
            kept.append(hit)
    return kept[:MAX_HITS]


def nominatim_get(endpoint: str, params: dict) -> dict | list:
    """Rate-limited Nominatim request. endpoint is 'search' or 'reverse'."""
    global _nominatim_last
    query = urllib.parse.urlencode(params)
    url = f"https://nominatim.openstreetmap.org/{endpoint}?{query}"
    with _nominatim_lock:
        wait = NOMINATIM_MIN_INTERVAL - (time.monotonic() - _nominatim_last)
        if wait > 0:
            time.sleep(wait)
        try:
            return fetch_json(url)
        finally:
            _nominatim_last = time.monotonic()


def fetch_json(url: str, extra_headers: dict | None = None):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = response.read()
    except urllib.error.HTTPError as exc:
        raise GeocodeError(f"The geocoder returned HTTP {exc.code}.") from exc
    except urllib.error.URLError as exc:
        raise GeocodeError(f"Could not reach the geocoder ({exc.reason}).") from exc
    except TimeoutError as exc:
        raise GeocodeError("The geocoder timed out.") from exc
    try:
        return json.loads(payload.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise GeocodeError("The geocoder returned something that was not JSON.") from exc


def _nominatim_hits(query: str) -> tuple[list[Hit], str | None]:
    try:
        data = nominatim_get(
            "search",
            {
                "q": query,
                "format": "json",
                "addressdetails": "1",
                "limit": str(FETCH_LIMIT),
            },
        )
    except GeocodeError as exc:
        return [], str(exc)
    hits: list[Hit] = []
    if not isinstance(data, list):
        return [], "Nominatim returned an unexpected response."
    for item in data:
        try:
            lat = float(item["lat"])
            lon = float(item["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        kind = " ".join(part for part in (item.get("class") or "", item.get("type") or "") if part)
        hits.append(
            Hit(
                lat=lat,
                lon=lon,
                name=str(item.get("display_name") or "").strip() or f"{lat:.6f}, {lon:.6f}",
                source="nominatim",
                kind=kind,
            )
        )
    return hits, None


def _photon_hits(query: str) -> tuple[list[Hit], str | None]:
    url = "https://photon.komoot.io/api/?" + urllib.parse.urlencode({"q": query, "limit": str(FETCH_LIMIT)})
    try:
        data = fetch_json(url)
    except GeocodeError as exc:
        return [], str(exc)
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list):
        return [], "Photon returned an unexpected response."
    hits: list[Hit] = []
    for feature in features:
        geometry = feature.get("geometry") or {}
        coords = geometry.get("coordinates") or []
        if len(coords) < 2:
            continue
        try:
            lon = float(coords[0])
            lat = float(coords[1])
        except (TypeError, ValueError):
            continue
        props = feature.get("properties") or {}
        hits.append(
            Hit(
                lat=lat,
                lon=lon,
                name=_photon_name(props) or f"{lat:.6f}, {lon:.6f}",
                source="photon",
                kind=" ".join(part for part in (props.get("osm_key") or "", props.get("osm_value") or "") if part),
            )
        )
    return hits, None


def _photon_name(props: dict) -> str:
    parts: list[str] = []
    for key in ("name", "street", "city", "county", "state", "country"):
        value = props.get(key)
        if value and value not in parts:
            parts.append(str(value))
    return ", ".join(parts)


def _osm(query: str) -> list[Hit]:
    with ThreadPoolExecutor(max_workers=2) as pool:
        nominatim_future = pool.submit(_nominatim_hits, query)
        photon_future = pool.submit(_photon_hits, query)
        nominatim, nominatim_error = nominatim_future.result()
        photon, photon_error = photon_future.result()
    if nominatim_error and photon_error and not nominatim and not photon:
        raise GeocodeError(f"{nominatim_error} {photon_error}")
    return merge_osm(nominatim, photon)


def _google(query: str) -> list[Hit]:
    key = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()
    if not key:
        raise GeocodeError("GOOGLE_MAPS_API_KEY is not set.")
    url = "https://maps.googleapis.com/maps/api/geocode/json?" + urllib.parse.urlencode(
        {"address": query, "key": key}
    )
    try:
        data = fetch_json(url)
    except GeocodeError as exc:
        message = str(exc).replace(key, "…")
        raise GeocodeError(message) from exc
    status = data.get("status") if isinstance(data, dict) else None
    if status == "ZERO_RESULTS":
        return []
    if status != "OK":
        raise GeocodeError(f"Google geocoding returned {status or 'an unexpected response'}.")
    hits: list[Hit] = []
    for item in (data.get("results") or [])[:FETCH_LIMIT]:
        location = ((item.get("geometry") or {}).get("location") or {})
        try:
            lat = float(location["lat"])
            lon = float(location["lng"])
        except (KeyError, TypeError, ValueError):
            continue
        types = [str(part) for part in (item.get("types") or [])[:2]]
        hits.append(
            Hit(
                lat=lat,
                lon=lon,
                name=str(item.get("formatted_address") or f"{lat:.6f}, {lon:.6f}"),
                source="google",
                kind=", ".join(types),
            )
        )
    return hits
