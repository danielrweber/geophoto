import http.client
import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from PIL import Image

from geophoto.geocode import Hit, LookupResult
from geophoto.metadata import MetadataError, read_info
from geophoto.reverse_geo import clear_lookup_cache
from geophoto.server import serve
from geophoto.tagging import commit


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["GEOPHOTO_CONFIG_DIR"] = str(Path(self.tmp.name) / "config")
        os.environ["GEOPHOTO_BACKUP_DIR"] = str(Path(self.tmp.name) / "backups")
        os.environ["GEOPHOTO_CACHE_DIR"] = str(Path(self.tmp.name) / "cache")
        clear_lookup_cache()
        self.httpd, self.url = serve()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        page = urllib.request.urlopen(self.url, timeout=5).read().decode()
        marker = 'name="geophoto-token" content="'
        start = page.index(marker) + len(marker)
        self.token = page[start : page.index('"', start)]

    def _wait_until_idle(self):
        for _ in range(100):
            status, payload = self.request("/api/photos")
            if status == 200 and not payload.get("scanning"):
                return
            time.sleep(0.02)
        self.fail("scan did not finish")

    def tearDown(self):
        for key in ("GEOPHOTO_CONFIG_DIR", "GEOPHOTO_BACKUP_DIR", "GEOPHOTO_CACHE_DIR"):
            os.environ.pop(key, None)

    def request(self, path, body=None, token=True):
        data = None if body is None else json.dumps(body).encode()
        headers = {}
        if token:
            headers["X-GeoPhoto-Token"] = self.token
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

    def test_drop_writes_jpeg_and_asks_before_a_second_overwrite(self):
        folder = Path(self.tmp.name) / "photos"
        folder.mkdir()
        path = folder / "frame.jpg"
        Image.new("RGB", (32, 20), (8, 16, 24)).save(path, "JPEG", quality=85)
        before = path.read_bytes()
        status, opened = self.request("/api/open", {"path": str(folder)})
        self.assertEqual(status, 200, opened)

        with mock.patch("geophoto.server.lookup", return_value=LookupResult([Hit(1, 2, "Nowhere", "nominatim")], "osm", "auto")):
            status, found = self.request("/api/geocode", {"query": "Nowhere"})
        self.assertEqual(status, 200)
        self.assertEqual(found["hits"][0]["name"], "Nowhere")
        self.assertEqual(path.read_bytes(), before)

        status, wrote = self.request(
            "/api/write",
            {
                "ids": ["frame.jpg"],
                "lat": -33.86882,
                "lon": 151.20929,
                "altitude": 35,
                "heading": 90,
                "city": "Sydney",
                "state": "New South Wales",
                "country": "Australia",
                "country_code": "AU",
                "sublocation": "Harbour",
                "overwrite": "ask",
            },
        )
        self.assertEqual(status, 200, wrote)
        self.assertIn("Immich was not refreshed.", wrote["message"])
        info = read_info(path)
        self.assertAlmostEqual(info.lat, -33.86882, places=5)
        self.assertAlmostEqual(info.lon, 151.20929, places=5)
        self.assertEqual(info.city, "Sydney")
        self.assertAlmostEqual(info.heading, 90, places=2)
        self.assertTrue(str(info.heading_ref).upper().startswith("T"))

        status, confirm = self.request(
            "/api/write",
            {"ids": ["frame.jpg"], "lat": 48.85826, "lon": 2.294501, "overwrite": "ask"},
        )
        self.assertEqual(status, 409)
        self.assertTrue(confirm["need_confirm"])
        self.assertAlmostEqual(read_info(path).lat, -33.86882, places=5)

        status, skipped = self.request(
            "/api/write",
            {"ids": ["frame.jpg"], "lat": 48.85826, "lon": 2.294501, "overwrite": "skip"},
        )
        self.assertEqual(status, 200, skipped)
        self.assertEqual(skipped["written"], [])
        self.assertAlmostEqual(read_info(path).lat, -33.86882, places=5)

        status, forced = self.request(
            "/api/write",
            {"ids": ["frame.jpg"], "lat": 48.85826, "lon": 2.294501, "city": "Paris", "overwrite": "overwrite"},
        )
        self.assertEqual(status, 200, forced)
        self.assertEqual(forced["written"], ["frame.jpg"])
        self.assertAlmostEqual(read_info(path).lat, 48.85826, places=5)
        self.assertEqual(read_info(path).city, "Paris")
        self.assertEqual(len(list(Path(self.tmp.name, "backups").rglob("frame.jpg"))), 1)

    def test_settings_do_not_echo_the_api_key(self):
        status, saved = self.request(
            "/api/settings",
            {"immich_url": "http://immich.local:2283", "immich_api_key": "secret-key"},
        )
        self.assertEqual(status, 200)
        self.assertNotIn("secret-key", json.dumps(saved))
        self.assertTrue(saved["has_api_key"])
        status, read = self.request("/api/settings")
        self.assertEqual(status, 200)
        self.assertNotIn("immich_api_key", read)
        self.assertTrue(read["immich_configured"])
        self.assertEqual(read["map_style"], "theme")
        status, styled = self.request("/api/settings", {"map_style": "terrain"})
        self.assertEqual(status, 200)
        self.assertEqual(styled["map_style"], "terrain")
        status, again = self.request("/api/settings")
        self.assertEqual(again["map_style"], "terrain")
        self.assertTrue(again["has_api_key"])

    def test_path_escape_is_rejected(self):
        folder = Path(self.tmp.name) / "photos"
        folder.mkdir()
        self.request("/api/open", {"path": str(folder)})
        status, payload = self.request("/api/write", {"ids": ["../secret.jpg"], "lat": 1, "lon": 2})
        self.assertEqual(status, 400)
        self.assertIn("outside", payload["error"])

    def test_missing_token_is_rejected(self):
        status, payload = self.request("/api/photos", token=False)
        self.assertEqual(status, 401)
        self.assertIn("error", payload)

    def test_foreign_host_does_not_receive_the_page(self):
        parsed = urllib.parse.urlparse(self.url)
        connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
        connection.request("GET", "/", headers={"Host": "evil.example"})
        response = connection.getresponse()
        body = response.read()
        connection.close()
        self.assertEqual(response.status, 403)
        self.assertNotIn(self.token.encode(), body)

    def test_unreadable_metadata_is_not_treated_as_missing_gps(self):
        folder = Path(self.tmp.name) / "unread"
        folder.mkdir()
        path = folder / "frame.jpg"
        Image.new("RGB", (16, 12), (1, 2, 3)).save(path, "JPEG", quality=85)
        self.request("/api/open", {"path": str(folder)})
        self.request("/api/write", {"ids": ["frame.jpg"], "lat": 10, "lon": 20, "city": "Kept", "overwrite": "ask"})
        before = path.read_bytes()
        with mock.patch("geophoto.server.read_many", return_value={}):
            status, payload = self.request(
                "/api/write",
                {"ids": ["frame.jpg"], "lat": 1, "lon": 2, "overwrite": "overwrite"},
            )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["written"], [])
        self.assertIn("Could not read", payload["failed"][0]["error"])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(read_info(path).city, "Kept")

    def test_backup_failure_does_not_abort_the_rest(self):
        from geophoto.backup import BackupError

        folder = Path(self.tmp.name) / "batch"
        folder.mkdir()
        for name in ("a.jpg", "b.jpg"):
            Image.new("RGB", (12, 8), (4, 5, 6)).save(folder / name, "JPEG", quality=85)
        self.request("/api/open", {"path": str(folder)})

        def fail_second(path):
            if path.name == "b.jpg":
                raise BackupError("disk full")
            return None

        with mock.patch("geophoto.tagging.backup_once", side_effect=fail_second):
            status, payload = self.request(
                "/api/write",
                {"ids": ["a.jpg", "b.jpg"], "lat": 5, "lon": 6, "city": "Batch", "overwrite": "ask"},
            )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["written"], ["a.jpg"])
        self.assertEqual(payload["failed"][0]["id"], "b.jpg")
        self.assertIn("disk full", payload["failed"][0]["error"])
        self.assertEqual(read_info(folder / "a.jpg").city, "Batch")
        self.assertEqual(read_info(folder / "b.jpg").city, "")

    def test_empty_apply_is_not_reported_as_a_write(self):
        folder = Path(self.tmp.name) / "empty-apply"
        folder.mkdir()
        path = folder / "frame.jpg"
        Image.new("RGB", (12, 8), (4, 5, 6)).save(path, "JPEG", quality=85)
        self.request("/api/open", {"path": str(folder)})
        status, payload = self.request("/api/write", {"ids": ["frame.jpg"], "overwrite": "ask"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["written"], [])
        self.assertIn("Nothing written.", payload["message"])
        self.assertNotIn("Immich", payload["message"])

    def test_a_failed_reread_does_not_hide_a_successful_write(self):
        folder = Path(self.tmp.name) / "reread"
        folder.mkdir()
        path = folder / "frame.jpg"
        Image.new("RGB", (12, 8), (4, 5, 6)).save(path, "JPEG", quality=85)
        self.request("/api/open", {"path": str(folder)})
        real = read_info
        calls = {"n": 0}

        def flaky(paths):
            calls["n"] += 1
            if calls["n"] > 1:
                raise MetadataError("reread failed")
            from geophoto.metadata import read_many as real_read

            return real_read(paths)

        with mock.patch("geophoto.server.read_many", side_effect=flaky):
            status, payload = self.request(
                "/api/write",
                {"ids": ["frame.jpg"], "lat": 8, "lon": 9, "city": "Saved", "overwrite": "ask"},
            )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["written"], ["frame.jpg"])
        self.assertIn("could not reread", payload["message"])
        self.assertEqual(real(path).city, "Saved")
        self._wait_until_idle()
        listed = {photo["id"]: photo for photo in self.request("/api/photos")[1]["photos"]}
        self.assertEqual(listed["frame.jpg"]["city"], "Saved")
        self.assertTrue(listed["frame.jpg"]["has_gps"])
        self.assertEqual(listed["frame.jpg"]["read_error"], "")

    def test_a_reread_that_omits_a_file_still_updates_the_library(self):
        folder = Path(self.tmp.name) / "omitted"
        folder.mkdir()
        path = folder / "frame.jpg"
        Image.new("RGB", (12, 8), (4, 5, 6)).save(path, "JPEG", quality=85)
        self.request("/api/open", {"path": str(folder)})
        self._wait_until_idle()
        calls = {"n": 0}

        def omit_reread(paths):
            calls["n"] += 1
            if calls["n"] > 1:
                return {}
            from geophoto.metadata import read_many as real_read

            return real_read(paths)

        real_commit = commit

        def warned(path, update):
            changed, warning = real_commit(path, update)
            return changed, "This HEIC needs a newer ExifTool."

        with mock.patch("geophoto.server.read_many", side_effect=omit_reread):
            with mock.patch("geophoto.server.commit", side_effect=warned):
                status, payload = self.request(
                    "/api/write",
                    {
                        "ids": ["frame.jpg"],
                        "lat": 8,
                        "lon": 9,
                        "city": "Saved",
                        "country_code": "sv",
                        "overwrite": "ask",
                    },
                )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["written"], ["frame.jpg"])
        self.assertIn("This HEIC needs a newer ExifTool.", payload["message"])
        self.assertIn("could not reread frame.jpg", payload["message"])
        listed = {photo["id"]: photo for photo in self.request("/api/photos")[1]["photos"]}
        self.assertEqual(listed["frame.jpg"]["city"], "Saved")
        self.assertEqual(listed["frame.jpg"]["country_code"], "SV")
        self.assertAlmostEqual(listed["frame.jpg"]["lat"], 8)
        self.assertEqual(listed["frame.jpg"]["read_error"], "")

    def test_refresh_places_updates_locality_without_moving_gps(self):
        from geophoto.metadata import GeoUpdate, write_geo
        from geophoto.reverse_geo import Place

        folder = Path(self.tmp.name) / "refresh"
        folder.mkdir()
        tagged = folder / "tagged.jpg"
        plain = folder / "plain.jpg"
        Image.new("RGB", (20, 14), (3, 6, 9)).save(tagged, "JPEG", quality=85)
        Image.new("RGB", (20, 14), (9, 6, 3)).save(plain, "JPEG", quality=85)
        write_geo(
            tagged,
            GeoUpdate(
                lat=13.794185,
                lon=-88.89653,
                city="Old",
                state="Old",
                country="Old",
                country_code="XX",
                sublocation="Kept spot",
            ),
        )
        self.request("/api/open", {"path": str(folder)})
        self._wait_until_idle()

        place = Place(
            lat=13.794185,
            lon=-88.89653,
            city="Ilobasco",
            state="Cabañas",
            country="El Salvador",
            country_code="SV",
            sublocation="",
        )
        with mock.patch("geophoto.server.reverse_place", return_value=place) as lookup_place:
            status, payload = self.request("/api/refresh-places", {"ids": ["tagged.jpg", "plain.jpg"]})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["written"], ["tagged.jpg"])
        self.assertEqual(payload["skipped"], ["plain.jpg"])
        lookup_place.assert_called_once()
        info = read_info(tagged)
        self.assertAlmostEqual(info.lat, 13.794185, places=5)
        self.assertAlmostEqual(info.lon, -88.89653, places=5)
        self.assertEqual(info.city, "Ilobasco")
        self.assertEqual(info.state, "Cabañas")
        self.assertEqual(info.country, "El Salvador")
        self.assertEqual(info.country_code, "SV")
        self.assertEqual(info.sublocation, "Kept spot")
        self.assertFalse(read_info(plain).has_gps)

        status, confirm = self.request(
            "/api/write",
            {"ids": ["tagged.jpg"], "lat": 1, "lon": 2, "overwrite": "ask"},
        )
        self.assertEqual(status, 409)
        self.assertTrue(confirm["need_confirm"])
        self.assertAlmostEqual(read_info(tagged).lat, 13.794185, places=5)

    def test_reverse_selection_looks_up_mixed_coordinates_without_writing(self):
        from geophoto.metadata import GeoUpdate, write_geo
        from geophoto.reverse_geo import Place

        folder = Path(self.tmp.name) / "mixed"
        folder.mkdir()
        denver = folder / "denver.jpg"
        denver_copy = folder / "denver-copy.jpg"
        phoenix = folder / "phoenix.jpg"
        plain = folder / "plain.jpg"
        for path, color in (
            (denver, (10, 20, 30)),
            (denver_copy, (11, 21, 31)),
            (phoenix, (30, 20, 10)),
            (plain, (4, 5, 6)),
        ):
            Image.new("RGB", (20, 14), color).save(path, "JPEG", quality=85)
        write_geo(denver, GeoUpdate(lat=39.7392, lon=-104.9903, city="Old Denver"))
        write_geo(denver_copy, GeoUpdate(lat=39.7392, lon=-104.9903, city="Old Copy"))
        write_geo(phoenix, GeoUpdate(lat=-77.956086, lon=166.757097, city="Old Phoenix"))
        before = {path.name: path.read_bytes() for path in (denver, denver_copy, phoenix, plain)}
        self.request("/api/open", {"path": str(folder)})
        self._wait_until_idle()

        def fake_lookup(lat, lon):
            if abs(lat - 39.7392) < 1e-4:
                return Place(
                    lat=lat,
                    lon=lon,
                    altitude=1609.0,
                    city="Denver",
                    state="Colorado",
                    country="United States",
                    country_code="US",
                    sublocation="Civic Center",
                )
            return Place(
                lat=lat,
                lon=lon,
                altitude=9.0,
                city="Phoenix Airfield",
                state="",
                country="Antarctica",
                country_code="AQ",
                sublocation="",
            )

        with mock.patch("geophoto.reverse_geo.reverse_lookup", side_effect=fake_lookup) as lookup_one, mock.patch(
            "geophoto.reverse_geo.fetch_json", return_value={"elevation": [1609.0, 9.0]}
        ):
            status, payload = self.request(
                "/api/reverse-selection",
                {"ids": ["denver.jpg", "denver-copy.jpg", "phoenix.jpg", "plain.jpg"]},
            )
        self.assertEqual(status, 200, payload)
        self.assertEqual(lookup_one.call_count, 2)
        self.assertEqual(payload["skipped"], ["plain.jpg"])
        self.assertEqual(payload["places"]["denver.jpg"]["city"], "Denver")
        self.assertEqual(payload["places"]["denver-copy.jpg"]["city"], "Denver")
        self.assertEqual(payload["places"]["denver.jpg"]["state"], "Colorado")
        self.assertEqual(payload["places"]["denver.jpg"]["country_code"], "US")
        self.assertEqual(payload["places"]["denver.jpg"]["sublocation"], "Civic Center")
        self.assertEqual(payload["places"]["denver.jpg"]["altitude"], 1609.0)
        self.assertEqual(payload["places"]["phoenix.jpg"]["city"], "Phoenix Airfield")
        self.assertEqual(payload["places"]["phoenix.jpg"]["country"], "Antarctica")
        self.assertEqual(payload["places"]["phoenix.jpg"]["country_code"], "AQ")
        self.assertEqual(payload["places"]["phoenix.jpg"]["altitude"], 9.0)
        self.assertNotIn("plain.jpg", payload["places"])
        self.assertIn("Skipped 1 photo with no coordinates.", payload["message"])
        self.assertIn("Apply writes them.", payload["message"])
        for path in (denver, denver_copy, phoenix, plain):
            self.assertEqual(path.read_bytes(), before[path.name])
        self.assertEqual(read_info(denver).city, "Old Denver")
        self.assertEqual(read_info(phoenix).city, "Old Phoenix")
        self.assertFalse(read_info(plain).has_gps)

        status, wrote = self.request(
            "/api/write",
            {
                "items": [
                    {
                        "id": "denver.jpg",
                        "altitude": 1609,
                        "city": "Denver",
                        "state": "Colorado",
                        "country": "United States",
                        "country_code": "US",
                        "sublocation": "Civic Center",
                    },
                    {
                        "id": "phoenix.jpg",
                        "altitude": 9,
                        "city": "Phoenix Airfield",
                        "state": "",
                        "country": "Antarctica",
                        "country_code": "AQ",
                        "sublocation": "",
                    },
                ]
            },
        )
        self.assertEqual(status, 200, wrote)
        self.assertEqual(sorted(wrote["written"]), ["denver.jpg", "phoenix.jpg"])
        denver_info = read_info(denver)
        phoenix_info = read_info(phoenix)
        self.assertAlmostEqual(denver_info.lat, 39.7392, places=5)
        self.assertAlmostEqual(phoenix_info.lat, -77.956086, places=5)
        self.assertEqual(denver_info.city, "Denver")
        self.assertEqual(denver_info.state, "Colorado")
        self.assertEqual(denver_info.country_code, "US")
        self.assertEqual(denver_info.sublocation, "Civic Center")
        self.assertAlmostEqual(denver_info.altitude, 1609, places=1)
        self.assertEqual(phoenix_info.city, "Phoenix Airfield")
        self.assertEqual(phoenix_info.country, "Antarctica")
        self.assertEqual(phoenix_info.country_code, "AQ")
        self.assertAlmostEqual(phoenix_info.altitude, 9, places=1)
        self.assertEqual(read_info(denver_copy).city, "Old Copy")
        self.assertFalse(read_info(plain).has_gps)

    def test_placeholder_thumbnails_are_not_browser_cached(self):
        folder = Path(self.tmp.name) / "broken"
        folder.mkdir()
        (folder / "broken.heic").write_bytes(b"not a photo")
        Image.new("RGB", (24, 16), (9, 8, 7)).save(folder / "ok.jpg", "JPEG", quality=85)
        status, opened = self.request("/api/open", {"path": str(folder)})
        self.assertEqual(status, 200, opened)
        self._wait_until_idle()

        def headers_for(photo_id):
            query = urllib.parse.urlencode({"id": photo_id, "token": self.token})
            req = urllib.request.Request(self.url.rstrip("/") + "/api/thumb?" + query)
            with urllib.request.urlopen(req, timeout=20) as response:
                response.read()
                return response.headers.get("Cache-Control")

        self.assertEqual(headers_for("ok.jpg"), "private, max-age=86400")
        self.assertEqual(headers_for("broken.heic"), "no-store")


if __name__ == "__main__":
    unittest.main()
