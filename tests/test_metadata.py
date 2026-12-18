import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from geophoto.metadata import GeoUpdate, classify, read_info, sidecar_path, write_geo
from geophoto.tagging import PhotoRef, commit, plan_writes


def _jpeg(path: Path) -> None:
    Image.new("RGB", (24, 16), (20, 40, 60)).save(path, "JPEG", quality=85)


class MetadataTests(unittest.TestCase):
    def test_jpeg_round_trip_includes_place_names_and_true_north(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "frame.jpg"
            _jpeg(path)
            warning = write_geo(
                path,
                GeoUpdate(
                    lat=-33.868820,
                    lon=151.209290,
                    altitude=-5,
                    write_altitude=True,
                    heading=12.5,
                    write_heading=True,
                    city="Valparaíso",
                    state="Valparaíso",
                    country="Chile",
                    country_code="CL",
                    sublocation="Cerro Alegre",
                ),
            )
            self.assertIsNone(warning)
            info = read_info(path)
            self.assertAlmostEqual(info.lat, -33.868820, places=5)
            self.assertAlmostEqual(info.lon, 151.209290, places=5)
            self.assertAlmostEqual(info.altitude, -5, places=2)
            self.assertAlmostEqual(info.heading, 12.5, places=2)
            self.assertTrue(str(info.heading_ref).upper().startswith("T"))
            self.assertEqual(info.city, "Valparaíso")
            self.assertEqual(info.country, "Chile")
            self.assertEqual(info.country_code, "CL")
            self.assertEqual(info.sublocation, "Cerro Alegre")

    def test_raw_sidecar_does_not_touch_the_raw_bytes(self):
        with TemporaryDirectory() as temporary:
            raw = Path(temporary) / "IMG_0001.DNG"
            raw.write_bytes(b"not a real raw, and it must stay this way")
            before = raw.read_bytes()
            stamp = raw.stat().st_mtime_ns
            write_geo(
                raw,
                GeoUpdate(
                    lat=13.794185,
                    lon=-88.896530,
                    altitude=670,
                    write_altitude=True,
                    city="San Salvador",
                    state="San Salvador",
                    country="El Salvador",
                    country_code="SV",
                    sublocation="Centro",
                ),
            )
            self.assertEqual(raw.read_bytes(), before)
            self.assertEqual(raw.stat().st_mtime_ns, stamp)
            sidecar = sidecar_path(raw)
            self.assertEqual(sidecar.name, "IMG_0001.DNG.xmp")
            info = read_info(raw)
            self.assertAlmostEqual(info.lat, 13.794185, places=5)
            self.assertAlmostEqual(info.lon, -88.896530, places=5)
            self.assertEqual(info.city, "San Salvador")
            self.assertEqual(info.country, "El Salvador")
            self.assertEqual(classify(raw), "raw")

    def test_heic_arguments_do_not_include_iptc(self):
        from geophoto.metadata import _embed_args

        args = _embed_args(
            GeoUpdate(lat=1, lon=2, city="Quito", country="Ecuador"),
            iptc=False,
        )
        self.assertFalse(any(arg.startswith("-IPTC:") for arg in args))
        self.assertTrue(any(arg.startswith("-XMP-photoshop:City=") for arg in args))
        self.assertTrue(any(arg.startswith("-GPSLatitude=") for arg in args))

    def test_clear_heading(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "frame.jpg"
            _jpeg(path)
            write_geo(path, GeoUpdate(lat=10, lon=20, heading=90, write_heading=True))
            write_geo(path, GeoUpdate(clear_heading=True))
            info = read_info(path)
            self.assertIsNone(info.heading)
            self.assertAlmostEqual(info.lat, 10, places=5)


class BackupTests(unittest.TestCase):
    def test_only_the_first_write_is_backed_up(self):
        with TemporaryDirectory() as temporary:
            os.environ["GEOPHOTO_BACKUP_DIR"] = temporary + "/backups"
            try:
                folder = Path(temporary) / "photos"
                folder.mkdir()
                path = folder / "frame.jpg"
                _jpeg(path)
                original = path.read_bytes()
                commit(path, GeoUpdate(lat=1.5, lon=2.5, city="One"))
                backed = list(Path(temporary, "backups").rglob("frame.jpg"))
                self.assertEqual(len(backed), 1)
                self.assertEqual(backed[0].read_bytes(), original)
                commit(path, GeoUpdate(lat=3.5, lon=4.5, city="Two"))
                again = list(Path(temporary, "backups").rglob("frame.jpg"))
                self.assertEqual(len(again), 1)
                self.assertEqual(again[0].read_bytes(), original)
                self.assertEqual(read_info(path).city, "Two")
            finally:
                os.environ.pop("GEOPHOTO_BACKUP_DIR", None)

    def test_new_sidecar_is_not_backed_up_until_it_exists(self):
        with TemporaryDirectory() as temporary:
            os.environ["GEOPHOTO_BACKUP_DIR"] = temporary + "/backups"
            try:
                raw = Path(temporary) / "IMG_0001.DNG"
                raw.write_bytes(b"raw-bytes")
                commit(raw, GeoUpdate(lat=1, lon=2, city="First"))
                self.assertEqual(list(Path(temporary, "backups").rglob("*.xmp")), [])
                commit(raw, GeoUpdate(lat=3, lon=4, city="Second"))
                copies = list(Path(temporary, "backups").rglob("*.xmp"))
                self.assertEqual(len(copies), 1)
                self.assertIn("First", copies[0].read_text(encoding="utf-8", errors="replace"))
            finally:
                os.environ.pop("GEOPHOTO_BACKUP_DIR", None)


class PlanTests(unittest.TestCase):
    def test_ask_writes_nothing_until_the_conflict_is_answered(self):
        fresh = PhotoRef("a.jpg", Path("a.jpg"), type("I", (), {"has_gps": False, "lat": None, "lon": None})())
        # Use real GeoInfo via a tiny stand-in with the attributes plan_writes reads.
        from geophoto.metadata import GeoInfo

        fresh = PhotoRef("a.jpg", Path("a.jpg"), GeoInfo())
        tagged = PhotoRef("b.jpg", Path("b.jpg"), GeoInfo(lat=1, lon=2))
        update = GeoUpdate(lat=10, lon=20)
        asked = plan_writes([fresh, tagged], update, "ask")
        self.assertEqual(asked.ready, [])
        self.assertEqual([photo.id for photo in asked.confirm], ["b.jpg"])
        skipped = plan_writes([fresh, tagged], update, "skip")
        self.assertEqual([photo.id for photo in skipped.ready], ["a.jpg"])
        forced = plan_writes([fresh, tagged], update, "overwrite")
        self.assertEqual([photo.id for photo in forced.ready], ["a.jpg", "b.jpg"])

    def test_same_coordinates_are_not_a_conflict(self):
        from geophoto.metadata import GeoInfo

        tagged = PhotoRef("b.jpg", Path("b.jpg"), GeoInfo(lat=10, lon=20))
        asked = plan_writes([tagged], GeoUpdate(lat=10, lon=20, city="Same"), "ask")
        self.assertEqual(len(asked.ready), 1)
        self.assertEqual(asked.confirm, [])


if __name__ == "__main__":
    unittest.main()
