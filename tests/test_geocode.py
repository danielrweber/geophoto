import json
import threading
import time
import unittest
import urllib.parse
from unittest import mock

from geophoto.geocode import (
    DEDUP_METERS,
    GeocodeError,
    Hit,
    haversine_m,
    lookup,
    merge_osm,
    nominatim_get,
)
from geophoto.reverse_geo import (
    Place,
    clear_lookup_cache,
    reverse_lookup,
    reverse_lookups,
    reverse_place,
)


def _elevation_lats(url):
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    raw = (query.get("latitude") or [""])[0]
    return [part for part in raw.split(",") if part]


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
        clear_lookup_cache()

    def tearDown(self):
        self.interval.stop()
        clear_lookup_cache()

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

    def test_reverse_place_reads_city_state_country_code_and_sublocation(self):
        payload = {
            "display_name": "Historic Center, San Salvador, El Salvador",
            "address": {
                "city": "San Salvador",
                "state": "San Salvador",
                "country": "El Salvador",
                "country_code": "sv",
                "suburb": "Centro",
            },
        }
        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=payload):
            place = reverse_place(13.6989, -89.1914)
        self.assertEqual(place.city, "San Salvador")
        self.assertEqual(place.state, "San Salvador")
        self.assertEqual(place.country, "El Salvador")
        self.assertEqual(place.country_code, "SV")
        self.assertEqual(place.sublocation, "Centro")
        self.assertIsNone(place.reverse_error)

    def test_reverse_lookups_reuse_a_shared_coordinate(self):
        denver = Place(lat=39.7392, lon=-104.9903, city="Denver", altitude=1609.0)
        phoenix = Place(lat=-77.956086, lon=166.757097, city="Phoenix Airfield", altitude=9.0)

        def fake_lookup(lat, lon):
            if abs(lat - 39.7392) < 1e-6:
                return denver
            return phoenix

        with mock.patch("geophoto.reverse_geo.reverse_lookup", side_effect=fake_lookup) as lookup_one, mock.patch(
            "geophoto.reverse_geo.fetch_json", return_value={"elevation": [1609.0, 9.0]}
        ):
            found = reverse_lookups(
                [
                    (39.7392, -104.9903),
                    (39.7392004, -104.9903002),
                    (-77.956086, 166.757097),
                ]
            )
        self.assertEqual(lookup_one.call_count, 2)
        self.assertEqual(found[(39.7392, -104.9903)].city, "Denver")
        self.assertEqual(found[(-77.956086, 166.757097)].city, "Phoenix Airfield")

    def test_reverse_lookups_reuse_one_lookup_for_five_photos_on_one_pin(self):
        calls = []

        def fake_lookup(lat, lon):
            calls.append((lat, lon))
            return Place(lat=lat, lon=lon, city="Denver", altitude=1609.0)

        pins = [(39.7392, -104.9903)] * 5
        with mock.patch("geophoto.reverse_geo.reverse_lookup", side_effect=fake_lookup):
            found = reverse_lookups(pins)
        self.assertEqual(len(calls), 1)
        self.assertEqual(found[(39.7392, -104.9903)].city, "Denver")
        self.assertEqual(len(found), 1)

    def test_reverse_lookup_reuses_a_cached_coordinate(self):
        nominatim = {
            "display_name": "Denver, Colorado, United States",
            "address": {
                "city": "Denver",
                "state": "Colorado",
                "country": "United States",
                "country_code": "us",
            },
        }
        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=nominatim) as nominatim_get_mock, mock.patch(
            "geophoto.reverse_geo.fetch_json", return_value={"elevation": [1609.0]}
        ) as fetch:
            first = reverse_lookup(39.7392, -104.9903)
            second = reverse_lookup(39.7392, -104.9903)
            mixed = reverse_lookups([(39.7392, -104.9903), (39.7392004, -104.9903002)])
        self.assertEqual(first.city, "Denver")
        self.assertEqual(second.city, "Denver")
        self.assertEqual(second.altitude, 1609.0)
        self.assertEqual(mixed[(39.7392, -104.9903)].city, "Denver")
        self.assertEqual(nominatim_get_mock.call_count, 1)
        elevation_calls = [call for call in fetch.call_args_list if "elevation" in call[0][0]]
        self.assertEqual(len(elevation_calls), 1)

    def test_reverse_lookups_batch_elevation_for_distinct_pins(self):
        nominatim = {
            "display_name": "Denver, Colorado",
            "address": {
                "city": "Denver",
                "state": "Colorado",
                "country": "United States",
                "country_code": "us",
            },
        }
        elevation_urls = []

        def fake_fetch(url, headers=None):
            if "elevation" in url:
                elevation_urls.append(url)
                lats = _elevation_lats(url)
                return {"elevation": [1609.0] * len(lats)}
            return {"country": "United States", "country_code": "US"}

        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=nominatim), mock.patch(
            "geophoto.reverse_geo.fetch_json", side_effect=fake_fetch
        ):
            found = reverse_lookups([(39.7392, -104.9903), (39.7500, -104.9903)])
        self.assertEqual(found[(39.7392, -104.9903)].altitude, 1609.0)
        self.assertEqual(found[(39.7500, -104.9903)].altitude, 1609.0)
        self.assertEqual(len(elevation_urls), 1)
        self.assertEqual(len(_elevation_lats(elevation_urls[0])), 2)

    def test_reverse_lookups_split_elevation_after_one_hundred_pins(self):
        nominatim = {
            "display_name": "Denver, Colorado",
            "address": {
                "city": "Denver",
                "state": "Colorado",
                "country": "United States",
                "country_code": "us",
            },
        }
        elevation_urls = []

        def fake_fetch(url, headers=None):
            if "elevation" in url:
                elevation_urls.append(url)
                lats = _elevation_lats(url)
                self.assertLessEqual(len(lats), 100)
                return {"elevation": [1600.0 + index for index in range(len(lats))]}
            return {"country": "United States", "country_code": "US"}

        pins = [(39.7000 + index * 0.001, -104.9903) for index in range(101)]
        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=nominatim), mock.patch(
            "geophoto.reverse_geo.fetch_json", side_effect=fake_fetch
        ):
            found = reverse_lookups(pins)
        self.assertEqual(len(found), 101)
        self.assertEqual(len(elevation_urls), 2)
        self.assertEqual(len(_elevation_lats(elevation_urls[0])), 100)
        self.assertEqual(len(_elevation_lats(elevation_urls[1])), 1)
        self.assertTrue(all(place.altitude is not None for place in found.values()))
        self.assertTrue(all(place.elevation_error is None for place in found.values()))

    def test_concurrent_reverse_lookup_keeps_elevation_during_mixed_fill(self):
        nominatim = {
            "display_name": "Denver, Colorado, United States",
            "address": {
                "city": "Denver",
                "state": "Colorado",
                "country": "United States",
                "country_code": "us",
            },
        }
        started = threading.Event()
        release = threading.Event()

        def fake_nominatim(endpoint, params):
            started.set()
            release.wait(2)
            return nominatim

        def fake_fetch(url, headers=None):
            if "elevation" in url:
                lats = _elevation_lats(url)
                return {"elevation": [1609.0] * max(1, len(lats))}
            return {"country": "United States", "country_code": "US"}

        mixed_result = {}
        single_result = {}

        def run_mixed():
            mixed_result["found"] = reverse_lookups([(39.7392, -104.9903), (39.7500, -104.9903)])

        def run_single():
            single_result["place"] = reverse_lookup(39.7392, -104.9903)

        with mock.patch("geophoto.reverse_geo.nominatim_get", side_effect=fake_nominatim), mock.patch(
            "geophoto.reverse_geo.fetch_json", side_effect=fake_fetch
        ):
            mixed_worker = threading.Thread(target=run_mixed)
            mixed_worker.start()
            self.assertTrue(started.wait(2))
            single_worker = threading.Thread(target=run_single)
            single_worker.start()
            release.set()
            single_worker.join(2)
            mixed_worker.join(2)
        single = single_result["place"]
        found = mixed_result["found"]
        self.assertEqual(single.altitude, 1609.0)
        self.assertIsNone(single.elevation_error)
        self.assertEqual(found[(39.7392, -104.9903)].altitude, 1609.0)
        self.assertEqual(found[(39.7500, -104.9903)].altitude, 1609.0)
        self.assertIsNone(found[(39.7392, -104.9903)].elevation_error)
        self.assertIsNone(found[(39.7500, -104.9903)].elevation_error)

    def test_reverse_lookups_keep_the_other_pins_when_elevation_is_missing(self):
        nominatim = {
            "display_name": "Denver, Colorado",
            "address": {
                "city": "Denver",
                "state": "Colorado",
                "country": "United States",
                "country_code": "us",
            },
        }

        def fake_fetch(url, headers=None):
            if "elevation" in url:
                values = []
                for lat in _elevation_lats(url):
                    values.append(None if lat.startswith("-77.956086") else 1609.0)
                return {"elevation": values}
            return {"country": "United States", "country_code": "US"}

        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=nominatim), mock.patch(
            "geophoto.reverse_geo.fetch_json", side_effect=fake_fetch
        ):
            found = reverse_lookups([(39.7392, -104.9903), (-77.956086, 166.757097)])
        denver = found[(39.7392, -104.9903)]
        uncovered = found[(-77.956086, 166.757097)]
        self.assertEqual(denver.city, "Denver")
        self.assertEqual(denver.altitude, 1609.0)
        self.assertIsNone(denver.elevation_error)
        self.assertEqual(uncovered.city, "Denver")
        self.assertIsNone(uncovered.altitude)
        self.assertIsNotNone(uncovered.elevation_error)

    def test_reverse_lookups_records_one_failed_pin_and_keeps_the_rest(self):
        def fake_lookup(lat, lon):
            if lat < 0:
                raise RuntimeError("lookup broke")
            return Place(lat=lat, lon=lon, city="Denver", altitude=1609.0)

        with mock.patch("geophoto.reverse_geo.reverse_lookup", side_effect=fake_lookup), mock.patch(
            "geophoto.reverse_geo.fetch_json", return_value={"elevation": [1609.0, 9.0]}
        ):
            found = reverse_lookups([(39.7392, -104.9903), (-77.956086, 166.757097)])
        self.assertEqual(found[(39.7392, -104.9903)].city, "Denver")
        self.assertEqual(found[(-77.956086, 166.757097)].reverse_error, "lookup broke")

    def test_reverse_lookup_fills_elevation_with_the_place(self):
        nominatim = {
            "display_name": "Santa Tecla, El Salvador",
            "address": {
                "city": "Santa Tecla",
                "state": "La Libertad",
                "country": "El Salvador",
                "country_code": "sv",
            },
        }
        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=nominatim), mock.patch(
            "geophoto.reverse_geo.fetch_json", return_value={"elevation": [1385.0]}
        ):
            place = reverse_lookup(13.714371, -89.285889)
        self.assertEqual(place.altitude, 1385.0)
        self.assertIsNone(place.elevation_error)
        self.assertEqual(place.city, "Santa Tecla")
        self.assertEqual(place.country_code, "SV")

    def test_reverse_place_leaves_elevation_alone(self):
        payload = {
            "display_name": "Santa Tecla, El Salvador",
            "address": {"city": "Santa Tecla", "country": "El Salvador", "country_code": "sv"},
        }
        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=payload), mock.patch(
            "geophoto.reverse_geo.fetch_json"
        ) as fetch:
            place = reverse_place(13.73, -89.29)
        fetch.assert_not_called()
        self.assertIsNone(place.altitude)
        self.assertEqual(place.city, "Santa Tecla")

    def test_reverse_place_uses_town_when_city_is_missing(self):
        payload = {
            "display_name": "Ilobasco, Cabañas, El Salvador",
            "address": {
                "town": "Ilobasco",
                "state": "Cabañas",
                "country": "El Salvador",
                "country_code": "sv",
            },
        }
        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=payload):
            place = reverse_place(13.794185, -88.89653)
        self.assertEqual(place.city, "Ilobasco")
        self.assertEqual(place.state, "Cabañas")
        self.assertEqual(place.country, "El Salvador")
        self.assertEqual(place.country_code, "SV")
        self.assertEqual(place.sublocation, "")

    def test_reverse_place_uses_named_feature_when_city_is_missing(self):
        payload = {
            "display_name": "Phoenix Airfield, Phoenix Sea Ice Shortcut",
            "name": "Phoenix Airfield",
            "address": {"aeroway": "Phoenix Airfield", "road": "Phoenix Sea Ice Shortcut"},
        }
        country = {"country": "Antarctica", "country_code": "AQ"}
        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=payload), mock.patch(
            "geophoto.reverse_geo.fetch_json", return_value=country
        ) as fetch:
            place = reverse_place(-77.956086, 166.757097)
        fetch.assert_called_once()
        self.assertIn("geocoding.sh", fetch.call_args[0][0])
        self.assertEqual(place.city, "Phoenix Airfield")
        self.assertEqual(place.state, "")
        self.assertEqual(place.country, "Antarctica")
        self.assertEqual(place.country_code, "AQ")
        self.assertEqual(place.sublocation, "")
        self.assertIsNone(place.reverse_error)

    def test_reverse_place_uses_aeroway_when_name_is_missing(self):
        payload = {
            "display_name": "Phoenix Airfield, Phoenix Sea Ice Shortcut",
            "address": {"aeroway": "Phoenix Airfield", "road": "Phoenix Sea Ice Shortcut"},
        }
        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=payload), mock.patch(
            "geophoto.reverse_geo.fetch_json",
            return_value={"country": "Antarctica", "country_code": "aq"},
        ):
            place = reverse_place(-77.956086, 166.757097)
        self.assertEqual(place.city, "Phoenix Airfield")
        self.assertEqual(place.country, "Antarctica")
        self.assertEqual(place.country_code, "AQ")

    def test_reverse_place_does_not_repeat_the_named_feature_as_sublocation(self):
        payload = {
            "display_name": "Civic Center, Example",
            "name": "Civic Center",
            "address": {"locality": "Civic Center", "country": "United States", "country_code": "us"},
        }
        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=payload):
            place = reverse_place(39.7392, -104.9903)
        self.assertEqual(place.city, "Civic Center")
        self.assertEqual(place.sublocation, "")
        self.assertEqual(place.country, "United States")

    def test_reverse_place_keeps_nominatim_country_and_skips_the_fallback(self):
        payload = {
            "display_name": "City and County Building Plaza, Civic Center, Denver, Colorado, United States",
            "address": {
                "city": "Denver",
                "state": "Colorado",
                "country": "United States",
                "country_code": "us",
                "suburb": "Civic Center",
            },
        }
        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=payload), mock.patch(
            "geophoto.reverse_geo.fetch_json"
        ) as fetch:
            place = reverse_place(39.7392, -104.9903)
        fetch.assert_not_called()
        self.assertEqual(place.city, "Denver")
        self.assertEqual(place.state, "Colorado")
        self.assertEqual(place.country, "United States")
        self.assertEqual(place.country_code, "US")
        self.assertEqual(place.sublocation, "Civic Center")

    def test_reverse_place_leaves_country_empty_when_the_fallback_fails(self):
        payload = {
            "display_name": "Phoenix Airfield, Phoenix Sea Ice Shortcut",
            "name": "Phoenix Airfield",
            "address": {"aeroway": "Phoenix Airfield"},
        }
        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=payload), mock.patch(
            "geophoto.reverse_geo.fetch_json", side_effect=GeocodeError("offline")
        ):
            place = reverse_place(-77.956086, 166.757097)
        self.assertEqual(place.city, "Phoenix Airfield")
        self.assertEqual(place.country, "")
        self.assertEqual(place.country_code, "")
        self.assertIsNone(place.reverse_error)

    def test_reverse_lookup_fills_nearest_coast_when_offshore_pin_has_no_place(self):
        def fake_fetch(url, headers=None):
            if "elevation" in url:
                return {"elevation": [0.0]}
            if "geocoding.sh" in url:
                if "56.884767" in url and "-136.480644" in url:
                    raise GeocodeError("The geocoder returned HTTP 404.")
                return {
                    "city": "Sitka",
                    "region": "Alaska",
                    "country": "United States",
                    "country_code": "US",
                }
            if "wbsearchentities" in url:
                return {
                    "search": [
                        {
                            "id": "Q41548537",
                            "label": "Cape Edgecumbe",
                            "match": {"type": "alias", "text": "Trubitsin Point"},
                        }
                    ]
                }
            if "wikidata.org" in url:
                return {
                    "entities": {
                        "Q41548537": {
                            "labels": {"en": {"value": "Cape Edgecumbe"}},
                            "claims": {
                                "P625": [
                                    {
                                        "mainsnak": {
                                            "datavalue": {
                                                "value": {
                                                    "latitude": 57.0027778,
                                                    "longitude": -135.8341667,
                                                }
                                            }
                                        }
                                    }
                                ]
                            },
                        }
                    }
                }
            raise AssertionError(url)

        def fake_overpass(query):
            if "coastline" in query:
                return {
                    "elements": [
                        {
                            "type": "way",
                            "geometry": [
                                {"lat": 56.9981700, "lon": -135.8584300},
                                {"lat": 56.9977257, "lon": -135.8585003},
                            ],
                        }
                    ]
                }
            return {
                "elements": [
                    {
                        "type": "relation",
                        "tags": {"name": "Kruzof Island", "place": "island"},
                        "members": [
                            {
                                "type": "way",
                                "geometry": [
                                    {"lat": 56.9981700, "lon": -135.8584300},
                                    {"lat": 56.9977257, "lon": -135.8585003},
                                ],
                            }
                        ],
                    },
                    {
                        "type": "node",
                        "lat": 56.9947222,
                        "lon": -135.8352778,
                        "tags": {"name": "Trubitsin Point", "natural": "cape"},
                    },
                    {
                        "type": "node",
                        "lat": 57.0027778,
                        "lon": -135.8341667,
                        "tags": {
                            "name": "Cape Edgecumbe",
                            "natural": "cape",
                            "wikidata": "Q41548537",
                        },
                    },
                    {
                        "type": "node",
                        "lat": 57.05315,
                        "lon": -135.33088,
                        "tags": {"name": "Sitka", "place": "town"},
                    },
                ]
            }

        with mock.patch(
            "geophoto.reverse_geo.nominatim_get",
            side_effect=GeocodeError("The geocoder returned HTTP 629."),
        ), mock.patch("geophoto.reverse_geo.fetch_json", side_effect=fake_fetch), mock.patch(
            "geophoto.reverse_geo._overpass", side_effect=fake_overpass
        ):
            place = reverse_lookup(56.884767, -136.480644)
        self.assertEqual(place.city, "Cape Edgecumbe")
        self.assertEqual(place.state, "Alaska")
        self.assertEqual(place.country, "United States")
        self.assertEqual(place.country_code, "US")
        self.assertEqual(place.altitude, 0.0)
        self.assertIsNone(place.reverse_error)
        self.assertIsNone(place.elevation_error)

    def test_reverse_lookup_keeps_a_city_instead_of_a_distant_coast(self):
        nominatim = {
            "display_name": "Denver, Colorado, United States",
            "address": {
                "city": "Denver",
                "state": "Colorado",
                "country": "United States",
                "country_code": "us",
            },
        }

        def unexpected_coast(query):
            raise AssertionError("coast search ran for a pin that already has a city")

        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=nominatim), mock.patch(
            "geophoto.reverse_geo.fetch_json", return_value={"elevation": [1609.0]}
        ), mock.patch("geophoto.reverse_geo._overpass", side_effect=unexpected_coast) as coast:
            place = reverse_lookup(39.7392, -104.9903)
        coast.assert_not_called()
        self.assertEqual(place.city, "Denver")
        self.assertEqual(place.state, "Colorado")
        self.assertEqual(place.country, "United States")
        self.assertEqual(place.country_code, "US")
        self.assertEqual(place.altitude, 1609.0)
        self.assertIsNone(place.reverse_error)

    def test_reverse_lookups_fill_an_offshore_coast_and_keep_a_city(self):
        denver = {
            "display_name": "Denver, Colorado, United States",
            "address": {
                "city": "Denver",
                "state": "Colorado",
                "country": "United States",
                "country_code": "us",
            },
        }

        def fake_nominatim(endpoint, params):
            if abs(float(params["lat"]) - 39.7392) < 1e-4:
                return denver
            raise GeocodeError("The geocoder returned HTTP 629.")

        def fake_fetch(url, headers=None):
            if "elevation" in url:
                values = []
                for lat in _elevation_lats(url):
                    values.append(0.0 if lat.startswith("56.884767") else 1609.0)
                return {"elevation": values}
            if "geocoding.sh" in url and "56.884767" in url:
                raise GeocodeError("The geocoder returned HTTP 404.")
            if "geocoding.sh" in url:
                return {
                    "city": "Sitka",
                    "region": "Alaska",
                    "country": "United States",
                    "country_code": "US",
                }
            if "wbsearchentities" in url:
                return {
                    "search": [
                        {
                            "id": "Q41548537",
                            "label": "Cape Edgecumbe",
                            "match": {"type": "alias", "text": "Trubitsin Point"},
                        }
                    ]
                }
            if "wikidata.org" in url:
                return {
                    "entities": {
                        "Q41548537": {
                            "labels": {"en": {"value": "Cape Edgecumbe"}},
                            "claims": {
                                "P625": [
                                    {
                                        "mainsnak": {
                                            "datavalue": {
                                                "value": {
                                                    "latitude": 57.0027778,
                                                    "longitude": -135.8341667,
                                                }
                                            }
                                        }
                                    }
                                ]
                            },
                        }
                    }
                }
            raise AssertionError(url)

        def fake_overpass(query):
            if "39.7392" in query or "-104.9903" in query:
                raise AssertionError("coast search ran for the city pin")
            if "coastline" in query:
                return {
                    "elements": [
                        {
                            "type": "way",
                            "geometry": [
                                {"lat": 56.9981700, "lon": -135.8584300},
                                {"lat": 56.9977257, "lon": -135.8585003},
                            ],
                        }
                    ]
                }
            return {
                "elements": [
                    {
                        "type": "node",
                        "lat": 56.9947222,
                        "lon": -135.8352778,
                        "tags": {"name": "Trubitsin Point", "natural": "cape"},
                    },
                    {
                        "type": "node",
                        "lat": 57.05315,
                        "lon": -135.33088,
                        "tags": {"name": "Sitka", "place": "town"},
                    },
                ]
            }

        with mock.patch(
            "geophoto.reverse_geo.nominatim_get", side_effect=fake_nominatim
        ), mock.patch("geophoto.reverse_geo.fetch_json", side_effect=fake_fetch), mock.patch(
            "geophoto.reverse_geo._overpass", side_effect=fake_overpass
        ):
            found = reverse_lookups([(56.884767, -136.480644), (39.7392, -104.9903)])
        coast = found[(56.884767, -136.480644)]
        city = found[(39.7392, -104.9903)]
        self.assertEqual(coast.city, "Cape Edgecumbe")
        self.assertEqual(coast.state, "Alaska")
        self.assertEqual(coast.country, "United States")
        self.assertEqual(coast.country_code, "US")
        self.assertEqual(coast.altitude, 0.0)
        self.assertIsNone(coast.reverse_error)
        self.assertEqual(city.city, "Denver")
        self.assertEqual(city.state, "Colorado")
        self.assertEqual(city.altitude, 1609.0)

    def test_overpass_remark_tries_the_next_server(self):
        from geophoto.reverse_geo import _overpass

        class Response:
            def __init__(self, payload):
                self.payload = payload

            def read(self):
                return json.dumps(self.payload).encode()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        calls = []

        def fake_open(request, timeout=None):
            calls.append(request.full_url)
            if len(calls) == 1:
                return Response(
                    {
                        "remark": "runtime error: Query timed out",
                        "elements": [],
                    }
                )
            return Response({"elements": [{"type": "node", "lat": 1, "lon": 2}]})

        with mock.patch("geophoto.reverse_geo.urllib.request.urlopen", side_effect=fake_open):
            data = _overpass("[out:json];node(1);out;")
        self.assertEqual(len(calls), 2)
        self.assertEqual(data["elements"][0]["lat"], 1)

    def test_inland_pin_without_a_place_does_not_take_a_distant_coast(self):
        def fake_fetch(url, headers=None):
            if "elevation" in url:
                return {"elevation": [1600.0]}
            if "geocoding.sh" in url:
                raise GeocodeError("The geocoder returned HTTP 404.")
            raise AssertionError(url)

        def fake_overpass(query):
            if "coastline" in query:
                return {
                    "elements": [
                        {
                            "type": "way",
                            "geometry": [
                                {"lat": 39.70, "lon": -105.10},
                                {"lat": 39.70, "lon": -104.90},
                            ],
                        }
                    ]
                }
            raise AssertionError("named coast search ran for an inland pin")

        with mock.patch(
            "geophoto.reverse_geo.nominatim_get",
            side_effect=GeocodeError("The geocoder returned HTTP 629."),
        ), mock.patch("geophoto.reverse_geo.fetch_json", side_effect=fake_fetch), mock.patch(
            "geophoto.reverse_geo._overpass", side_effect=fake_overpass
        ):
            place = reverse_lookup(39.80, -105.00)
        self.assertEqual(place.city, "")
        self.assertEqual(place.reverse_error, "The geocoder returned HTTP 629.")
        self.assertEqual(place.altitude, 1600.0)

    def test_lake_pin_keeps_its_city(self):
        payload = {
            "type": "lake",
            "category": "natural",
            "name": "Lake Example",
            "display_name": "Lake Example, Denver",
            "address": {
                "city": "Denver",
                "state": "Colorado",
                "country": "United States",
                "country_code": "us",
                "suburb": "Civic Center",
            },
        }

        def unexpected_coast(query):
            raise AssertionError("coast search ran for a lake pin that already has a city")

        with mock.patch("geophoto.reverse_geo.nominatim_get", return_value=payload), mock.patch(
            "geophoto.reverse_geo._overpass", side_effect=unexpected_coast
        ):
            place = reverse_place(39.7392, -104.9903)
        self.assertEqual(place.city, "Denver")
        self.assertEqual(place.state, "Colorado")
        self.assertEqual(place.sublocation, "Civic Center")
        self.assertEqual(place.country_code, "US")

    def test_coast_name_can_come_from_a_mapped_way(self):
        def fake_fetch(url, headers=None):
            if "elevation" in url:
                return {"elevation": [0.0]}
            if "geocoding.sh" in url and "56.884767" in url:
                raise GeocodeError("The geocoder returned HTTP 404.")
            if "geocoding.sh" in url:
                return {"region": "Alaska", "country": "United States", "country_code": "US"}
            if "wikidata.org" in url:
                return {"search": []}
            raise AssertionError(url)

        def fake_overpass(query):
            if "coastline" in query:
                return {
                    "elements": [
                        {
                            "type": "way",
                            "geometry": [
                                {"lat": 56.9981700, "lon": -135.8584300},
                                {"lat": 56.9977257, "lon": -135.8585003},
                            ],
                        }
                    ]
                }
            return {
                "elements": [
                    {
                        "type": "node",
                        "lat": 57.05,
                        "lon": -135.70,
                        "tags": {"name": "Far Cape", "natural": "cape"},
                    },
                    {
                        "type": "way",
                        "tags": {"name": "Near Beach", "natural": "beach"},
                        "geometry": [
                            {"lat": 56.9980, "lon": -135.8584},
                            {"lat": 56.9978, "lon": -135.8585},
                        ],
                    },
                ]
            }

        with mock.patch(
            "geophoto.reverse_geo.nominatim_get",
            side_effect=GeocodeError("The geocoder returned HTTP 629."),
        ), mock.patch("geophoto.reverse_geo.fetch_json", side_effect=fake_fetch), mock.patch(
            "geophoto.reverse_geo._overpass", side_effect=fake_overpass
        ):
            place = reverse_lookup(56.884767, -136.480644)
        self.assertEqual(place.city, "Near Beach")
        self.assertEqual(place.state, "Alaska")
        self.assertEqual(place.country_code, "US")

    def test_coast_fill_when_nearest_point_is_the_way_start(self):
        def fake_fetch(url, headers=None):
            if "elevation" in url:
                return {"elevation": [0.0]}
            if "geocoding.sh" in url and "56.884767" in url:
                raise GeocodeError("The geocoder returned HTTP 404.")
            if "geocoding.sh" in url:
                return {"region": "Alaska", "country": "United States", "country_code": "US"}
            if "wbsearchentities" in url:
                return {
                    "search": [
                        {
                            "id": "Q41548537",
                            "label": "Cape Edgecumbe",
                            "match": {"type": "alias", "text": "Trubitsin Point"},
                        }
                    ]
                }
            if "wikidata.org" in url:
                return {
                    "entities": {
                        "Q41548537": {
                            "labels": {"en": {"value": "Cape Edgecumbe"}},
                            "claims": {
                                "P625": [
                                    {
                                        "mainsnak": {
                                            "datavalue": {
                                                "value": {
                                                    "latitude": 57.0027778,
                                                    "longitude": -135.8341667,
                                                }
                                            }
                                        }
                                    }
                                ]
                            },
                        }
                    }
                }
            raise AssertionError(url)

        coastline_calls = []

        def fake_overpass(query):
            if "coastline" in query:
                coastline_calls.append(query)
                if len(coastline_calls) > 1:
                    raise GeocodeError("The coast lookup failed.")
                return {
                    "elements": [
                        {
                            "type": "way",
                            "geometry": [
                                {"lat": 56.9977257, "lon": -135.8585003},
                                {"lat": 56.9972814, "lon": -135.8585703},
                            ],
                        }
                    ]
                }
            return {
                "elements": [
                    {
                        "type": "relation",
                        "tags": {"name": "Kruzof Island", "place": "island"},
                        "members": [
                            {
                                "type": "way",
                                "geometry": [
                                    {"lat": 56.9977257, "lon": -135.8585003},
                                    {"lat": 56.9972814, "lon": -135.8585703},
                                ],
                            }
                        ],
                    },
                    {
                        "type": "node",
                        "lat": 56.9947222,
                        "lon": -135.8352778,
                        "tags": {"name": "Trubitsin Point", "natural": "cape"},
                    },
                ]
            }

        with mock.patch(
            "geophoto.reverse_geo.nominatim_get",
            side_effect=GeocodeError("The geocoder returned HTTP 629."),
        ), mock.patch("geophoto.reverse_geo.fetch_json", side_effect=fake_fetch), mock.patch(
            "geophoto.reverse_geo._overpass", side_effect=fake_overpass
        ):
            place = reverse_lookup(56.884767, -136.480644)
        self.assertEqual(len(coastline_calls), 1)
        self.assertEqual(place.city, "Cape Edgecumbe")
        self.assertEqual(place.state, "Alaska")
        self.assertEqual(place.country_code, "US")
        self.assertEqual(place.altitude, 0.0)

    def test_coast_name_can_come_from_a_relation(self):
        def fake_fetch(url, headers=None):
            if "elevation" in url:
                return {"elevation": [0.0]}
            if "geocoding.sh" in url and "56.884767" in url:
                raise GeocodeError("The geocoder returned HTTP 404.")
            if "geocoding.sh" in url:
                return {"region": "Alaska", "country": "United States", "country_code": "US"}
            if "wikidata.org" in url:
                return {"search": []}
            raise AssertionError(url)

        def fake_overpass(query):
            if "coastline" in query:
                return {
                    "elements": [
                        {
                            "type": "way",
                            "geometry": [
                                {"lat": 56.9981700, "lon": -135.8584300},
                                {"lat": 56.9977257, "lon": -135.8585003},
                            ],
                        }
                    ]
                }
            return {
                "elements": [
                    {
                        "type": "node",
                        "lat": 57.05,
                        "lon": -135.70,
                        "tags": {"name": "Far Cape", "natural": "cape"},
                    },
                    {
                        "type": "relation",
                        "tags": {"name": "Near Peninsula", "natural": "peninsula"},
                        "members": [
                            {
                                "type": "way",
                                "geometry": [
                                    {"lat": 56.9980, "lon": -135.8584},
                                    {"lat": 56.9978, "lon": -135.8585},
                                ],
                            }
                        ],
                    },
                ]
            }

        with mock.patch(
            "geophoto.reverse_geo.nominatim_get",
            side_effect=GeocodeError("The geocoder returned HTTP 629."),
        ), mock.patch("geophoto.reverse_geo.fetch_json", side_effect=fake_fetch), mock.patch(
            "geophoto.reverse_geo._overpass", side_effect=fake_overpass
        ):
            place = reverse_lookup(56.884767, -136.480644)
        self.assertEqual(place.city, "Near Peninsula")
        self.assertEqual(place.country_code, "US")

    def test_coast_fill_at_a_corner_does_not_depend_on_way_order(self):
        def fake_fetch(url, headers=None):
            if "elevation" in url:
                return {"elevation": [0.0]}
            if "geocoding.sh" in url and "-0.012" in url:
                raise GeocodeError("The geocoder returned HTTP 404.")
            if "geocoding.sh" in url:
                return {"region": "Alaska", "country": "United States", "country_code": "US"}
            if "wikidata.org" in url:
                return {"search": []}
            raise AssertionError(url)

        south = {
            "type": "way",
            "geometry": [
                {"lat": -0.005, "lon": 0.0},
                {"lat": 0.0, "lon": 0.01},
            ],
        }
        north = {
            "type": "way",
            "geometry": [
                {"lat": 0.0, "lon": 0.01},
                {"lat": 0.005, "lon": 0.0},
            ],
        }

        def lookup(ways):
            def fake_overpass(query):
                if "coastline" in query:
                    return {"elements": ways}
                return {
                    "elements": [
                        {
                            "type": "node",
                            "lat": 0.0,
                            "lon": 0.01,
                            "tags": {"name": "Corner Cape", "natural": "cape"},
                        }
                    ]
                }

            with mock.patch(
                "geophoto.reverse_geo.nominatim_get",
                side_effect=GeocodeError("The geocoder returned HTTP 629."),
            ), mock.patch("geophoto.reverse_geo.fetch_json", side_effect=fake_fetch), mock.patch(
                "geophoto.reverse_geo._overpass", side_effect=fake_overpass
            ):
                return reverse_lookup(-0.012, 0.016)

        for ways in ([north, south], [south, north]):
            clear_lookup_cache()
            place = lookup(ways)
            self.assertEqual(place.city, "Corner Cape")
            self.assertEqual(place.country_code, "US")
            self.assertEqual(place.altitude, 0.0)

    def test_closer_island_node_beats_a_farther_cape(self):
        def fake_fetch(url, headers=None):
            if "elevation" in url:
                return {"elevation": [0.0]}
            if "geocoding.sh" in url and "56.884767" in url:
                raise GeocodeError("The geocoder returned HTTP 404.")
            if "geocoding.sh" in url:
                return {"region": "Alaska", "country": "United States", "country_code": "US"}
            if "wikidata.org" in url:
                return {"search": []}
            raise AssertionError(url)

        def fake_overpass(query):
            if "coastline" in query:
                return {
                    "elements": [
                        {
                            "type": "way",
                            "geometry": [
                                {"lat": 56.9981700, "lon": -135.8584300},
                                {"lat": 56.9977257, "lon": -135.8585003},
                            ],
                        }
                    ]
                }
            return {
                "elements": [
                    {
                        "type": "node",
                        "lat": 56.9980,
                        "lon": -135.8560,
                        "tags": {"name": "Near Island", "place": "island"},
                    },
                    {
                        "type": "node",
                        "lat": 57.05,
                        "lon": -135.70,
                        "tags": {"name": "Far Cape", "natural": "cape"},
                    },
                ]
            }

        with mock.patch(
            "geophoto.reverse_geo.nominatim_get",
            side_effect=GeocodeError("The geocoder returned HTTP 629."),
        ), mock.patch("geophoto.reverse_geo.fetch_json", side_effect=fake_fetch), mock.patch(
            "geophoto.reverse_geo._overpass", side_effect=fake_overpass
        ):
            place = reverse_lookup(56.884767, -136.480644)
        self.assertEqual(place.city, "Near Island")
        self.assertEqual(place.country_code, "US")

    def test_water_side_unwraps_the_dateline(self):
        from geophoto.reverse_geo import _on_water_side

        # Coast runs north along 180. Land is west, water is east.
        self.assertFalse(_on_water_side(0.0, 179.9, -0.1, 179.95, 0.1, 179.95))
        self.assertTrue(_on_water_side(0.0, -179.9, -0.1, 179.95, 0.1, 179.95))
        self.assertTrue(_on_water_side(0.0, -179.8, -0.1, 179.95, 0.1, -179.95))

    def test_nominatim_requests_stay_one_apart(self):
        import geophoto.geocode as geocode_module

        nominatim_starts = []
        in_flight = 0
        max_in_flight = 0
        guard = threading.Lock()

        def fake_fetch(url, extra_headers=None):
            nonlocal in_flight, max_in_flight
            nominatim = "nominatim.openstreetmap.org" in url
            if nominatim:
                with guard:
                    in_flight += 1
                    max_in_flight = max(max_in_flight, in_flight)
                    nominatim_starts.append(time.monotonic())
                time.sleep(0.05)
                with guard:
                    in_flight -= 1
                return {
                    "display_name": "Denver, Colorado, United States",
                    "address": {
                        "city": "Denver",
                        "state": "Colorado",
                        "country": "United States",
                        "country_code": "us",
                    },
                }
            if "elevation" in url:
                lats = _elevation_lats(url)
                return {"elevation": [1609.0] * max(1, len(lats))}
            raise AssertionError(url)

        interval = 0.2
        geocode_module._nominatim_last = 0.0
        with mock.patch("geophoto.geocode.NOMINATIM_MIN_INTERVAL", interval), mock.patch(
            "geophoto.geocode.fetch_json", side_effect=fake_fetch
        ), mock.patch("geophoto.reverse_geo.fetch_json", side_effect=fake_fetch):
            found = reverse_lookups([(39.7392, -104.9903), (39.7500, -104.9903)])
        self.assertEqual(found[(39.7392, -104.9903)].city, "Denver")
        self.assertEqual(found[(39.7500, -104.9903)].city, "Denver")
        self.assertEqual(len(nominatim_starts), 2)
        self.assertGreaterEqual(nominatim_starts[1] - nominatim_starts[0], interval)
        self.assertEqual(max_in_flight, 1)

        nominatim_starts.clear()
        with mock.patch("geophoto.geocode.NOMINATIM_MIN_INTERVAL", interval), mock.patch(
            "geophoto.geocode.fetch_json", side_effect=fake_fetch
        ):
            nominatim_get("reverse", {"lat": "1", "lon": "2", "format": "jsonv2"})
            nominatim_get("reverse", {"lat": "3", "lon": "4", "format": "jsonv2"})
        self.assertEqual(len(nominatim_starts), 2)
        self.assertGreaterEqual(nominatim_starts[1] - nominatim_starts[0], interval)

    def test_google_without_a_key_is_an_error(self):
        with mock.patch.dict("os.environ", {"GOOGLE_MAPS_API_KEY": ""}, clear=False):
            with self.assertRaises(Exception) as caught:
                lookup("El Salvador", "google")
        self.assertIn("GOOGLE_MAPS_API_KEY", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
