import colorsys
import http.client
import io
import json
import os
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from PIL import Image

from geophoto.map_theme import (
    TileError,
    _TILE_CACHE,
    _forget_tile,
    classify_pixel,
    map_colors,
    palette_stamp,
    recolor_tile,
    render_theme_tile,
)
from geophoto.server import serve
from geophoto.theme import _contrast, _rgb


PALETTES = {
    "nord": {
        "mode": "dark",
        "accent": "#81a1c1",
        "background": "#2e3440",
        "foreground": "#d8dee9",
        "muted": "#4c566a",
        "lighter_background": "#3b4252",
        "blue": "#81a1c1",
        "cyan": "#88c0d0",
        "green": "#a3be8c",
    },
    "starship": {
        "mode": "dark",
        "accent": "#ff9f0a",
        "background": "#1c1c1e",
        "foreground": "#f5f5f7",
        "muted": "#8e8e93",
        "lighter_background": "#2c2c2e",
        "blue": "#8fb8de",
        "cyan": "#a6dcef",
        "green": "#ff9f0a",
    },
    "hackerman": {
        "mode": "dark",
        "accent": "#82FB9C",
        "background": "#0B0C16",
        "foreground": "#ddf7ff",
        "muted": "#2d3450",
        "lighter_background": "#151828",
        "blue": "#829dd4",
        "cyan": "#7cf8f7",
        "green": "#4fe88f",
    },
    "catppuccin-latte": {
        "mode": "light",
        "accent": "#1e66f5",
        "background": "#eff1f5",
        "foreground": "#4c4f69",
        "muted": "#acb0be",
        "lighter_background": "#dce0e8",
        "blue": "#1e66f5",
        "cyan": "#179299",
        "green": "#40a02b",
    },
}

OSM = {
    "land": (0xF2, 0xEF, 0xE9),
    "water": (0xAA, 0xD3, 0xDF),
    "park": (0xAD, 0xD1, 0x9E),
    "road": (0xFF, 0xFF, 0xFF),
    "major": (0xE8, 0x92, 0xA2),
    "label": (0x33, 0x33, 0x33),
    "building": (0xD9, 0xD0, 0xC9),
    "minor_road": (0xDD, 0xDD, 0xDD),
    "living_street": (0xED, 0xED, 0xED),
    "sand": (0xF5, 0xE9, 0xC6),
    "beach": (0xFF, 0xF1, 0xBA),
    "farmyard": (0xF5, 0xDC, 0xBA),
    "retail": (0xFF, 0xD6, 0xD1),
    "secondary_casing": (0x70, 0x7D, 0x05),
    "secondary_casing_low": (0xA4, 0xB3, 0x29),
    "forest_label": (0x46, 0x67, 0x3B),
    "cycleway": (0x00, 0x00, 0xFF),
    "cycleway_noaccess": (0x99, 0x99, 0xFF),
    "cycleway_edge": (0x80, 0x80, 0xFF),
    "bridleway": (0x00, 0x80, 0x00),
    "secondary_edge": (0xF5, 0xF7, 0xCC),
    "railway": (0x70, 0x70, 0x70),
    "track": (0x99, 0x66, 0x00),
}


def _hue(color: str) -> float:
    red, green, blue = _rgb(color)
    hue, _sat, _value = colorsys.rgb_to_hsv(red / 255.0, green / 255.0, blue / 255.0)
    return hue * 360.0


def _near(pixel: tuple[int, int, int], color: str, limit: int = 36) -> bool:
    target = _rgb(color)
    return all(abs(pixel[i] - target[i]) <= limit for i in range(3))


