"""Ask Immich to re-read metadata for the files that were just written.

A library rescan does not re-read EXIF. The job is refresh-metadata on those
assets. The bulk "Missing" extraction job is a different call and is not used.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from geophoto.settings import Settings


class ImmichError(Exception):
    pass


@dataclass
class RefreshResult:
    configured: bool
    refreshed: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)
    message: str = ""


def refresh_paths(paths: list[Path], settings: Settings) -> RefreshResult:
    if not settings.immich_configured:
        return RefreshResult(configured=False, message="Immich was not refreshed.")
    try:
        found: list[tuple[Path, str]] = []
        missing: list[str] = []
        ambiguous: list[str] = []
        for path in paths:
            asset_id, problem = _find_asset(path, settings)
            if problem == "ambiguous":
                ambiguous.append(path.name)
            elif asset_id:
                found.append((path, asset_id))
            else:
                missing.append(path.name)
        if found:
            _run_refresh([asset_id for _, asset_id in found], settings)
    except ImmichError as exc:
        return RefreshResult(
            configured=True,
            message=f"The files were written. Immich was not refreshed: {exc}",
        )
    parts = []
    if found:
        noun = "asset" if len(found) == 1 else "assets"
        parts.append(f"Immich metadata refresh queued for {len(found)} {noun}.")
    if missing:
        parts.append(f"{len(missing)} {'file was' if len(missing) == 1 else 'files were'} not found in Immich.")
    if ambiguous:
        names = ", ".join(ambiguous[:4])
        parts.append(f"{names} matched more than one Immich asset and {'was' if len(ambiguous) == 1 else 'were'} not refreshed.")
    if not parts:
        parts.append("Immich had no matching assets to refresh.")
    return RefreshResult(
        configured=True,
        refreshed=[str(path) for path, _ in found],
        missing=missing,
        ambiguous=ambiguous,
        message=" ".join(parts),
    )


def _api_root(url: str) -> str:
    root = url.strip().rstrip("/")
    if root.endswith("/api"):
        return root
    return root + "/api"


def _remote_path(path: Path, settings: Settings) -> str:
    text = str(path)
    local = settings.path_prefix_local.rstrip("/")
    remote = settings.path_prefix_remote.rstrip("/")
    if local and (text == local or text.startswith(local + "/")):
        return remote + text[len(local) :]
    return text


def _request(method: str, url: str, settings: Settings, body: dict | None = None) -> tuple[int, object]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "x-api-key": settings.immich_api_key,
            "User-Agent": "GeoPhoto/0.1",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        if exc.code in {401, 403}:
            raise ImmichError("Immich rejected the API key. It needs to search assets and run jobs.") from exc
        raise ImmichError(f"Immich returned HTTP {exc.code}. {detail}".strip()) from exc
    except urllib.error.URLError as exc:
        raise ImmichError(f"Could not reach Immich ({exc.reason}).") from exc
    except TimeoutError as exc:
        raise ImmichError("Immich timed out.") from exc
    if not raw:
        return status, None
    try:
        return status, json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError:
        return status, None


def _search(body: dict, settings: Settings) -> list[dict]:
    url = _api_root(settings.immich_url) + "/search/metadata"
    status, payload = _request("POST", url, settings, body)
    if status >= 400:
        raise ImmichError(f"Immich search returned HTTP {status}.")
    return _items(payload)


def _items(payload: object) -> list[dict]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    assets = payload.get("assets")
    if isinstance(assets, dict):
        items = assets.get("items") or []
        return [item for item in items if isinstance(item, dict)]
    if isinstance(assets, list):
        return [item for item in assets if isinstance(item, dict)]
    items = payload.get("items") or []
    if isinstance(items, list):
        return [item for item in items if isinstance(item, dict)]
    return []


def _same_path(left: str, right: str) -> bool:
    return os.path.normpath(left).replace("\\", "/") == os.path.normpath(right).replace("\\", "/")


def _find_asset(path: Path, settings: Settings) -> tuple[str | None, str | None]:
    remote = _remote_path(path.resolve(), settings)
    local = str(path.resolve())
    by_path = _search({"originalPath": remote, "size": 20}, settings)
    exact = [item for item in by_path if _same_path(str(item.get("originalPath") or ""), remote)]
    if not exact and remote != local:
        by_local = _search({"originalPath": local, "size": 20}, settings)
        exact = [item for item in by_local if _same_path(str(item.get("originalPath") or ""), local)]
    if len(exact) == 1 and exact[0].get("id"):
        return str(exact[0]["id"]), None
    if len(exact) > 1:
        return None, "ambiguous"
    by_name = _search({"originalFileName": path.name, "size": 50}, settings)
    named = [item for item in by_name if item.get("originalFileName") == path.name and item.get("id")]
    suffix_matches = []
    for item in named:
        original = str(item.get("originalPath") or "").replace("\\", "/")
        if original.endswith("/" + path.name) or original.endswith(remote) or original == remote:
            suffix_matches.append(item)
    if len(suffix_matches) == 1:
        return str(suffix_matches[0]["id"]), None
    if len(suffix_matches) > 1:
        return None, "ambiguous"
    if len(named) == 1:
        return str(named[0]["id"]), None
    if len(named) > 1:
        return None, "ambiguous"
    return None, None


def _run_refresh(asset_ids: list[str], settings: Settings) -> None:
    """POST /api/assets/jobs name=refresh-metadata. Fall back to PUT for older servers."""
    root = _api_root(settings.immich_url) + "/assets/jobs"
    unique = list(dict.fromkeys(asset_ids))
    for start in range(0, len(unique), 50):
        chunk = unique[start : start + 50]
        body = {"assetIds": chunk, "name": "refresh-metadata"}
        try:
            status, _payload = _request("POST", root, settings, body)
        except ImmichError as exc:
            if "HTTP 404" in str(exc) or "HTTP 405" in str(exc):
                status, _payload = _request("PUT", root, settings, body)
            else:
                raise
        if status >= 400:
            raise ImmichError(f"Immich did not accept the metadata refresh (HTTP {status}).")
