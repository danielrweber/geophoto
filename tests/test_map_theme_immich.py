import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from geophoto.ascii_map import covers_land
from geophoto.immich import refresh_paths
from geophoto.settings import Settings, load_settings, save_settings
from geophoto.theme import DEFAULT_FONT, _contrast, find_colors_path, find_font, load_palette, readable_palette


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

    def test_live_state_theme_wins_over_an_older_config_palette(self):
        with TemporaryDirectory() as temporary:
            home = Path(temporary)
            live = home / ".local" / "state" / "omarchy" / "current" / "theme" / "colors.toml"
            live.parent.mkdir(parents=True)
            live.write_text(
                'background = "#1a1b26"\nforeground = "#c0caf5"\naccent = "#7aa2f7"\nmode = "dark"\n',
                encoding="utf-8",
            )
            stale = home / ".config" / "omarchy" / "themes" / "everforest" / "colors.toml"
            stale.parent.mkdir(parents=True)
            stale.write_text(
                'background = "#2d353b"\nforeground = "#d3c6aa"\naccent = "#7fbbb3"\nmode = "dark"\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"GEOPHOTO_COLORS": ""}, clear=False):
                os.environ.pop("GEOPHOTO_COLORS", None)
                with mock.patch("geophoto.theme.Path.home", return_value=home):
                    self.assertEqual(find_colors_path(), live)
                    palette = load_palette()
            self.assertEqual(palette["background"], "#1a1b26")
            self.assertEqual(palette["accent"], "#7aa2f7")
            live.write_text(
                'background = "#eff1f5"\nforeground = "#4c4f69"\naccent = "#1e66f5"\nmode = "light"\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("GEOPHOTO_COLORS", None)
                with mock.patch("geophoto.theme.Path.home", return_value=home):
                    changed = load_palette()
            self.assertEqual(changed["background"], "#eff1f5")
            self.assertEqual(changed["mode"], "light")

    def test_low_contrast_theme_text_is_replaced(self):
        readable = readable_palette(
            {
                "background": "#eff1f5",
                "foreground": "#e8e8e8",
                "accent": "#efe8a0",
                "muted": "#d0d4dc",
                "lighter_background": "#dce0e8",
                "dark_background": "#e6e9ef",
                "mode": "light",
            }
        )
        self.assertEqual(readable["mode"], "light")
        self.assertNotEqual(readable["foreground"], "#e8e8e8")
        self.assertGreaterEqual(_contrast(readable["foreground"], readable["background"]), 4.5)
        self.assertGreaterEqual(_contrast(readable["muted"], readable["background"]), 4.5)
        self.assertGreaterEqual(_contrast(readable["muted"], readable["lighter_background"]), 4.5)
        self.assertGreaterEqual(_contrast(readable["on_accent"], readable["accent"]), 4.5)
        self.assertGreaterEqual(_contrast(readable["foreground"], readable["field"]), 4.5)

    def test_readable_latte_keeps_its_foreground_and_strengthens_muted(self):
        readable = readable_palette(
            {
                "background": "#eff1f5",
                "foreground": "#4c4f69",
                "accent": "#1e66f5",
                "muted": "#8c8fa1",
                "lighter_background": "#dce0e8",
                "dark_background": "#e6e9ef",
                "selection": "#ccd0da",
                "mode": "light",
            }
        )
        self.assertEqual(readable["foreground"], "#4c4f69")
        self.assertNotEqual(readable["muted"], "#8c8fa1")
        self.assertGreaterEqual(_contrast(readable["muted"], "#eff1f5"), 4.5)
        self.assertGreaterEqual(_contrast(readable["muted"], "#dce0e8"), 4.5)
        self.assertGreaterEqual(_contrast(readable["muted"], readable["selection"]), 4.5)

    def test_mid_accent_uses_black_or_white_when_soft_ink_is_still_weak(self):
        readable = readable_palette(
            {
                "background": "#f4f4f4",
                "foreground": "#222222",
                "accent": "#767676",
                "muted": "#444444",
                "mode": "light",
            }
        )
        self.assertIn(readable["on_accent"], {"#000000", "#ffffff"})
        self.assertGreaterEqual(_contrast(readable["on_accent"], "#767676"), 4.5)

    def test_colors_override_still_wins_over_the_live_theme(self):
        with TemporaryDirectory() as temporary:
            home = Path(temporary)
            live = home / ".local" / "state" / "omarchy" / "current" / "theme" / "colors.toml"
            live.parent.mkdir(parents=True)
            live.write_text('background = "#1a1b26"\nforeground = "#c0caf5"\naccent = "#7aa2f7"\n', encoding="utf-8")
            override = home / "override.toml"
            override.write_text('background = "#111111"\nforeground = "#eeeeee"\naccent = "#ff00aa"\n', encoding="utf-8")
            with mock.patch("geophoto.theme.Path.home", return_value=home):
                with mock.patch.dict(os.environ, {"GEOPHOTO_COLORS": str(override)}):
                    self.assertEqual(find_colors_path(), override)
                    self.assertEqual(load_palette()["accent"], "#ff00aa")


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
