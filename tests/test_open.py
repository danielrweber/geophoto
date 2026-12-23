import json
import os
import stat
import subprocess
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from geophoto.gui import _absolute_paths, _drop_types, _paths_from_uri_list, main as gui_main
from geophoto.library import Library, path_from_arg, resolve_open_targets
from geophoto.server import serve


ROOT = Path(__file__).resolve().parents[1]


class ResolveOpenTests(unittest.TestCase):
    def test_a_photo_opens_its_directory_and_names_that_photo(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary) / "trip"
            nested = folder / "raw"
            nested.mkdir(parents=True)
            photo = folder / "coast.jpg"
            other = folder / "ridge.jpg"
            nested_photo = nested / "hidden.jpg"
            for path in (photo, other, nested_photo):
                Image.new("RGB", (8, 8), (10, 20, 30)).save(path, "JPEG")
            opened, recursive, select = resolve_open_targets([str(photo)])
            self.assertEqual(opened, folder.resolve())
            self.assertFalse(recursive)
            self.assertEqual(select, ["coast.jpg"])

    def test_a_folder_stays_recursive(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            opened, recursive, select = resolve_open_targets([str(folder)])
            self.assertEqual(opened, folder.resolve())
            self.assertTrue(recursive)
            self.assertEqual(select, [])

    def test_file_uri_becomes_a_path(self):
        self.assertEqual(path_from_arg("file:///tmp/coast%20one.jpg"), Path("/tmp/coast one.jpg"))


class LibraryOpenPhotoTests(unittest.TestCase):
    def test_opening_a_photo_lists_only_that_directory(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary) / "trip"
            nested = folder / "raw"
            nested.mkdir(parents=True)
            photo = folder / "coast.jpg"
            other = folder / "ridge.jpg"
            nested_photo = nested / "hidden.jpg"
            for path in (photo, other, nested_photo):
                path.write_bytes(b"jpeg")
            library = Library()
            opened = library.open_targets([str(photo)])
            self._wait(library)
            snap = library.snapshot()
            ids = {item["id"] for item in snap["photos"]}
            self.assertEqual(opened["path"], str(folder.resolve()))
            self.assertEqual(snap["select"], ["coast.jpg"])
            self.assertFalse(snap["recursive"])
            self.assertEqual(ids, {"coast.jpg", "ridge.jpg"})

    def _wait(self, library: Library) -> None:
        for _ in range(100):
            if not library.snapshot()["scanning"]:
                return
            time.sleep(0.02)
        self.fail("scan did not finish")


class ServerOpenPhotoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["GEOPHOTO_CONFIG_DIR"] = str(Path(self.tmp.name) / "config")
        os.environ["GEOPHOTO_BACKUP_DIR"] = str(Path(self.tmp.name) / "backups")
        os.environ["GEOPHOTO_CACHE_DIR"] = str(Path(self.tmp.name) / "cache")
        self.httpd, self.url = serve()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        page = urllib.request.urlopen(self.url, timeout=5).read().decode()
        marker = 'name="geophoto-token" content="'
        start = page.index(marker) + len(marker)
        self.token = page[start : page.index('"', start)]

    def tearDown(self):
        for key in ("GEOPHOTO_CONFIG_DIR", "GEOPHOTO_BACKUP_DIR", "GEOPHOTO_CACHE_DIR"):
            os.environ.pop(key, None)

    def request(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        headers = {"X-GeoPhoto-Token": self.token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.url.rstrip("/") + path, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                raw = response.read()
                return response.status, json.loads(raw.decode() or "null")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode()
            return exc.code, json.loads(raw) if raw else {}

    def test_dropping_a_photo_opens_its_directory(self):
        folder = Path(self.tmp.name) / "album"
        nested = folder / "more"
        nested.mkdir(parents=True)
        photo = folder / "coast.jpg"
        other = folder / "ridge.jpg"
        nested_photo = nested / "hidden.jpg"
        for path in (photo, other, nested_photo):
            Image.new("RGB", (8, 8), (4, 8, 12)).save(path, "JPEG")
        status, opened = self.request("/api/open", {"paths": [str(photo)]})
        self.assertEqual(status, 200, opened)
        self.assertEqual(opened["select"], ["coast.jpg"])
        self.assertFalse(opened["recursive"])
        for _ in range(100):
            status, payload = self.request("/api/photos")
            if status == 200 and not payload.get("scanning"):
                break
            time.sleep(0.02)
        ids = {item["id"] for item in payload["photos"]}
        self.assertEqual(payload["folder"], str(folder.resolve()))
        self.assertEqual(payload["select"], ["coast.jpg"])
        self.assertEqual(ids, {"coast.jpg", "ridge.jpg"})


class FolioPluginTests(unittest.TestCase):
    def test_manifest_adds_a_photo_menu_entry(self):
        manifest = json.loads((ROOT / "share/folio/geophoto/manifest.json").read_text(encoding="utf-8"))
        action = manifest["actions"][0]
        self.assertEqual(manifest["folio"], 1)
        self.assertEqual(action["label"], "Open in GeoPhoto")
        self.assertEqual(action["types"], ["image/*"])
        self.assertTrue(action["files"])
        self.assertTrue(action["detach"])
        self.assertEqual(action["command"], ["./open"])

    def test_plugin_script_starts_geophoto_with_the_photo(self):
        script = ROOT / "share/folio/geophoto/open"
        self.assertTrue(script.is_file())
        self.assertTrue(script.stat().st_mode & stat.S_IXUSR)
        with TemporaryDirectory() as temporary:
            bindir = Path(temporary) / "bin"
            bindir.mkdir()
            log = Path(temporary) / "args.txt"
            fake = bindir / "geophoto"
            fake.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$@\" > " + json.dumps(str(log)) + "\n",
                encoding="utf-8",
            )
            fake.chmod(0o755)
            photo = Path(temporary) / "coast.jpg"
            photo.write_bytes(b"jpeg")
            env = os.environ.copy()
            env["PATH"] = str(bindir)
            env["HOME"] = temporary
            completed = subprocess.run(
                [str(script), str(photo)],
                check=False,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(log.read_text(encoding="utf-8"), f"{photo}\n")

    def test_desktop_file_accepts_photos(self):
        desktop = (ROOT / "share/geophoto.desktop").read_text(encoding="utf-8")
        self.assertIn("Exec=geophoto %F", desktop)
        self.assertIn("MimeType=", desktop)
        self.assertIn("image/jpeg", desktop)
        self.assertIn("image/heic", desktop)
        self.assertIn("DBusActivatable=true", desktop)
        service = (ROOT / "share/app.geophoto.GeoPhoto.service").read_text(encoding="utf-8")
        self.assertIn("Name=app.geophoto.GeoPhoto", service)
        self.assertIn("Exec=geophoto --gapplication-service", service)


class GuiPathTests(unittest.TestCase):
    def test_missing_photo_exits_before_the_window(self):
        code = gui_main(["--web", "/no/such/photo.jpg"])
        self.assertEqual(code, 1)

    def test_uri_list_keeps_file_uris_and_ignores_photo_ids(self):
        text = "file:///tmp/coast.jpg\ncoast.jpg\nridge.jpg\n"
        self.assertEqual(_paths_from_uri_list(text), ["/tmp/coast.jpg"])

    def test_drop_targets_read_files_and_skip_plain_text(self):
        class FakeGdk:
            FileList = "file-list"

        class FakeGio:
            File = "gfile"

        types = _drop_types(FakeGdk, FakeGio)
        self.assertEqual(types, ["file-list", "gfile"])
        self.assertNotIn(str, types)

    def test_launcher_drops_an_appdir_pythonhome(self):
        launcher = ROOT / "geophoto"
        with TemporaryDirectory() as temporary:
            appdir = Path(temporary) / "RapidRAW"
            appdir.mkdir()
            env = os.environ.copy()
            env["APPDIR"] = str(appdir)
            env["PYTHONHOME"] = str(appdir / "usr")
            env["LD_LIBRARY_PATH"] = str(appdir / "usr/lib")
            completed = subprocess.run(
                [str(launcher), "--version"],
                check=False,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("geophoto", completed.stdout)

    def test_relative_photo_uses_the_caller_directory(self):
        self.assertEqual(
            _absolute_paths(["coast.jpg"], "/tmp/trip"),
            ["/tmp/trip/coast.jpg"],
        )
        self.assertEqual(
            _absolute_paths(["/tmp/other/ridge.jpg"], "/tmp/trip"),
            ["/tmp/other/ridge.jpg"],
        )
        self.assertEqual(
            _absolute_paths(["file:///tmp/coast%20one.jpg"], "/tmp/trip"),
            ["/tmp/coast one.jpg"],
        )
