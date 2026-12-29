"""Localhost API for the GeoPhoto window. It does not listen on other interfaces."""

from __future__ import annotations

import json
import mimetypes
import secrets
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from geophoto.backup import BackupError
from geophoto.geocode import GeocodeError, lookup
from geophoto.immich import refresh_paths
from geophoto.library import Library
from geophoto.metadata import GeoUpdate, MetadataError, apply_written, read_many
from geophoto.reverse_geo import Place, coordinate_key, reverse_lookup, reverse_lookups, reverse_place
from geophoto.settings import Settings, load_settings, normalize_map_style, save_settings
from geophoto.tagging import PhotoRef, commit, plan_writes
from geophoto.map_theme import TileError, normalize_tile, palette_stamp, render_theme_tile
from geophoto.theme import load_palette, readable_palette, theme_payload

WEB_ROOT = Path(__file__).resolve().parent / "web"
STATIC = {
    "/app.css": "app.css",
    "/app.js": "app.js",
    "/save_state.js": "save_state.js",
    "/vendor/leaflet.css": "vendor/leaflet.css",
    "/vendor/leaflet.js": "vendor/leaflet.js",
}


class State:
    def __init__(self) -> None:
        self.library = Library()
        self.token = secrets.token_urlsafe(32)
        self.browse = None  # set by the window to open a native folder dialog
        self._settings_lock = threading.Lock()


class GeoHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, state: State):
        self.state = state
        super().__init__(server_address, _handler(state))


def serve(host: str = "127.0.0.1", port: int = 0) -> tuple[GeoHTTPServer, str]:
    if host not in {"127.0.0.1", "localhost"}:
        raise ValueError("GeoPhoto only listens on localhost.")
    state = State()
    httpd = GeoHTTPServer((host, port), state)
    bound = httpd.server_address[1]
    return httpd, f"http://127.0.0.1:{bound}/"


