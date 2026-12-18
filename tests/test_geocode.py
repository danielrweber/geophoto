import json
import unittest
from unittest import mock

from geophoto.geocode import (
    DEDUP_METERS,
    Hit,
    haversine_m,
    lookup,
    merge_osm,
)


def _response(payload):
    class Response:
        def read(self):
            return json.dumps(payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    return Response()


class MergeTests(unittest.TestCase):
    def test_photon_within_100m_keeps_nominatim_point(self):
        nominatim = [Hit(0.0, 0.0, "Nominatim point", "nominatim", "place")]
        # About 55 m east of the equator.
        photon = [Hit(0.0, 0.0005, "Photon point", "photon", "place")]
        self.assertLess(haversine_m(0, 0, 0, 0.0005), DEDUP_METERS)
        merged = merge_osm(nominatim, photon)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].source, "osm+photon")
        self.assertEqual(merged[0].lat, 0.0)
        self.assertEqual(merged[0].lon, 0.0)
        self.assertEqual(merged[0].name, "Nominatim point")

    def test_distant_photon_hit_is_appended_and_list_stops_at_five(self):
        nominatim = [Hit(float(i), 0.0, f"N{i}", "nominatim") for i in range(4)]
        photon = [Hit(50.0, 10.0, "Far", "photon"), Hit(60.0, 10.0, "Farther", "photon")]
        merged = merge_osm(nominatim, photon)
        self.assertEqual([hit.name for hit in merged], ["N0", "N1", "N2", "N3", "Far"])
        self.assertEqual(merged[-1].source, "photon")

    def test_nominatim_order_is_unchanged_when_photon_is_far(self):
        nominatim = [Hit(1, 1, "first", "nominatim"), Hit(2, 2, "second", "nominatim")]
        photon = [Hit(3, 3, "third", "photon")]
        merged = merge_osm(nominatim, photon)
        self.assertEqual([hit.name for hit in merged], ["first", "second", "third"])


class LookupTests(unittest.TestCase):
    def setUp(self):
        self.interval = mock.patch("geophoto.geocode.NOMINATIM_MIN_INTERVAL", 0)
        self.interval.start()

    def tearDown(self):
        self.interval.stop()

    def test_osm_merges_both_providers_in_nominatim_order(self):
        def fake_open(request, timeout=20):
            url = request.full_url
            if "nominatim.openstreetmap.org" in url:
                self.assertIn("geo-cli/1.2", request.headers["User-agent"])
                return _response(
                    [
                        {
                            "lat": "13.800000",
                            "lon": "-88.900000",
                            "display_name": "El Salvador",
                            "class": "boundary",
                            "type": "administrative",
                        }
                    ]
                )
            if "photon.komoot.io" in url:
                return _response(
                    {
                        "features": [
                            {
                                "geometry": {"coordinates": [-88.9004, 13.8001]},
                                "properties": {
                                    "name": "El Salvador",
                                    "country": "El Salvador",
                                    "osm_key": "boundary",
                                    "osm_value": "administrative",
                                },
                            },
                            {
                                "geometry": {"coordinates": [-89.2, 13.7]},
                                "properties": {"name": "San Salvador", "country": "El Salvador"},
                            },
                        ]
                    }
                )
            raise AssertionError(url)

        with mock.patch("geophoto.geocode.urllib.request.urlopen", side_effect=fake_open):
            result = lookup("El Salvador", "osm")
        self.assertEqual(result.provider, "osm")
        self.assertEqual(result.hits[0].source, "osm+photon")
        self.assertEqual(result.hits[0].name, "El Salvador")
        self.assertAlmostEqual(result.hits[0].lon, -88.9)
        self.assertEqual(result.hits[1].source, "photon")
        self.assertIn("San Salvador", result.hits[1].name)

    def test_auto_uses_google_only_when_a_key_is_set(self):
        def fake_open(request, timeout=20):
            url = request.full_url
            self.assertIn("maps.googleapis.com", url)
            self.assertNotIn("nominatim", url)
            return _response(
                {
                    "status": "OK",
                    "results": [
                        {
                            "formatted_address": "El Salvador",
                            "types": ["country", "political"],
                            "geometry": {"location": {"lat": 13.79, "lng": -88.89}},
                        }
                    ],
                }
            )

        with mock.patch.dict("os.environ", {"GOOGLE_MAPS_API_KEY": "test-key"}, clear=False):
            with mock.patch("geophoto.geocode.urllib.request.urlopen", side_effect=fake_open):
                result = lookup("El Salvador", "auto")
        self.assertEqual(result.provider, "google")
        self.assertEqual(result.hits[0].source, "google")
        self.assertEqual(result.hits[0].kind, "country, political")

    def test_google_without_a_key_is_an_error(self):
        with mock.patch.dict("os.environ", {"GOOGLE_MAPS_API_KEY": ""}, clear=False):
            with self.assertRaises(Exception) as caught:
                lookup("El Salvador", "google")
        self.assertIn("GOOGLE_MAPS_API_KEY", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