class ClassifyTests(unittest.TestCase):
    def test_osm_feature_colors_keep_their_roles(self):
        self.assertEqual(classify_pixel(*OSM["land"]), "land")
        self.assertEqual(classify_pixel(*OSM["water"]), "water")
        self.assertEqual(classify_pixel(*OSM["park"]), "park")
        self.assertEqual(classify_pixel(*OSM["road"]), "road")
        self.assertEqual(classify_pixel(*OSM["major"]), "major")
        self.assertEqual(classify_pixel(*OSM["label"]), "label")
        self.assertEqual(classify_pixel(*OSM["building"]), "built")
        self.assertEqual(classify_pixel(*OSM["minor_road"]), "road")
        self.assertEqual(classify_pixel(*OSM["living_street"]), "road")
        self.assertEqual(classify_pixel(*OSM["sand"]), "land")
        self.assertEqual(classify_pixel(*OSM["beach"]), "land")
        self.assertEqual(classify_pixel(*OSM["farmyard"]), "land")
        self.assertEqual(classify_pixel(*OSM["retail"]), "built")
        self.assertEqual(classify_pixel(*OSM["secondary_casing"]), "road")
        self.assertEqual(classify_pixel(*OSM["secondary_casing_low"]), "road")
        self.assertEqual(classify_pixel(*OSM["forest_label"]), "label")
        self.assertEqual(classify_pixel(*OSM["cycleway"]), "road")
        self.assertEqual(classify_pixel(*OSM["cycleway_noaccess"]), "road")
        self.assertEqual(classify_pixel(*OSM["cycleway_edge"]), "road")
        self.assertEqual(classify_pixel(*OSM["bridleway"]), "label")
        self.assertEqual(classify_pixel(0x0C, 0x84, 0x16), "label")
        self.assertEqual(classify_pixel(*OSM["secondary_edge"]), "road")
        self.assertEqual(classify_pixel(*OSM["railway"]), "built")
        self.assertEqual(classify_pixel(*OSM["track"]), "road")


class PaletteMapTests(unittest.TestCase):
    def test_each_palette_paints_land_water_roads_and_labels(self):
        tile = Image.new("RGB", (6, 1))
        tile.putpixel((0, 0), OSM["land"])
        tile.putpixel((1, 0), OSM["water"])
        tile.putpixel((2, 0), OSM["park"])
        tile.putpixel((3, 0), OSM["road"])
        tile.putpixel((4, 0), OSM["major"])
        tile.putpixel((5, 0), OSM["label"])
        for name, palette in PALETTES.items():
            colors = map_colors(palette)
            painted = recolor_tile(tile, colors)
            self.assertTrue(_near(painted.getpixel((0, 0)), colors["land"]), name)
            self.assertTrue(_near(painted.getpixel((1, 0)), colors["water"]), name)
            self.assertTrue(_near(painted.getpixel((3, 0)), colors["road"]), name)
            self.assertTrue(_near(painted.getpixel((4, 0)), colors["major"]), name)
            self.assertEqual(painted.getpixel((5, 0)), _rgb(colors["label"]), name)
            self.assertGreaterEqual(_contrast(colors["label"], colors["land"]), 4.5, name)
            self.assertGreater(_contrast(colors["water"], colors["land"]), 1.25, name)
            self.assertGreater(_contrast(colors["road"], colors["land"]), 1.2, name)

    def test_starship_water_stays_blue_and_roads_take_the_orange_accent(self):
        colors = map_colors(PALETTES["starship"])
        self.assertEqual(colors["land"], "#1c1c1e")
        self.assertGreaterEqual(_hue(colors["water"]), 160)
        self.assertLessEqual(_hue(colors["water"]), 230)
        water = _rgb(colors["water"])
        self.assertGreater(water[2], water[0])
        road = _rgb(colors["road"])
        self.assertGreater(road[0], road[2])
        self.assertEqual(colors["major"], "#ff9f0a")

    def test_hackerman_water_is_not_olive_and_roads_take_the_green_accent(self):
        colors = map_colors(PALETTES["hackerman"])
        self.assertEqual(colors["land"], "#0b0c16")
        water_hue = _hue(colors["water"])
        self.assertTrue(160 <= water_hue <= 230, water_hue)
        road = _rgb(colors["road"])
        self.assertGreater(road[1], road[0])
        self.assertEqual(colors["major"], "#82fb9c")

    def test_latte_water_is_cyan_not_a_green_wash_and_roads_take_the_blue_accent(self):
        colors = map_colors(PALETTES["catppuccin-latte"])
        self.assertEqual(colors["land"], "#eff1f5")
        water = _rgb(colors["water"])
        self.assertGreater(water[2], water[1] - 8)
        self.assertGreaterEqual(_hue(colors["water"]), 160)
        road = _rgb(colors["road"])
        self.assertGreater(road[2], road[0])
        self.assertGreater(road[2], road[1])

    def test_nord_land_and_labels_match_the_window_palette(self):
        colors = map_colors(PALETTES["nord"])
        self.assertEqual(colors["land"], "#2e3440")
        self.assertEqual(colors["label"], "#d8dee9")
        self.assertEqual(colors["major"], "#81a1c1")

    def test_palette_stamp_changes_when_the_accent_changes(self):
        first = palette_stamp(PALETTES["starship"])
        changed = dict(PALETTES["starship"], accent="#82FB9C")
        self.assertNotEqual(first, palette_stamp(changed))
        self.assertEqual(first, palette_stamp(PALETTES["starship"]))


