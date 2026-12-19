import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from geophoto.library import Library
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
