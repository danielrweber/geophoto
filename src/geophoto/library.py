"""A folder of photos, including subfolders, with metadata filled in behind the list."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

from PIL import Image, ImageOps

from geophoto.metadata import GeoInfo, MetadataError, exiftool_bin, is_photo, read_many

_SKIP_NAMES = {".geophoto-backup", ".geophoto"}
_HEIF_EXT = {".heic", ".heif", ".hif", ".avif"}
_THUMB_VERSION = "2"
_LIST_EDGE = 256
_MAX_EDGE = 960


def cache_dir() -> Path:
    override = os.environ.get("GEOPHOTO_CACHE_DIR")
    if override:
        return Path(override)
    return Path.home() / ".cache" / "geophoto" / "thumbs"


class Library:
    def __init__(self) -> None:
        self.folder: Path | None = None
        self.scanning = False
        self.error: str | None = None
        self.recursive = True
        self.select: list[str] = []
        self.select_generation = 0
        self._photos: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._generation = 0
        self._revision = 0
        self._failed_thumbs: dict[str, tuple[float, bytes]] = {}

    def open_folder(self, folder: Path, *, recursive: bool = True, select: list[str] | None = None) -> None:
        folder = folder.expanduser().resolve()
        if not folder.is_dir():
            raise ValueError(f"{folder} is not a folder.")
        chosen = [item for item in (select or []) if item]
        with self._lock:
            self._generation += 1
            generation = self._generation
            self.folder = folder
            self.recursive = recursive
            self.select = chosen
            self.select_generation += 1
            self._photos = {}
            self.scanning = True
            self.error = None
        thread = threading.Thread(target=self._scan, args=(folder, generation, recursive), daemon=True)
        thread.start()

    def open_targets(self, raw_paths: list[str]) -> dict:
        folder, recursive, select = resolve_open_targets(raw_paths)
        self.open_folder(folder, recursive=recursive, select=select)
        return {"path": str(folder), "select": select, "recursive": recursive}

    def snapshot(self) -> dict:
        with self._lock:
            photos = list(self._photos.values())
            folder = str(self.folder) if self.folder else ""
            scanning = self.scanning
            error = self.error
            select = list(self.select)
            select_generation = self.select_generation
            recursive = self.recursive
        photos.sort(key=lambda photo: (photo.get("date") or "9999-99-99", photo["rel"].lower()))
        return {
            "folder": folder,
            "scanning": scanning,
            "error": error,
            "photos": photos,
            "select": select,
            "select_generation": select_generation,
            "recursive": recursive,
        }

    def resolve(self, rel: str) -> Path:
        with self._lock:
            folder = self.folder
        if folder is None:
            raise ValueError("Open a folder first.")
        rel = rel.replace("\\", "/").lstrip("/")
        if not rel or ".." in Path(rel).parts:
            raise ValueError("That file is outside the open folder.")
        path = (folder / rel).resolve()
        root = folder.resolve()
        if path != root and root not in path.parents:
            raise ValueError("That file is outside the open folder.")
        if not path.is_file() or not is_photo(path):
            raise ValueError("That file is not a photo in this folder.")
        return path

    def photo(self, rel: str) -> dict | None:
        with self._lock:
            return self._photos.get(rel)

    def update_info(self, rel: str, info: GeoInfo) -> None:
        with self._lock:
            current = self._photos.get(rel)
            if current is None:
                return
            self._revision += 1
            current.update(_public_fields(info))
            current["meta"] = True
            current["read_error"] = ""
            current["revision"] = self._revision

    def thumbnail(self, rel: str, edge: int = _LIST_EDGE) -> bytes:
        image, _decoded = self.render_thumbnail(rel, edge)
        return image

    def render_thumbnail(self, rel: str, edge: int = _LIST_EDGE) -> tuple[bytes, bool]:
        path = self.resolve(rel)
        edge = _clamp_edge(edge)
        stat = path.stat()
        digest = hashlib.sha256(
            f"{path}:{stat.st_mtime_ns}:{stat.st_size}:{edge}:{_THUMB_VERSION}".encode()
        ).hexdigest()
        cached = cache_dir() / f"{digest}.jpg"
        if cached.is_file():
            return cached.read_bytes(), True
        failed = self._failed_thumbs.get(digest)
        if failed and time.monotonic() - failed[0] < 20:
            return failed[1], False
        image, decoded = _make_thumb(path, edge)
        if not decoded:
            self._failed_thumbs[digest] = (time.monotonic(), image)
            return image, False
        self._failed_thumbs.pop(digest, None)
        cached.parent.mkdir(parents=True, exist_ok=True)
        temporary = cached.with_name(f"{cached.stem}.{uuid.uuid4().hex}.partial")
        try:
            temporary.write_bytes(image)
            os.replace(temporary, cached)
        finally:
            temporary.unlink(missing_ok=True)
        return image, True

    def _scan(self, folder: Path, generation: int, recursive: bool = True) -> None:
        try:
            paths = list(_iter_photos(folder, recursive=recursive))
            with self._lock:
                if generation != self._generation:
                    return
                self._photos = {path.relative_to(folder).as_posix(): _stub(folder, path) for path in paths}
            for start in range(0, len(paths), 40):
                chunk = paths[start : start + 40]
                with self._lock:
                    if generation != self._generation:
                        return
                    revisions = {}
                    for path in chunk:
                        rel = path.relative_to(folder).as_posix()
                        current = self._photos.get(rel)
                        if current is not None:
                            revisions[rel] = current.get("revision", 0)
                try:
                    infos = read_many(chunk)
                except MetadataError as exc:
                    with self._lock:
                        if generation != self._generation:
                            return
                        self.error = str(exc)
                        for path in chunk:
                            rel = path.relative_to(folder).as_posix()
                            current = self._photos.get(rel)
                            if current is None or current.get("revision", 0) != revisions.get(rel):
                                continue
                            current["meta"] = True
                            current["read_error"] = "Could not read metadata."
                    continue
                with self._lock:
                    if generation != self._generation:
                        return
                    # A later batch recovered, so this error must not stay and
                    # replace a status message from a write that happens next.
                    self.error = None
                    for path in chunk:
                        rel = path.relative_to(folder).as_posix()
                        current = self._photos.get(rel)
                        if current is None or current.get("revision", 0) != revisions.get(rel):
                            continue
                        info = infos.get(str(path))
                        if info is None:
                            info = infos.get(str(path.resolve()))
                        if info is None:
                            current["meta"] = True
                            current["read_error"] = "Could not read metadata."
                            continue
                        current.update(_public_fields(info))
                        current["meta"] = True
                        current["read_error"] = ""
        except Exception as exc:
            with self._lock:
                if generation == self._generation:
                    self.error = str(exc)
        finally:
            with self._lock:
                if generation == self._generation:
                    self.scanning = False


def path_from_arg(raw: str) -> Path:
    text = str(raw or "").strip()
    if text.startswith("file:"):
        parsed = urllib.parse.urlparse(text)
        text = urllib.parse.unquote(parsed.path)
    return Path(text).expanduser()


def resolve_open_targets(raw_paths: list[str]) -> tuple[Path, bool, list[str]]:
    """A folder stays recursive. A photo opens its directory and names that photo."""
    cleaned: list[Path] = []
    for raw in raw_paths:
        path = path_from_arg(raw)
        if not str(path):
            continue
        if not path.exists():
            raise ValueError(f"{path} does not exist.")
        cleaned.append(path.resolve())
    if not cleaned:
        raise ValueError("Drop a photo, or open a folder.")
    first = cleaned[0]
    if first.is_dir():
        return first, True, []
    photos = [path for path in cleaned if path.is_file() and is_photo(path)]
    if not photos:
        raise ValueError(f"{first.name} is not a photo GeoPhoto can open.")
    folder = photos[0].parent
    select = [path.name for path in photos if path.parent == folder]
    return folder, False, select


def _iter_photos(folder: Path, recursive: bool = True):
    if not recursive:
        try:
            names = sorted(folder.iterdir(), key=lambda path: path.name.lower())
        except OSError:
            return
        for path in names:
            if path.name.startswith(".") or path.name in _SKIP_NAMES:
                continue
            if path.is_file() and is_photo(path):
                yield path
        return
    for directory, dirnames, filenames in os.walk(folder):
        dirnames[:] = sorted(name for name in dirnames if not name.startswith(".") and name not in _SKIP_NAMES)
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            path = Path(directory) / name
            if is_photo(path):
                yield path


def _stub(folder: Path, path: Path) -> dict:
    rel = path.relative_to(folder).as_posix()
    return {
        "id": rel,
        "rel": rel,
        "name": path.name,
        "kind": _kind(path),
        "meta": False,
        "read_error": "",
        "revision": 0,
        "has_gps": False,
        "lat": None,
        "lon": None,
        "altitude": None,
        "heading": None,
        "heading_ref": None,
        "city": "",
        "state": "",
        "country": "",
        "country_code": "",
        "sublocation": "",
        "taken": None,
        "date": None,
    }


def _public_fields(info: GeoInfo) -> dict:
    return {
        "has_gps": info.has_gps,
        "lat": info.lat,
        "lon": info.lon,
        "altitude": info.altitude,
        "heading": info.heading,
        "heading_ref": info.heading_ref,
        "city": info.city,
        "state": info.state,
        "country": info.country,
        "country_code": info.country_code,
        "sublocation": info.sublocation,
        "taken": info.taken,
        "date": info.date,
    }


def _kind(path: Path) -> str:
    from geophoto.metadata import classify

    try:
        return classify(path)
    except Exception:
        return "image"


def _clamp_edge(edge: int) -> int:
    try:
        value = int(edge)
    except (TypeError, ValueError):
        return _LIST_EDGE
    return max(32, min(value, _MAX_EDGE))


def _make_thumb(path: Path, edge: int = _LIST_EDGE) -> tuple[bytes, bool]:
    raw = _open_image(path)
    if raw is None:
        raw = _open_heif(path)
    if raw is None:
        preview = _exif_preview(path)
        if preview:
            raw = _open_image_bytes(preview)
    if raw is None:
        return _placeholder(), False
    raw = ImageOps.exif_transpose(raw)
    raw.thumbnail((edge, edge))
    frame = raw.convert("RGB")
    buffer = io.BytesIO()
    frame.save(buffer, "JPEG", quality=80)
    return buffer.getvalue(), True


def _open_image(path: Path) -> Image.Image | None:
    try:
        with Image.open(path) as image:
            image.load()
            return image.copy()
    except Exception:
        return None


def _open_image_bytes(data: bytes) -> Image.Image | None:
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            return image.copy()
    except Exception:
        return None


def _open_heif(path: Path) -> Image.Image | None:
    if path.suffix.lower() not in _HEIF_EXT:
        return None
    opened = _open_heif_with_pillow(path)
    if opened is not None:
        return opened
    opened = _convert_heif(path, "heif-convert")
    if opened is not None:
        return opened
    return _convert_heif(path, "ffmpeg")


def _open_heif_with_pillow(path: Path) -> Image.Image | None:
    try:
        from pillow_heif import register_heif_opener
    except ImportError:
        return None
    try:
        register_heif_opener()
    except Exception:
        return None
    return _open_image(path)


def _convert_heif(path: Path, tool: str) -> Image.Image | None:
    binary = shutil.which(tool)
    if not binary:
        return None
    with tempfile.TemporaryDirectory(prefix="geophoto-heif-") as temporary:
        output = Path(temporary) / "preview.jpg"
        if tool == "heif-convert":
            command = [binary, "-q", "85", str(path), str(output)]
        else:
            command = [
                binary,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(path),
                "-frames:v",
                "1",
                str(output),
            ]
        try:
            completed = subprocess.run(command, capture_output=True, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if completed.returncode != 0 and not output.is_file():
            extras = sorted(Path(temporary).glob("*.jpg"))
            if not extras:
                return None
            output = extras[0]
        if not output.is_file():
            extras = sorted(Path(temporary).glob("*.jpg"))
            if not extras:
                return None
            output = extras[0]
        return _open_image(output)


def _exif_preview(path: Path) -> bytes | None:
    binary = exiftool_bin()
    for tag in ("-PreviewImage", "-JpgFromRaw", "-ThumbnailImage"):
        try:
            completed = subprocess.run(
                [binary, "-b", "-m", tag, str(path)],
                capture_output=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if completed.returncode == 0 and completed.stdout and _open_image_bytes(completed.stdout):
            return completed.stdout
    return None


def _placeholder() -> bytes:
    image = Image.new("RGB", (64, 48), (61, 72, 77))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=70)
    return buffer.getvalue()