class ThemeTileTests(unittest.TestCase):
    def test_render_uses_the_cached_osm_tile_and_the_live_palette(self):
        source = Image.new("RGB", (256, 256), OSM["land"])
        source.putpixel((10, 10), OSM["water"])
        source.putpixel((20, 20), OSM["label"])
        raw = io.BytesIO()
        source.save(raw, format="PNG")
        with TemporaryDirectory() as temporary:
            with mock.patch.dict(os.environ, {"GEOPHOTO_CACHE_DIR": temporary, "GEOPHOTO_COLORS": ""}):
                cache = Path(temporary) / "tiles" / "1" / "0"
                cache.mkdir(parents=True)
                (cache / "0.png").write_bytes(raw.getvalue())
                colors_path = Path(temporary) / "colors.toml"
                colors_path.write_text(
                    "\n".join(f'{key} = "{value}"' for key, value in PALETTES["starship"].items()) + "\n",
                    encoding="utf-8",
                )
                with mock.patch.dict(os.environ, {"GEOPHOTO_COLORS": str(colors_path)}):
                    png = render_theme_tile(1, 0, 0)
        painted = Image.open(io.BytesIO(png)).convert("RGB")
        colors = map_colors(PALETTES["starship"])
        self.assertTrue(_near(painted.getpixel((0, 0)), colors["land"]))
        self.assertTrue(_near(painted.getpixel((10, 10)), colors["water"]))
        self.assertEqual(painted.getpixel((20, 20)), _rgb(colors["label"]))

    def test_corrupt_cache_is_replaced_from_openstreetmap(self):
        source = Image.new("RGB", (256, 256), OSM["water"])
        raw = io.BytesIO()
        source.save(raw, format="PNG")
        fetched = raw.getvalue()

        class FakeResponse:
            def read(self):
                return fetched

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with TemporaryDirectory() as temporary:
            with mock.patch.dict(os.environ, {"GEOPHOTO_CACHE_DIR": temporary, "GEOPHOTO_COLORS": ""}):
                cache = Path(temporary) / "tiles" / "3" / "2"
                cache.mkdir(parents=True)
                (cache / "1.png").write_bytes(b"not-a-png")
                _TILE_CACHE.pop((3, 2, 1), None)
                colors_path = Path(temporary) / "colors.toml"
                colors_path.write_text(
                    "\n".join(f'{key} = "{value}"' for key, value in PALETTES["nord"].items()) + "\n",
                    encoding="utf-8",
                )
                with mock.patch.dict(os.environ, {"GEOPHOTO_COLORS": str(colors_path)}):
                    with mock.patch("geophoto.map_theme.urllib.request.urlopen", return_value=FakeResponse()):
                        png = render_theme_tile(3, 2, 1)
                self.assertEqual((cache / "1.png").read_bytes(), fetched)
        painted = Image.open(io.BytesIO(png)).convert("RGB")
        colors = map_colors(PALETTES["nord"])
        self.assertTrue(_near(painted.getpixel((0, 0)), colors["water"]))

    def test_failed_fetch_does_not_return_a_blank_tile(self):
        with TemporaryDirectory() as temporary:
            with mock.patch.dict(os.environ, {"GEOPHOTO_CACHE_DIR": temporary}):
                _TILE_CACHE.pop((4, 3, 2), None)
                with mock.patch(
                    "geophoto.map_theme.urllib.request.urlopen",
                    side_effect=urllib.error.URLError("offline"),
                ):
                    with self.assertRaises(TileError):
                        render_theme_tile(4, 3, 2)

    def test_forget_keeps_a_tile_another_request_already_repaired(self):
        source = Image.new("RGB", (256, 256), OSM["water"])
        raw = io.BytesIO()
        source.save(raw, format="PNG")
        repaired = raw.getvalue()
        with TemporaryDirectory() as temporary:
            with mock.patch.dict(os.environ, {"GEOPHOTO_CACHE_DIR": temporary}):
                cache = Path(temporary) / "tiles" / "6" / "5"
                cache.mkdir(parents=True)
                path = cache / "4.png"
                path.write_bytes(repaired)
                _TILE_CACHE[(6, 5, 4)] = repaired
                _forget_tile(6, 5, 4, expected=b"not-a-png")
                self.assertEqual(path.read_bytes(), repaired)
                self.assertEqual(_TILE_CACHE.get((6, 5, 4)), repaired)


class ThemeTileServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["GEOPHOTO_CONFIG_DIR"] = str(Path(self.tmp.name) / "config")
        os.environ["GEOPHOTO_CACHE_DIR"] = str(Path(self.tmp.name) / "cache")
        colors = Path(self.tmp.name) / "colors.toml"
        colors.write_text(
            "\n".join(f'{key} = "{value}"' for key, value in PALETTES["nord"].items()) + "\n",
            encoding="utf-8",
        )
        os.environ["GEOPHOTO_COLORS"] = str(colors)
        source = Image.new("RGB", (256, 256), OSM["water"])
        raw = io.BytesIO()
        source.save(raw, format="PNG")
        cache = Path(self.tmp.name) / "cache" / "tiles" / "2" / "1"
        cache.mkdir(parents=True)
        (cache / "1.png").write_bytes(raw.getvalue())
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
        for key in ("GEOPHOTO_CONFIG_DIR", "GEOPHOTO_CACHE_DIR", "GEOPHOTO_COLORS"):
            os.environ.pop(key, None)

    def test_theme_tile_requires_the_session_token_and_returns_nord_water(self):
        bare = self.url.rstrip("/") + "/api/theme-tile/2/1/1.png"
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(bare, timeout=10)
        self.assertEqual(raised.exception.code, 401)
        request = urllib.request.Request(bare + "?token=" + self.token)
        with urllib.request.urlopen(request, timeout=10) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get("Content-Type"), "image/png")
            painted = Image.open(io.BytesIO(response.read())).convert("RGB")
        colors = map_colors(PALETTES["nord"])
        self.assertTrue(_near(painted.getpixel((0, 0)), colors["water"]))
        theme = urllib.request.Request(
            self.url.rstrip("/") + "/api/theme",
            headers={"X-GeoPhoto-Token": self.token},
        )
        with urllib.request.urlopen(theme, timeout=10) as response:
            payload = json.loads(response.read().decode())
        self.assertEqual(payload["accent"], "#81a1c1")
        self.assertTrue(payload["map_stamp"])

    def test_street_script_still_loads_openstreetmap_tiles(self):
        script = Path(__file__).resolve().parents[1] / "src" / "geophoto" / "web" / "app.js"
        script = script.read_text(encoding="utf-8")
        self.assertIn('L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png"', script)
        self.assertIn("/api/theme-tile/{z}/{x}/{y}.png", script)
        self.assertNotIn("hue-rotate", script)
        self.assertNotIn("themeMapFilter", script)

    def test_failed_theme_tile_is_not_a_successful_blank_png(self):
        _TILE_CACHE.pop((5, 4, 3), None)
        parsed = urllib.parse.urlparse(self.url)
        with mock.patch(
            "geophoto.map_theme.urllib.request.urlopen",
            side_effect=urllib.error.URLError("offline"),
        ):
            connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=10)
            connection.request("GET", "/api/theme-tile/5/4/3.png?token=" + self.token)
            response = connection.getresponse()
            body = response.read()
            connection.close()
        self.assertEqual(response.status, 502)
        self.assertIn(b"street tile", body)


if __name__ == "__main__":
    unittest.main()
