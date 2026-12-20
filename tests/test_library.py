import io
import os
import shutil
import subprocess
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from PIL import Image

from geophoto.library import Library, _make_thumb
from geophoto.metadata import GeoInfo, MetadataError


class LibraryScanTests(unittest.TestCase):
    def test_a_write_during_the_scan_does_not_hide_the_other_photos(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary) / "one"
            folder.mkdir()
            for index in range(45):
                (folder / f"{index:03d}.jpg").write_bytes(b"jpeg")
            later = Path(temporary) / "two"
            later.mkdir()
            (later / "only.jpg").write_bytes(b"jpeg")
            library = Library()
            calls = {"n": 0}

            def fake_read(paths):
                calls["n"] += 1
                if calls["n"] == 1:
                    library.update_info("000.jpg", GeoInfo(lat=9, lon=9, city="Kept"))
                return {str(path): GeoInfo(lat=1, lon=1, city="FromScan") for path in paths}

            with mock.patch("geophoto.library.read_many", side_effect=fake_read):
                library.open_folder(folder)
                self._wait(library)
                snap = {photo["id"]: photo for photo in library.snapshot()["photos"]}
                self.assertEqual(snap["000.jpg"]["city"], "Kept")
                self.assertTrue(snap["044.jpg"]["meta"])
                self.assertEqual(snap["044.jpg"]["city"], "FromScan")
                library.open_folder(later)
                self._wait(library)
                second = library.snapshot()["photos"]
                self.assertEqual(len(second), 1)
                self.assertTrue(second[0]["meta"])
                self.assertEqual(second[0]["city"], "FromScan")

    def test_one_bad_batch_does_not_stop_the_rest_of_the_scan(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            for index in range(45):
                (folder / f"{index:03d}.jpg").write_bytes(b"jpeg")
            library = Library()
            calls = {"n": 0}

            def fake_read(paths):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise MetadataError("batch failed")
                return {str(path): GeoInfo(lat=1, lon=1, city="Later") for path in paths}

            with mock.patch("geophoto.library.read_many", side_effect=fake_read):
                library.open_folder(folder)
                self._wait(library)
            snap = {photo["id"]: photo for photo in library.snapshot()["photos"]}
            self.assertTrue(snap["000.jpg"]["meta"])
            self.assertEqual(snap["000.jpg"]["read_error"], "Could not read metadata.")
            self.assertFalse(snap["000.jpg"]["has_gps"])
            self.assertTrue(snap["044.jpg"]["meta"])
            self.assertEqual(snap["044.jpg"]["city"], "Later")
            self.assertEqual(snap["044.jpg"]["read_error"], "")
            self.assertIsNone(library.snapshot()["error"])

    def test_a_scan_that_never_recovers_keeps_its_error(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / "only.jpg").write_bytes(b"jpeg")
            library = Library()

            def fake_read(paths):
                raise MetadataError("batch failed")

            with mock.patch("geophoto.library.read_many", side_effect=fake_read):
                library.open_folder(folder)
                self._wait(library)
            snap = library.snapshot()
            self.assertEqual(snap["error"], "batch failed")
            self.assertEqual(snap["photos"][0]["read_error"], "Could not read metadata.")

    def _wait(self, library: Library) -> None:
        for _ in range(100):
            if not library.snapshot()["scanning"]:
                return
            time.sleep(0.02)
        self.fail("scan did not finish")


class ThumbnailTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = Path(self.tmp.name) / "cache"
        os.environ["GEOPHOTO_CACHE_DIR"] = str(self.cache)
        self.addCleanup(lambda: os.environ.pop("GEOPHOTO_CACHE_DIR", None))

    def test_jpeg_thumbnail_shows_the_photo(self):
        folder = Path(self.tmp.name) / "jpeg"
        folder.mkdir()
        path = folder / "coast.jpg"
        Image.new("RGB", (80, 60), (30, 140, 200)).save(path, "JPEG", quality=90)
        library = Library()
        library.folder = folder
        thumb = Image.open(io.BytesIO(library.thumbnail("coast.jpg")))
        self.assertGreater(thumb.size[0], 64)
        self.assertGreater(thumb.size[1], 48)
        pixel = thumb.getpixel((thumb.size[0] // 2, thumb.size[1] // 2))
        self.assertGreater(pixel[2], pixel[0])

    def test_heic_thumbnail_shows_the_photo(self):
        if not shutil.which("heif-enc") or not shutil.which("heif-convert"):
            self.skipTest("heif-enc and heif-convert are needed to make and read a HEIC")
        folder = Path(self.tmp.name) / "heic"
        folder.mkdir()
        source = folder / "source.jpg"
        Image.new("RGB", (120, 90), (220, 70, 50)).save(source, "JPEG", quality=90)
        heic = folder / "shore.heic"
        encoded = subprocess.run(
            ["heif-enc", "-q", "80", str(source), "-o", str(heic)],
            capture_output=True,
            timeout=30,
            check=False,
        )
        if encoded.returncode != 0 or not heic.is_file():
            self.skipTest("this libheif build cannot encode a HEIC")
        source.unlink()
        library = Library()
        library.folder = folder
        thumb = Image.open(io.BytesIO(library.thumbnail("shore.heic")))
        self.assertNotEqual(thumb.size, (64, 48))
        pixel = thumb.getpixel((thumb.size[0] // 2, thumb.size[1] // 2))
        self.assertGreater(pixel[0], pixel[2])

    def test_an_unreadable_heic_is_not_cached_as_a_placeholder(self):
        folder = Path(self.tmp.name) / "bad"
        folder.mkdir()
        (folder / "broken.heic").write_bytes(b"not a photo")
        library = Library()
        library.folder = folder
        thumb = Image.open(io.BytesIO(library.thumbnail("broken.heic")))
        self.assertEqual(thumb.size, (64, 48))
        self.assertFalse(library.render_thumbnail("broken.heic")[1])
        self.assertFalse(any(self.cache.glob("*.jpg")))

    def test_a_failed_thumbnail_is_not_decoded_again_immediately(self):
        folder = Path(self.tmp.name) / "retry"
        folder.mkdir()
        (folder / "broken.heic").write_bytes(b"not a photo")
        library = Library()
        library.folder = folder
        clock = {"now": 100.0}
        with mock.patch("geophoto.library.time.monotonic", side_effect=lambda: clock["now"]):
            with mock.patch("geophoto.library._make_thumb", wraps=_make_thumb) as make:
                self.assertFalse(library.render_thumbnail("broken.heic")[1])
                self.assertFalse(library.render_thumbnail("broken.heic")[1])
                self.assertEqual(make.call_count, 1)
                clock["now"] = 121.0
                self.assertFalse(library.render_thumbnail("broken.heic")[1])
                self.assertEqual(make.call_count, 2)
        self.assertFalse(any(self.cache.glob("*.jpg")))
