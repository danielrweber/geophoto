import json
import os
import subprocess
import unittest
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from geophoto.server import serve
from geophoto.theme import MIN_DOT_CONTRAST, _contrast, load_palette, readable_palette


ROOT = Path(__file__).resolve().parents[1]
SAVE_STATE = ROOT / "src" / "geophoto" / "web" / "save_state.js"
APP_JS = ROOT / "src" / "geophoto" / "web" / "app.js"
APP_CSS = ROOT / "src" / "geophoto" / "web" / "app.css"
INDEX = ROOT / "src" / "geophoto" / "web" / "index.html"
README = ROOT / "README.md"


def _photo(**overrides):
    photo = {
        "id": "frame.jpg",
        "has_gps": True,
        "lat": 39.7392,
        "lon": -104.9903,
        "altitude": 1609,
        "heading": 90,
        "city": "Denver",
        "state": "Colorado",
        "country": "United States",
        "country_code": "US",
        "sublocation": "",
    }
    photo.update(overrides)
    return photo


def _panel(**overrides):
    values = {
        "coordinates": "39.739200, -104.990300",
        "altitude": "1609",
        "heading": "90",
        "city": "Denver",
        "state": "Colorado",
        "country": "United States",
        "country_code": "US",
        "sublocation": "",
    }
    dirty = overrides.pop("dirty", ())
    mixed = overrides.pop("mixed", ())
    values.update(overrides)
    panel = {}
    for name, value in values.items():
        panel[name] = {
            "value": value,
            "dirty": name in dirty,
            "mixed": name in mixed,
        }
    return panel


