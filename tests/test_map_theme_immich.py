import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from geophoto.ascii_map import covers_land
from geophoto.immich import refresh_paths
from geophoto.settings import Settings, load_settings, save_settings
from geophoto.theme import DEFAULT_FONT, find_font, load_palette


class MapTests(unittest.TestCase):
    def test_paris_is_land_and_the_mid_atlantic_is_not(self):
        self.assertTrue(covers_land(2.294501, 48.858260))
        self.assertFalse(covers_land(-40.0, 30.0))


class ThemeTests(unittest.TestCase):
    def test_colors_toml_supplies_background_foreground_and_accent(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "colors.toml"
            path.write_text(
                'background = "#111111"\nforeground = "#eeeeee"\naccent = "#ff00aa"\nmode = "dark"\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"GEOPHOTO_COLORS": str(path)}):
                palette = load_palette()
        self.assertEqual(palette["background"], "#111111")
        self.assertEqual(palette["foreground"], "#eeeeee")
        self.assertEqual(palette["accent"], "#ff00aa")

    def test_font_stays_jetbrains_without_omarchy(self):
        with mock.patch("geophoto.theme.Path.home", return_value=Path("/tmp/geophoto-no-such-home")):
            self.assertEqual(find_font(), DEFAULT_FONT)


class SettingsTests(unittest.TestCase):
    def test_api_key_is_stored_outside_the_repo_and_not_world_readable(self):
        with TemporaryDirectory() as temporary:
            with mock.patch.dict(os.environ, {"GEOPHOTO_CONFIG_DIR": temporary}):
                save_settings(
                    Settings(immich_url="http://immich.local:2283", immich_api_key="secret-key")
                )
                path = Path(temporary) / "settings.json"
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertNotIn("/agent/repos/geophoto", str(path))
                loaded = load_settings()
                self.assertEqual(loaded.immich_api_key, "secret-key")
                self.assertTrue(loaded.immich_configured)
                self.assertEqual(loaded.map_style, "theme")

    def test_map_style_defaults_to_theme_and_persists_a_choice(self):
        with TemporaryDirectory() as temporary:
            with mock.patch.dict(os.environ, {"GEOPHOTO_CONFIG_DIR": temporary}):
                self.assertEqual(load_settings().map_style, "theme")
                save_settings(Settings(map_style="street"))
                self.assertEqual(load_settings().map_style, "street")
                save_settings(Settings(map_style="nope"))
                self.assertEqual(load_settings().map_style, "theme")


class _Body:
    def __init__(self, payload, status=200):
        self.payload = b"" if payload is None else json.dumps(payload).encode()
        self.status = status

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class ImmichTests(unittest.TestCase):
    def test_refresh_metadata_is_requested_for_the_matching_asset(self):
        calls = []

        def fake_open(request, timeout=30):
            calls.append((request.method, request.full_url, request.data))
            if request.full_url.endswith("/search/metadata"):
                body = json.loads(request.data.decode())
                if body.get("originalPath"):
                    return _Body({"assets": {"items": []}})
                return _Body(
                    {
                        "assets": {
                            "items": [
                                {
                                    "id": "11111111-1111-1111-1111-111111111111",
                                    "originalFileName": "frame.jpg",
                                    "originalPath": "/photos/frame.jpg",
                                }
                            ]
                        }
                    }
                )
            if request.full_url.endswith("/assets/jobs"):
                return _Body(None, status=204)
            raise AssertionError(request.full_url)

        settings = Settings(immich_url="http://immich.local:2283", immich_api_key="secret-key")
        with mock.patch("geophoto.immich.urllib.request.urlopen", side_effect=fake_open):
            result = refresh_paths([Path("/photos/frame.jpg")], settings)
        self.assertIn("refresh queued for 1 asset", result.message)
        job = [call for call in calls if call[1].endswith("/assets/jobs")]
        self.assertEqual(job[0][0], "POST")
        body = json.loads(job[0][2].decode())
        self.assertEqual(body["name"], "refresh-metadata")
        self.assertNotIn("missing", json.dumps(body).lower())
        self.assertNotIn("secret-key", result.message)

    def test_unconfigured_immich_is_reported_and_not_called(self):
        with mock.patch("geophoto.immich.urllib.request.urlopen") as opened:
            result = refresh_paths([Path("/photos/frame.jpg")], Settings())
        opened.assert_not_called()
        self.assertEqual(result.message, "Immich was not refreshed.")
        self.assertFalse(result.configured)


if __name__ == "__main__":
    unittest.main()