def _handler(state: State):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def do_GET(self) -> None:
            self._route("GET")

        def do_POST(self) -> None:
            self._route("POST")

        def _route(self, method: str) -> None:
            try:
                if not self._local_host():
                    self._json(403, {"error": "GeoPhoto only accepts requests to localhost."})
                    return
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                if method == "GET" and path == "/":
                    self._page()
                    return
                if method == "GET" and path in STATIC:
                    self._static(STATIC[path])
                    return
                if method == "GET" and path == "/favicon.ico":
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if not self._authorized(parsed):
                    self._json(401, {"error": "This GeoPhoto session was not recognized."})
                    return
                query = urllib.parse.parse_qs(parsed.query)
                if method == "GET" and path == "/api/theme":
                    payload = theme_payload()
                    payload["map_stamp"] = palette_stamp(readable_palette(load_palette()))
                    self._json(200, payload)
                elif method == "GET" and path.startswith("/api/theme-tile/"):
                    self._theme_tile(path)
                elif method == "GET" and path == "/api/photos":
                    self._json(200, state.library.snapshot())
                elif method == "GET" and path == "/api/thumb":
                    self._thumb(query)
                elif method == "GET" and path == "/api/settings":
                    self._json(200, _public_settings(load_settings()))
                elif method == "POST" and path == "/api/open":
                    self._open()
                elif method == "POST" and path == "/api/browse":
                    self._browse()
                elif method == "POST" and path == "/api/geocode":
                    self._geocode()
                elif method == "POST" and path == "/api/reverse":
                    self._reverse()
                elif method == "POST" and path == "/api/reverse-selection":
                    self._reverse_selection()
                elif method == "POST" and path == "/api/write":
                    self._write()
                elif method == "POST" and path == "/api/refresh-places":
                    self._refresh_places()
                elif method == "POST" and path == "/api/settings":
                    self._save_settings()
                else:
                    self._json(404, {"error": "Not found."})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except (MetadataError, GeocodeError) as exc:
                self._json(400, {"error": str(exc)})
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception as exc:
                self._json(500, {"error": str(exc)})

        def _local_host(self) -> bool:
            host = (self.headers.get("Host") or "").strip().lower()
            if host.startswith("[") and "]" in host:
                host = host[1 : host.index("]")]
            elif host.count(":") == 1:
                name, port = host.rsplit(":", 1)
                if port.isdigit():
                    host = name
            return host in {"127.0.0.1", "localhost"}

        def _authorized(self, parsed) -> bool:
            supplied = self.headers.get("X-GeoPhoto-Token", "")
            if not supplied:
                supplied = urllib.parse.parse_qs(parsed.query).get("token", [""])[0]
            try:
                return secrets.compare_digest(supplied, state.token)
            except Exception:
                return False

        def _page(self) -> None:
            html = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
            html = html.replace("__GEOPHOTO_TOKEN__", state.token)
            raw = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(raw)

        def _static(self, name: str) -> None:
            path = WEB_ROOT / name
            if not path.is_file():
                self._json(404, {"error": "Missing interface file."})
                return
            raw = path.read_bytes()
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
            if name.endswith(".js"):
                mime = "text/javascript; charset=utf-8"
            elif name.endswith(".css"):
                mime = "text/css; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _theme_tile(self, path: str) -> None:
            parts = path.strip("/").split("/")
            if len(parts) != 5 or parts[0] != "api" or parts[1] != "theme-tile" or not parts[4].endswith(".png"):
                self._json(404, {"error": "Not found."})
                return
            try:
                zoom = int(parts[2])
                column = int(parts[3])
                row = int(parts[4][:-4])
                normalize_tile(zoom, column, row)
            except ValueError:
                self._json(400, {"error": "Map tile is out of range."})
                return
            try:
                raw = render_theme_tile(zoom, column, row)
            except TileError as exc:
                self._json(502, {"error": str(exc)})
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _thumb(self, query: dict) -> None:
            rel = (query.get("id") or [""])[0]
            edge = 256
            raw_size = (query.get("size") or [""])[0]
            if raw_size:
                try:
                    edge = int(raw_size)
                except ValueError:
                    edge = 256
            raw, decoded = state.library.render_thumbnail(rel, edge)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "private, max-age=86400" if decoded else "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _open(self) -> None:
            body = self._body()
            raw_paths = body.get("paths")
            if isinstance(raw_paths, list) and raw_paths:
                opened = state.library.open_targets([str(item) for item in raw_paths])
            else:
                opened = state.library.open_targets([str(body.get("path") or "")])
            folder = Path(opened["path"])
            _remember_folder(folder)
            self._json(200, opened)

        def _browse(self) -> None:
            if state.browse is None:
                self._json(200, {"unavailable": True})
                return
            chosen = state.browse()
            if not chosen:
                self._json(200, {"cancelled": True})
                return
            folder = Path(chosen)
            state.library.open_folder(folder)
            _remember_folder(folder.resolve())
            self._json(200, {"path": str(folder.resolve())})

        def _geocode(self) -> None:
            body = self._body()
            result = lookup(str(body.get("query") or ""))
            self._json(
                200,
                {
                    "provider": result.provider,
                    "hits": [hit.as_dict() for hit in result.hits],
                },
            )

        def _reverse(self) -> None:
            body = self._body()
            lat = float(body["lat"])
            lon = float(body["lon"])
            place = reverse_lookup(lat, lon)
            self._json(
                200,
                {
                    "lat": place.lat,
                    "lon": place.lon,
                    "altitude": place.altitude,
                    "city": place.city,
                    "state": place.state,
                    "country": place.country,
                    "country_code": place.country_code,
                    "sublocation": place.sublocation,
                    "display_name": place.display_name,
                    "reverse_error": place.reverse_error,
                    "elevation_error": place.elevation_error,
                },
            )

        def _reverse_selection(self) -> None:
            body = self._body()
            ids = body.get("ids") or []
            if not isinstance(ids, list) or not ids:
                raise ValueError("Select at least one photo.")
            resolved: list[tuple[str, Path]] = []
            for rel in ids:
                if not isinstance(rel, str):
                    raise ValueError("A photo id was not a string.")
                resolved.append((rel, state.library.resolve(rel)))
            fresh = read_many([path for _, path in resolved])
            skipped: list[str] = []
            failed: list[dict] = []
            located: list[tuple[str, float, float]] = []
            for rel, path in resolved:
                info = fresh.get(str(path)) or fresh.get(str(path.resolve()))
                if info is None:
                    failed.append({"id": rel, "error": f"Could not read {path.name}."})
                    continue
                if not info.has_gps or info.lat is None or info.lon is None:
                    skipped.append(rel)
                    continue
                located.append((rel, float(info.lat), float(info.lon)))
            lookups = reverse_lookups([(lat, lon) for _, lat, lon in located])
            places: dict[str, dict] = {}
            filled = 0
            missing_names = 0
            missing_elevation = 0
            for rel, lat, lon in located:
                place = lookups[coordinate_key(lat, lon)]
                payload = _place_payload(place)
                places[rel] = payload
                if place.reverse_error:
                    failed.append({"id": rel, "error": place.reverse_error})
                    if place.elevation_error or place.altitude is None:
                        missing_elevation += 1
                    continue
                filled += 1
                if not any(payload[field] for field in ("city", "state", "country", "sublocation")):
                    missing_names += 1
                if place.elevation_error or place.altitude is None:
                    missing_elevation += 1
            self._json(
                200,
                {
                    "places": places,
                    "skipped": skipped,
                    "failed": failed,
                    "message": _lookup_summary(
                        filled, skipped, failed, missing_names, missing_elevation
                    ),
                },
            )

        def _write(self) -> None:
            body = self._body()
            items = body.get("items")
            if items is not None:
                self._write_items(items)
                return
            ids = body.get("ids") or []
            if not isinstance(ids, list) or not ids:
                raise ValueError("Select at least one photo.")
            overwrite = str(body.get("overwrite") or "ask")
            update = _update_from_body(body)
            photos: list[PhotoRef] = []
            resolved: list[tuple[str, Path]] = []
            for rel in ids:
                if not isinstance(rel, str):
                    raise ValueError("A photo id was not a string.")
                resolved.append((rel, state.library.resolve(rel)))
            fresh = read_many([path for _, path in resolved])
            unread: list[dict] = []
            for rel, path in resolved:
                info = fresh.get(str(path))
                if info is None:
                    info = fresh.get(str(path.resolve()))
                if info is None:
                    unread.append(
                        {
                            "id": rel,
                            "error": f"Could not read {path.name}, so it was not written.",
                        }
                    )
                    continue
                photos.append(PhotoRef(id=rel, path=path, info=info))
            plan = plan_writes(photos, update, overwrite)
            if plan.confirm and not plan.ready:
                self._json(
                    409,
                    {
                        "need_confirm": True,
                        "files": [{"id": photo.id, "name": photo.path.name} for photo in plan.confirm],
                    },
                )
                return
            written: list[str] = []
            failed: list[dict] = list(unread)
            unchanged: list[str] = []
            warnings: list[str] = []
            for photo in plan.ready:
                try:
                    changed, warning = commit(photo.path, update)
                    if warning:
                        warnings.append(f"{photo.path.name}: {warning}")
                    if not changed:
                        unchanged.append(photo.id)
                        continue
                    written.append(photo.id)
                except (MetadataError, BackupError, OSError, ValueError) as exc:
                    failed.append({"id": photo.id, "error": str(exc)})
            if written:
                paths = [state.library.resolve(rel) for rel in written]
                written_by_id = {photo.id: photo for photo in plan.ready}
                reread_failed = False
                try:
                    infos = read_many(paths)
                except MetadataError as exc:
                    infos = {}
                    reread_failed = True
                    warnings.append(f"Wrote the files, but could not reread them: {exc}")
                omitted: list[str] = []
                for rel, path in zip(written, paths):
                    info = infos.get(str(path)) or infos.get(str(path.resolve()))
                    if info is None:
                        source = written_by_id.get(rel)
                        if source is None:
                            continue
                        info = apply_written(source.info, update)
                        if not reread_failed:
                            omitted.append(path.name)
                    state.library.update_info(rel, info)
                if omitted:
                    warnings.append(
                        "Wrote the files, but could not reread " + ", ".join(omitted) + "."
                    )
            handled = set(written) | {item["id"] for item in failed} | set(unchanged)
            skipped = [photo.id for photo in photos if photo.id not in handled]
            immich_message = ""
            if written:
                settings = load_settings()
                immich = refresh_paths([state.library.resolve(rel) for rel in written], settings)
                immich_message = immich.message
            message = _summary(written, skipped, failed, warnings, immich_message)
            self._json(
                200,
                {
                    "written": written,
                    "skipped": skipped,
                    "failed": failed,
                    "warnings": warnings,
                    "immich": immich_message,
                    "message": message,
                },
            )

        def _write_items(self, items: object) -> None:
            if not isinstance(items, list) or not items:
                raise ValueError("Select at least one photo.")
            written: list[str] = []
            failed: list[dict] = []
            unchanged: list[str] = []
            warnings: list[str] = []
            resolved: list[tuple[str, Path, GeoUpdate]] = []
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError("A photo update was not an object.")
                rel = item.get("id")
                if not isinstance(rel, str) or not rel:
                    raise ValueError("A photo id was not a string.")
                resolved.append((rel, state.library.resolve(rel), _update_from_body(item)))
            fresh = read_many([path for _, path, _ in resolved])
            written_info: dict[str, tuple[Path, object, GeoUpdate]] = {}
            for rel, path, update in resolved:
                info = fresh.get(str(path)) or fresh.get(str(path.resolve()))
                if info is None:
                    failed.append(
                        {
                            "id": rel,
                            "error": f"Could not read {path.name}, so it was not written.",
                        }
                    )
                    continue
                try:
                    changed, warning = commit(path, update)
                    if warning:
                        warnings.append(f"{path.name}: {warning}")
                    if not changed:
                        unchanged.append(rel)
                        continue
                    written.append(rel)
                    written_info[rel] = (path, info, update)
                except (MetadataError, BackupError, OSError, ValueError) as exc:
                    failed.append({"id": rel, "error": str(exc)})
            if written:
                paths = [written_info[rel][0] for rel in written]
                reread_failed = False
                try:
                    infos = read_many(paths)
                except MetadataError as exc:
                    infos = {}
                    reread_failed = True
                    warnings.append(f"Wrote the files, but could not reread them: {exc}")
                omitted: list[str] = []
                for rel in written:
                    path, info, update = written_info[rel]
                    reread = infos.get(str(path)) or infos.get(str(path.resolve()))
                    if reread is None:
                        reread = apply_written(info, update)
                        if not reread_failed:
                            omitted.append(path.name)
                    state.library.update_info(rel, reread)
                if omitted:
                    warnings.append(
                        "Wrote the files, but could not reread " + ", ".join(omitted) + "."
                    )
            immich_message = ""
            if written:
                settings = load_settings()
                immich = refresh_paths([state.library.resolve(rel) for rel in written], settings)
                immich_message = immich.message
            message = _summary(written, [], failed, warnings, immich_message)
            self._json(
                200,
                {
                    "written": written,
                    "skipped": [],
                    "failed": failed,
                    "warnings": warnings,
                    "immich": immich_message,
                    "message": message,
                },
            )

        def _refresh_places(self) -> None:
            body = self._body()
            ids = body.get("ids") or []
            if not isinstance(ids, list) or not ids:
                raise ValueError("Select at least one photo.")
            resolved: list[tuple[str, Path]] = []
            for rel in ids:
                if not isinstance(rel, str):
                    raise ValueError("A photo id was not a string.")
                resolved.append((rel, state.library.resolve(rel)))
            paths_by_id = {rel: path for rel, path in resolved}
            fresh = read_many([path for _, path in resolved])
            written: list[str] = []
            failed: list[dict] = []
            skipped: list[str] = []
            warnings: list[str] = []
            cache: dict[tuple[float, float], object] = {}
            for rel, path in resolved:
                info = fresh.get(str(path)) or fresh.get(str(path.resolve()))
                if info is None:
                    failed.append({"id": rel, "error": f"Could not read {path.name}, so it was not written."})
                    continue
                if not info.has_gps:
                    skipped.append(rel)
                    continue
                key = (round(info.lat or 0.0, 6), round(info.lon or 0.0, 6))
                place = cache.get(key)
                if place is None:
                    place = reverse_place(info.lat, info.lon)
                    cache[key] = place
                if place.reverse_error:
                    failed.append({"id": rel, "error": place.reverse_error})
                    continue
                update = GeoUpdate(
                    city=place.city or None,
                    state=place.state or None,
                    country=place.country or None,
                    country_code=place.country_code or None,
                    sublocation=place.sublocation or None,
                )
                if all(getattr(update, field) is None for field in ("city", "state", "country", "country_code", "sublocation")):
                    failed.append({"id": rel, "error": "The lookup returned no place names."})
                    continue
                try:
                    changed, warning = commit(path, update)
                    if warning:
                        warnings.append(f"{path.name}: {warning}")
                    if not changed:
                        continue
                    written.append(rel)
                    state.library.update_info(rel, apply_written(info, update))
                except (MetadataError, BackupError, OSError, ValueError) as exc:
                    failed.append({"id": rel, "error": str(exc)})
            if written:
                paths = [paths_by_id[rel] for rel in written]
                try:
                    infos = read_many(paths)
                except MetadataError as exc:
                    infos = {}
                    warnings.append(f"Wrote the files, but could not reread them: {exc}")
                for rel, path in zip(written, paths):
                    info = infos.get(str(path)) or infos.get(str(path.resolve()))
                    if info is not None:
                        state.library.update_info(rel, info)
            immich_message = ""
            if written:
                settings = load_settings()
                immich = refresh_paths([paths_by_id[rel] for rel in written], settings)
                immich_message = immich.message
            parts: list[str] = []
            if written:
                parts.append(f"Updated place names on {len(written)} {'file' if len(written) == 1 else 'files'}.")
            elif not failed:
                parts.append("Nothing written.")
            if skipped:
                parts.append(
                    f"Skipped {len(skipped)} {'file' if len(skipped) == 1 else 'files'} with no coordinates."
                )
            if failed:
                parts.append(f"{len(failed)} failed: {failed[0]['error']}")
            if warnings:
                parts.extend(warnings)
            if written and immich_message:
                parts.append(immich_message)
            self._json(
                200,
                {
                    "written": written,
                    "skipped": skipped,
                    "failed": failed,
                    "warnings": warnings,
                    "immich": immich_message,
                    "message": " ".join(parts),
                },
            )

        def _save_settings(self) -> None:
            body = self._body()
            with state._settings_lock:
                current = load_settings()
                if "immich_url" in body:
                    current.immich_url = str(body.get("immich_url") or "")
                if body.get("clear_api_key"):
                    current.immich_api_key = ""
                elif body.get("immich_api_key"):
                    current.immich_api_key = str(body["immich_api_key"])
                if "path_prefix_local" in body:
                    current.path_prefix_local = str(body.get("path_prefix_local") or "")
                if "path_prefix_remote" in body:
                    current.path_prefix_remote = str(body.get("path_prefix_remote") or "")
                if "map_style" in body:
                    current.map_style = normalize_map_style(body.get("map_style"))
                save_settings(current)
            self._json(200, _public_settings(load_settings()))

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 2_000_000:
                raise ValueError("Request is too large.")
            if length == 0:
                return {}
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError("Expected JSON.") from exc
            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object.")
            return payload

        def _json(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

    return Handler


def _remember_folder(folder: Path) -> None:
    settings = load_settings()
    settings.last_folder = str(folder)
    save_settings(settings)


def _public_settings(settings: Settings) -> dict:
    return {
        "immich_url": settings.immich_url,
        "has_api_key": bool(settings.immich_api_key),
        "path_prefix_local": settings.path_prefix_local,
        "path_prefix_remote": settings.path_prefix_remote,
        "last_folder": settings.last_folder,
        "map_style": normalize_map_style(settings.map_style),
        "immich_configured": settings.immich_configured,
    }


def _place_payload(place: Place) -> dict:
    return {
        "lat": place.lat,
        "lon": place.lon,
        "altitude": place.altitude,
        "city": place.city,
        "state": place.state,
        "country": place.country,
        "country_code": place.country_code,
        "sublocation": place.sublocation,
        "display_name": place.display_name,
        "reverse_error": place.reverse_error,
        "elevation_error": place.elevation_error,
    }


def _lookup_summary(
    filled: int,
    skipped: list[str],
    failed: list[dict],
    missing_names: int,
    missing_elevation: int,
) -> str:
    parts: list[str] = []
    if filled:
        noun = "photo" if filled == 1 else "photos"
        if missing_names and missing_elevation:
            parts.append(
                f"Looked up {filled} {noun}. Place names were not found on {missing_names}. Elevation was not found on {missing_elevation}."
            )
        elif missing_names:
            parts.append(
                f"Place names were not found on {missing_names} of {filled} {noun}. Elevation was filled. Apply writes them."
            )
        elif missing_elevation:
            parts.append(
                f"Place fields filled on {filled} {noun}. Elevation was not found on {missing_elevation}. Apply writes them."
            )
        else:
            parts.append(f"Place fields and elevation filled on {filled} {noun}. Apply writes them.")
    elif not failed and not skipped:
        parts.append("Nothing to look up.")
    elif not filled and not failed:
        parts.append("No selected photo has coordinates.")
    if skipped:
        parts.append(
            f"Skipped {len(skipped)} {'photo' if len(skipped) == 1 else 'photos'} with no coordinates."
        )
    if failed:
        parts.append(f"{len(failed)} failed: {failed[0]['error']}")
    return " ".join(parts)


def _update_from_body(body: dict) -> GeoUpdate:
    update = GeoUpdate()
    if body.get("lat") is not None and body.get("lon") is not None:
        update.lat = float(body["lat"])
        update.lon = float(body["lon"])
    if body.get("clear_altitude"):
        update.clear_altitude = True
    elif body.get("altitude") is not None:
        update.altitude = float(body["altitude"])
        update.write_altitude = True
    if body.get("clear_heading"):
        update.clear_heading = True
    elif body.get("heading") is not None and body.get("heading") != "":
        update.heading = float(body["heading"])
        update.write_heading = True
    for field in ("city", "state", "country", "country_code", "sublocation"):
        if field in body and body[field] is not None:
            setattr(update, field, str(body[field]))
    return update


def _summary(written, skipped, failed, warnings, immich_message: str) -> str:
    parts: list[str] = []
    if written:
        parts.append(f"Wrote {len(written)} {'file' if len(written) == 1 else 'files'}.")
    elif not failed:
        parts.append("Nothing written.")
    if skipped:
        parts.append(
            f"Skipped {len(skipped)} {'file' if len(skipped) == 1 else 'files'} that already had GPS."
        )
    if failed:
        detail = failed[0]["error"]
        parts.append(f"{len(failed)} failed: {detail}")
    if warnings:
        parts.extend(warnings)
    if written and immich_message:
        parts.append(immich_message)
    return " ".join(parts)