class SaveStateTests(unittest.TestCase):
    def decide(self, photo, context):
        script = (
            "const save = require(%s);"
            "const photo = %s;"
            "const context = %s;"
            "process.stdout.write(JSON.stringify({"
            "unsaved: save.photoUnsaved(photo, context),"
            "kind: save.photoDotKind(photo, context)"
            "}));"
        ) % (json.dumps(str(SAVE_STATE)), json.dumps(photo), json.dumps(context))
        result = subprocess.run(
            ["node", "-e", script],
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(result.stdout)

    def test_saved_gps_photo_is_green_when_the_panel_matches_disk(self):
        decision = self.decide(
            _photo(),
            {"selected": True, "panel": _panel(), "pending": None},
        )
        self.assertFalse(decision["unsaved"])
        self.assertEqual(decision["kind"], "saved")

    def test_saved_photo_without_gps_stays_missing(self):
        photo = _photo(
            has_gps=False,
            lat=None,
            lon=None,
            altitude=None,
            heading=None,
            city="",
            state="",
            country="",
            country_code="",
        )
        decision = self.decide(
            photo,
            {
                "selected": True,
                "panel": _panel(
                    coordinates="",
                    altitude="",
                    heading="",
                    city="",
                    state="",
                    country="",
                    country_code="",
                ),
                "pending": None,
            },
        )
        self.assertFalse(decision["unsaved"])
        self.assertEqual(decision["kind"], "missing")

    def test_panel_edit_is_unsaved_until_the_file_matches(self):
        decision = self.decide(
            _photo(),
            {"selected": True, "panel": _panel(city="Boulder", dirty=("city",)), "pending": None},
        )
        self.assertTrue(decision["unsaved"])
        self.assertEqual(decision["kind"], "unsaved")

    def test_fill_that_changes_place_fields_is_unsaved(self):
        decision = self.decide(
            _photo(city="", state="", country="", country_code="", altitude=None),
            {
                "selected": True,
                "panel": _panel(
                    city="Denver",
                    state="Colorado",
                    country="United States",
                    country_code="US",
                    altitude="1609",
                    dirty=("city", "state", "country", "country_code", "altitude"),
                ),
                "pending": None,
            },
        )
        self.assertTrue(decision["unsaved"])
        self.assertEqual(decision["kind"], "unsaved")

    def test_mixed_fill_pending_write_is_unsaved_for_that_photo(self):
        decision = self.decide(
            _photo(city="Denver"),
            {
                "selected": True,
                "panel": _panel(city="", mixed=("city",)),
                "pending": {
                    "lat": 39.7392,
                    "lon": -104.9903,
                    "altitude": 1609,
                    "city": "Aurora",
                    "state": "Colorado",
                    "country": "United States",
                    "country_code": "US",
                    "sublocation": "",
                    "reverse_error": None,
                    "elevation_error": None,
                },
            },
        )
        self.assertTrue(decision["unsaved"])
        self.assertEqual(decision["kind"], "unsaved")

    def test_failed_clear_of_elevation_or_heading_stays_unsaved(self):
        decision = self.decide(
            _photo(),
            {
                "selected": False,
                "pending": {
                    "coordinates": "39.739200, -104.990300",
                    "altitude": "",
                    "heading": "",
                    "city": "Denver",
                    "state": "Colorado",
                    "country": "United States",
                    "country_code": "US",
                    "sublocation": "",
                },
            },
        )
        self.assertTrue(decision["unsaved"])
        self.assertEqual(decision["kind"], "unsaved")

    def test_failed_write_snapshot_stays_unsaved(self):
        decision = self.decide(
            _photo(),
            {
                "selected": False,
                "pending": {
                    "coordinates": "39.739200, -104.990300",
                    "altitude": "1609",
                    "heading": "90",
                    "city": "Boulder",
                    "state": "Colorado",
                    "country": "United States",
                    "country_code": "US",
                    "sublocation": "",
                },
            },
        )
        self.assertTrue(decision["unsaved"])
        self.assertEqual(decision["kind"], "unsaved")

    def test_matching_pending_write_is_saved(self):
        decision = self.decide(
            _photo(),
            {
                "selected": False,
                "pending": {
                    "lat": 39.7392,
                    "lon": -104.9903,
                    "altitude": 1609,
                    "heading": 90,
                    "city": "Denver",
                    "state": "Colorado",
                    "country": "United States",
                    "country_code": "US",
                    "sublocation": "",
                },
            },
        )
        self.assertFalse(decision["unsaved"])
        self.assertEqual(decision["kind"], "saved")

    def test_unselected_photo_ignores_another_photos_panel(self):
        decision = self.decide(
            _photo(),
            {"selected": False, "panel": _panel(city="Boulder", dirty=("city",)), "pending": None},
        )
        self.assertFalse(decision["unsaved"])
        self.assertEqual(decision["kind"], "saved")

    def test_dirty_panel_stays_unsaved_when_overwrite_is_cancelled(self):
        decision = self.decide(
            _photo(),
            {
                "selected": True,
                "panel": _panel(
                    coordinates="40.015000, -105.270500",
                    altitude="1655",
                    heading="180",
                    city="Boulder",
                    dirty=("coordinates", "altitude", "heading", "city"),
                ),
                "pending": None,
            },
        )
        self.assertTrue(decision["unsaved"])
        self.assertEqual(decision["kind"], "unsaved")


class SaveIndicatorUiTests(unittest.TestCase):
    def test_photos_list_uses_save_dots_and_keeps_the_gps_label(self):
        script = APP_JS.read_text(encoding="utf-8")
        css = APP_CSS.read_text(encoding="utf-8")
        html = INDEX.read_text(encoding="utf-8")
        readme = README.read_text(encoding="utf-8")
        self.assertIn('src="/save_state.js"', html)
        self.assertIn("GeoPhotoSave.photoDotKind", script)
        self.assertIn("fillPanel();\n  renderList();", script)
        self.assertIn("pendingPlaces.get(photo.id) || unsavedEdits.get(photo.id)", script)
        self.assertIn("unsavedEdits.delete(id)", script)
        self.assertIn("for (const [id, fields] of intended) unsavedEdits.set(id, fields);", script)
        self.assertIn(
            "if (!selected.has(id)) {\n      selectOnly(id);\n      fillPanel();\n    }\n    event.dataTransfer.setData",
            script,
        )
        self.assertNotIn(
            "if (!selected.has(id)) {\n      selectOnly(id);\n      fillPanel();\n      renderList();",
            script,
        )
        self.assertIn('button.addEventListener("dragend"', script)
        self.assertIn(
            'document.getElementById("confirm").showModal();\n      renderList();',
            script,
        )
        self.assertNotIn(
            'document.getElementById("confirm").showModal();\n      fillPanel();',
            script,
        )
        self.assertIn('kind === "unsaved" ? " unsaved"', script)
        self.assertIn('if (photo.has_gps) bits.push("GPS")', script)
        self.assertIn(".dot.unsaved { background: var(--danger); }", css)
        self.assertIn(".dot.on { background: var(--saved); }", css)
        self.assertNotIn(".inspector .dot", css)
        self.assertIn("Red means that photo has an unsaved edit", readme)
        self.assertIn("Green means the photo is saved and has GPS", readme)
        self.assertIn("muted gray dot means the photo is saved and has no coordinates", readme)
        self.assertIn("The Selection panel does not use this dot", readme)

    def test_theme_dots_keep_palette_colors_when_they_contrast(self):
        readable = readable_palette(
            {
                "background": "#2d353b",
                "foreground": "#d3c6aa",
                "accent": "#7fbbb3",
                "muted": "#859289",
                "red": "#e67e80",
                "green": "#a7c080",
                "selection": "#3d484d",
                "lighter_background": "#343f44",
                "mode": "dark",
            }
        )
        self.assertEqual(readable["dot_red"], "#e67e80")
        self.assertEqual(readable["dot_green"], "#a7c080")
        for color in (readable["dot_red"], readable["dot_green"]):
            self.assertGreaterEqual(_contrast(color, readable["background"]), MIN_DOT_CONTRAST)
            self.assertGreaterEqual(_contrast(color, readable["selection"]), MIN_DOT_CONTRAST)
            self.assertGreaterEqual(_contrast(color, readable["lighter_background"]), MIN_DOT_CONTRAST)

    def test_older_palette_uses_color1_and_color2_for_dots(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "colors.toml"
            path.write_text(
                "\n".join(
                    [
                        'background = "#1a1b26"',
                        'foreground = "#c0caf5"',
                        'accent = "#7aa2f7"',
                        'color1 = "#f7768e"',
                        'color2 = "#9ece6a"',
                        'mode = "dark"',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"GEOPHOTO_COLORS": str(path)}):
                palette = load_palette()
                readable = readable_palette(palette)
        self.assertNotIn("red", palette)
        self.assertNotIn("green", palette)
        self.assertEqual(readable["dot_red"], "#f7768e")
        self.assertEqual(readable["dot_green"], "#9ece6a")

    def test_low_contrast_theme_dots_are_replaced(self):
        readable = readable_palette(
            {
                "background": "#2d353b",
                "foreground": "#d3c6aa",
                "accent": "#7fbbb3",
                "red": "#2f383e",
                "green": "#314038",
                "selection": "#3d484d",
                "lighter_background": "#343f44",
                "mode": "dark",
            }
        )
        self.assertNotEqual(readable["dot_red"], "#2f383e")
        self.assertNotEqual(readable["dot_green"], "#314038")
        for color in (readable["dot_red"], readable["dot_green"]):
            self.assertGreaterEqual(_contrast(color, readable["background"]), MIN_DOT_CONTRAST)
            self.assertGreaterEqual(_contrast(color, readable["selection"]), MIN_DOT_CONTRAST)

    def test_server_serves_the_save_state_script(self):
        httpd, url = serve()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        import threading

        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        with urllib.request.urlopen(url.rstrip("/") + "/save_state.js", timeout=5) as response:
            body = response.read().decode()
        self.assertIn("photoDotKind", body)
        page = urllib.request.urlopen(url, timeout=5).read().decode()
        self.assertIn("/save_state.js", page)


if __name__ == "__main__":
    unittest.main()
