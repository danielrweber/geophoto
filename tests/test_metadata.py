import json
import os
import shutil
import subprocess
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch
from tempfile import TemporaryDirectory

from PIL import Image

from geophoto.metadata import GeoUpdate, classify, exiftool_bin, read_info, sidecar_path, write_geo
from geophoto.rapidraw_cache import _dms
from geophoto.tagging import PhotoRef, commit, plan_writes


def _jpeg(path: Path) -> None:
    Image.new("RGB", (24, 16), (20, 40, 60)).save(path, "JPEG", quality=85)


def _xmp_fields(path: Path) -> dict:
    completed = subprocess.run(
        [
            exiftool_bin(),
            "-json",
            "-Title",
            "-Description",
            "-Rating",
            "-Pick",
            "-XMP-xmpDM:Pick",
            "-Subject",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(completed.stdout)[0]


class MetadataTests(unittest.TestCase):
    def test_jpeg_round_trip_includes_place_names_and_true_north(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "frame.jpg"
            _jpeg(path)
            changed, warning = write_geo(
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
            self.assertTrue(changed)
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
            self.assertFalse((Path(temporary) / "frame.xmp").exists())
            self.assertFalse((Path(temporary) / "frame.jpg.xmp").exists())

    def test_existing_sidecar_keeps_an_unrelated_tag(self):
        with TemporaryDirectory() as temporary:
            raw = Path(temporary) / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes-stay")
            before = raw.read_bytes()
            sidecar = sidecar_path(raw)
            sidecar.write_text(
                """<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:dc="http://purl.org/dc/elements/1.1/"
    xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/">
   <dc:title><rdf:Alt><rdf:li xml:lang="x-default">Keep this title</rdf:li></rdf:Alt></dc:title>
   <xmp:Rating>4</xmp:Rating>
   <crs:ProcessVersion>11.0</crs:ProcessVersion>
   <crs:Exposure2012>+0.35</crs:Exposure2012>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>
""",
                encoding="utf-8",
            )
            inode = sidecar.stat().st_ino
            write_geo(
                raw,
                GeoUpdate(
                    lat=13.692940,
                    lon=-89.218191,
                    altitude=670,
                    write_altitude=True,
                    heading=84,
                    write_heading=True,
                    city="San Salvador",
                    state="San Salvador",
                    country="El Salvador",
                    country_code="sv",
                    sublocation="Centro",
                ),
            )
            text = sidecar.read_text(encoding="utf-8")
            self.assertEqual(sidecar.stat().st_ino, inode)
            self.assertIn("Keep this title", text)
            self.assertIn("xmp:Rating", text)
            self.assertRegex(text, r"<xmp:Rating>4(?:\.0+)?</xmp:Rating>")
            self.assertIn("crs:ProcessVersion", text)
            self.assertIn("11.0", text)
            self.assertIn("crs:Exposure2012", text)
            self.assertIn("+0.35", text)
            self.assertEqual(raw.read_bytes(), before)
            info = read_info(raw)
            self.assertAlmostEqual(info.lat, 13.692940, places=4)
            self.assertAlmostEqual(info.lon, -89.218191, places=4)
            self.assertAlmostEqual(info.altitude, 670, places=1)
            self.assertAlmostEqual(info.heading, 84, places=1)
            self.assertTrue(str(info.heading_ref).upper().startswith("T"))
            self.assertEqual(info.city, "San Salvador")
            self.assertEqual(info.country_code, "SV")
            write_geo(raw, GeoUpdate(city="Santa Tecla"))
            edited = sidecar.read_text(encoding="utf-8")
            self.assertIn("Keep this title", edited)
            self.assertIn("crs:Exposure2012", edited)
            self.assertIn("+0.35", edited)
            self.assertEqual(read_info(raw).city, "Santa Tecla")
            self.assertAlmostEqual(read_info(raw).lat, 13.692940, places=4)
            self.assertEqual(sidecar.name, "IMG_0001.xmp")
            self.assertFalse((Path(temporary) / "IMG_0001.DNG.xmp").exists())

    def test_rapidraw_sidecar_keeps_title_description_rating_and_pick(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "20261225_151735_L1000300.dng"
            raw.write_bytes(b"raw-bytes-stay")
            sidecar = folder / "20261225_151735_L1000300.xmp"
            sidecar.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="RapidRAW">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    xmlns:xmpDM="http://ns.adobe.com/xmp/1.0/DynamicMedia/"
    xmlns:dc="http://purl.org/dc/elements/1.1/"
    xmp:Rating="4"
    xmpDM:pick="1">
   <dc:title>
    <rdf:Alt>
     <rdf:li xml:lang="x-default">Elliot and Cooper keeping Hallie out.</rdf:li>
    </rdf:Alt>
   </dc:title>
   <dc:description>
    <rdf:Alt>
     <rdf:li xml:lang="x-default">Elliot and Cooper the dog keeping Hallie from going up the stairs with a child gate.</rdf:li>
    </rdf:Alt>
   </dc:description>
   <dc:subject>
    <rdf:Bag>
     <rdf:li>family</rdf:li>
    </rdf:Bag>
   </dc:subject>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
""",
                encoding="utf-8",
            )
            inode = sidecar.stat().st_ino
            write_geo(
                raw,
                GeoUpdate(
                    lat=37.464350,
                    lon=-107.805503,
                    altitude=2161,
                    write_altitude=True,
                    heading=12,
                    write_heading=True,
                    city="La Plata County",
                    state="Colorado",
                    country="United States",
                    country_code="US",
                    sublocation="Durango",
                ),
            )
            self.assertEqual(sidecar_path(raw), sidecar)
            self.assertEqual(sidecar.name, "20261225_151735_L1000300.xmp")
            self.assertTrue(sidecar.is_file())
            self.assertFalse((folder / "20261225_151735_L1000300.dng.xmp").exists())
            self.assertEqual(sidecar.stat().st_ino, inode)
            tags = _xmp_fields(sidecar)
            self.assertEqual(tags.get("Title"), "Elliot and Cooper keeping Hallie out.")
            self.assertIn("child gate", str(tags.get("Description", "")))
            self.assertEqual(str(tags.get("Rating")), "4")
            self.assertIn(str(tags.get("Pick", tags.get("XMP-xmpDM:Pick", ""))), {"1", "1.0"})
            subject = tags.get("Subject")
            if isinstance(subject, list):
                self.assertIn("family", subject)
            else:
                self.assertEqual(subject, "family")
            info = read_info(raw)
            self.assertAlmostEqual(info.lat, 37.464350, places=4)
            self.assertEqual(info.city, "La Plata County")
            self.assertEqual(info.country_code, "US")
            write_geo(raw, GeoUpdate(city="", state="", country="", country_code="", sublocation=""))
            cleared = _xmp_fields(sidecar)
            self.assertEqual(cleared.get("Title"), "Elliot and Cooper keeping Hallie out.")
            self.assertIn("child gate", str(cleared.get("Description", "")))
            self.assertEqual(str(cleared.get("Rating")), "4")
            self.assertIn(str(cleared.get("Pick", cleared.get("XMP-xmpDM:Pick", ""))), {"1", "1.0"})
            self.assertEqual(read_info(raw).city, "")
            self.assertAlmostEqual(read_info(raw).lat, 37.464350, places=4)
            self.assertFalse((folder / "20261225_151735_L1000300.dng.xmp").exists())

    def test_legacy_dng_xmp_is_read_and_left_in_place_on_write(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            donor = folder / "donor.dng"
            donor.write_bytes(b"donor")
            write_geo(
                donor,
                GeoUpdate(lat=40.7, lon=-74.0, city="New York", altitude=10, write_altitude=True),
            )
            legacy = folder / "IMG_0001.DNG.xmp"
            legacy.write_text(sidecar_path(donor).read_text(encoding="utf-8"), encoding="utf-8")
            before = legacy.read_text(encoding="utf-8")
            info = read_info(raw)
            self.assertAlmostEqual(info.lat, 40.7, places=4)
            self.assertEqual(info.city, "New York")
            self.assertFalse(sidecar_path(raw).exists())
            write_geo(raw, GeoUpdate(city="Brooklyn"))
            sidecar = sidecar_path(raw)
            self.assertEqual(sidecar.name, "IMG_0001.xmp")
            self.assertTrue(sidecar.is_file())
            self.assertTrue(legacy.is_file())
            self.assertEqual(legacy.read_text(encoding="utf-8"), before)
            updated = read_info(raw)
            self.assertEqual(updated.city, "Brooklyn")
            self.assertAlmostEqual(updated.lat, 40.7, places=4)

    def test_both_sidecars_edit_photo_xmp_and_leave_legacy_alone(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            sidecar = sidecar_path(raw)
            sidecar.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="RapidRAW">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    xmlns:dc="http://purl.org/dc/elements/1.1/"
    xmp:Rating="2">
   <dc:title><rdf:Alt><rdf:li xml:lang="x-default">Keep this title</rdf:li></rdf:Alt></dc:title>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
""",
                encoding="utf-8",
            )
            donor = folder / "donor.dng"
            donor.write_bytes(b"donor")
            write_geo(donor, GeoUpdate(lat=1.5, lon=2.5, city="Legacy City"))
            legacy = folder / "IMG_0001.DNG.xmp"
            legacy.write_text(sidecar_path(donor).read_text(encoding="utf-8"), encoding="utf-8")
            before = legacy.read_text(encoding="utf-8")
            info = read_info(raw)
            self.assertEqual(info.city, "Legacy City")
            self.assertAlmostEqual(info.lat, 1.5, places=4)
            write_geo(raw, GeoUpdate(city="Rapid City"))
            self.assertTrue(legacy.is_file())
            self.assertEqual(legacy.read_text(encoding="utf-8"), before)
            text = sidecar.read_text(encoding="utf-8")
            self.assertIn("Keep this title", text)
            self.assertEqual(read_info(raw).city, "Rapid City")
            self.assertAlmostEqual(read_info(raw).lat, 1.5, places=4)
            tags = _xmp_fields(sidecar)
            self.assertEqual(tags.get("Title"), "Keep this title")
            self.assertEqual(str(tags.get("Rating")), "2")

    def test_partial_rapidraw_sidecar_keeps_other_location(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            sidecar = folder / "IMG_0001.xmp"
            sidecar.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="RapidRAW">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"
    photoshop:City="Only City"/>
 </rdf:RDF>
</x:xmpmeta>
""",
                encoding="utf-8",
            )
            donor = folder / "donor.dng"
            donor.write_bytes(b"donor")
            write_geo(
                donor,
                GeoUpdate(
                    lat=10,
                    lon=20,
                    altitude=30,
                    write_altitude=True,
                    heading=40,
                    write_heading=True,
                    city="Legacy City",
                    state="Colorado",
                ),
            )
            legacy = folder / "IMG_0001.DNG.xmp"
            legacy.write_text(sidecar_path(donor).read_text(encoding="utf-8"), encoding="utf-8")
            info = read_info(raw)
            self.assertEqual(info.city, "Only City")
            self.assertAlmostEqual(info.lat, 10, places=4)
            self.assertAlmostEqual(info.lon, 20, places=4)
            self.assertAlmostEqual(info.altitude, 30, places=1)
            self.assertAlmostEqual(info.heading, 40, places=1)
            self.assertEqual(info.state, "Colorado")
            write_geo(raw, GeoUpdate(heading=45, write_heading=True))
            kept = read_info(raw)
            self.assertEqual(kept.city, "Only City")
            self.assertAlmostEqual(kept.lat, 10, places=4)
            self.assertAlmostEqual(kept.heading, 45, places=1)
            self.assertTrue(legacy.is_file())

            sidecar.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="RapidRAW">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:exif="http://ns.adobe.com/exif/1.0/">
   <exif:GPSLatitude>11</exif:GPSLatitude>
   <exif:GPSLongitude>21</exif:GPSLongitude>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
""",
                encoding="utf-8",
            )
            gps_only = read_info(raw)
            self.assertAlmostEqual(gps_only.lat, 11, places=4)
            self.assertAlmostEqual(gps_only.lon, 21, places=4)
            self.assertEqual(gps_only.city, "Legacy City")
            self.assertEqual(gps_only.state, "Colorado")

    def test_clearing_the_last_place_field_does_not_restore_legacy_city(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            sidecar = folder / "IMG_0001.xmp"
            sidecar.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="RapidRAW">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"
    photoshop:City="Only City"/>
 </rdf:RDF>
</x:xmpmeta>
""",
                encoding="utf-8",
            )
            donor = folder / "donor.dng"
            donor.write_bytes(b"donor")
            write_geo(donor, GeoUpdate(city="Legacy City"))
            legacy = folder / "IMG_0001.DNG.xmp"
            legacy.write_text(sidecar_path(donor).read_text(encoding="utf-8"), encoding="utf-8")
            self.assertEqual(read_info(raw).city, "Only City")
            write_geo(raw, GeoUpdate(city=""))
            cleared = read_info(raw)
            self.assertEqual(cleared.city, "")
            self.assertTrue(legacy.is_file())
            self.assertIn("Legacy City", legacy.read_text(encoding="utf-8"))

    def test_rating_only_sidecar_keeps_legacy_altitude_and_heading(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            (folder / "IMG_0001.xmp").write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="RapidRAW">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="1"/>
 </rdf:RDF>
</x:xmpmeta>
""",
                encoding="utf-8",
            )
            (folder / "IMG_0001.DNG.xmp").write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:exif="http://ns.adobe.com/exif/1.0/">
   <exif:GPSAltitude>12</exif:GPSAltitude>
   <exif:GPSAltitudeRef>0</exif:GPSAltitudeRef>
   <exif:GPSImgDirection>90</exif:GPSImgDirection>
   <exif:GPSImgDirectionRef>T</exif:GPSImgDirectionRef>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
""",
                encoding="utf-8",
            )
            info = read_info(raw)
            self.assertAlmostEqual(info.altitude, 12, places=1)
            self.assertAlmostEqual(info.heading, 90, places=1)
            self.assertTrue(str(info.heading_ref).upper().startswith("T"))

    def test_exiftool_partial_sidecar_keeps_legacy_location(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            (folder / "IMG_0001.xmp").write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="Image::ExifTool 12.76">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"
    photoshop:City="Only City"/>
 </rdf:RDF>
</x:xmpmeta>
""",
                encoding="utf-8",
            )
            donor = folder / "donor.dng"
            donor.write_bytes(b"donor")
            write_geo(
                donor,
                GeoUpdate(
                    lat=10,
                    lon=20,
                    altitude=30,
                    write_altitude=True,
                    heading=40,
                    write_heading=True,
                    city="Legacy City",
                    state="Colorado",
                ),
            )
            legacy = folder / "IMG_0001.DNG.xmp"
            legacy.write_text(sidecar_path(donor).read_text(encoding="utf-8"), encoding="utf-8")
            info = read_info(raw)
            self.assertEqual(info.city, "Only City")
            self.assertAlmostEqual(info.lat, 10, places=4)
            self.assertAlmostEqual(info.lon, 20, places=4)
            self.assertAlmostEqual(info.altitude, 30, places=1)
            self.assertAlmostEqual(info.heading, 40, places=1)
            self.assertEqual(info.state, "Colorado")
            self.assertTrue(legacy.is_file())

    def test_clearing_an_inherited_city_sticks_when_the_sidecar_would_not_change(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            sidecar = folder / "IMG_0001.xmp"
            sidecar.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="RapidRAW">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="1"/>
 </rdf:RDF>
</x:xmpmeta>
""",
                encoding="utf-8",
            )
            donor = folder / "donor.dng"
            donor.write_bytes(b"donor")
            write_geo(donor, GeoUpdate(city="Legacy City"))
            legacy = folder / "IMG_0001.DNG.xmp"
            legacy.write_text(sidecar_path(donor).read_text(encoding="utf-8"), encoding="utf-8")
            self.assertEqual(read_info(raw).city, "Legacy City")
            write_geo(raw, GeoUpdate(city=""))
            cleared = read_info(raw)
            self.assertEqual(cleared.city, "")
            self.assertIn("Legacy City", legacy.read_text(encoding="utf-8"))
            self.assertTrue(sidecar.is_file())
            self.assertIn("Rating", sidecar.read_text(encoding="utf-8"))
            self.assertEqual(str(_xmp_fields(sidecar).get("Rating")), "1")

    def test_clearing_an_inherited_city_creates_photo_xmp_when_none_exists(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            donor = folder / "donor.dng"
            donor.write_bytes(b"donor")
            write_geo(donor, GeoUpdate(city="Legacy City"))
            legacy = folder / "IMG_0001.DNG.xmp"
            before = sidecar_path(donor).read_text(encoding="utf-8")
            legacy.write_text(before, encoding="utf-8")
            self.assertFalse(sidecar_path(raw).exists())
            self.assertEqual(read_info(raw).city, "Legacy City")
            write_geo(raw, GeoUpdate(city=""))
            sidecar = sidecar_path(raw)
            self.assertTrue(sidecar.is_file())
            self.assertEqual(sidecar.name, "IMG_0001.xmp")
            self.assertEqual(read_info(raw).city, "")
            self.assertTrue(legacy.is_file())
            self.assertEqual(legacy.read_text(encoding="utf-8"), before)

    def test_clearing_inherited_altitude_and_heading_sticks(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            (folder / "IMG_0001.xmp").write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="RapidRAW">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="1"/>
 </rdf:RDF>
</x:xmpmeta>
""",
                encoding="utf-8",
            )
            donor = folder / "donor.dng"
            donor.write_bytes(b"donor")
            write_geo(donor, GeoUpdate(altitude=12, write_altitude=True, heading=90, write_heading=True))
            legacy = folder / "IMG_0001.DNG.xmp"
            legacy.write_text(sidecar_path(donor).read_text(encoding="utf-8"), encoding="utf-8")
            before = read_info(raw)
            self.assertAlmostEqual(before.altitude, 12, places=1)
            self.assertAlmostEqual(before.heading, 90, places=1)
            write_geo(raw, GeoUpdate(clear_altitude=True, clear_heading=True))
            cleared = read_info(raw)
            self.assertIsNone(cleared.altitude)
            self.assertIsNone(cleared.heading)
            self.assertTrue(legacy.is_file())
            self.assertEqual(str(_xmp_fields(folder / "IMG_0001.xmp").get("Rating")), "1")

    def test_later_write_keeps_a_previously_cleared_inherited_city(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            sidecar = folder / "IMG_0001.xmp"
            sidecar.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="RapidRAW">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    xmlns:dc="http://purl.org/dc/elements/1.1/"
    xmp:Rating="3">
   <dc:title><rdf:Alt><rdf:li xml:lang="x-default">Keep this title</rdf:li></rdf:Alt></dc:title>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
""",
                encoding="utf-8",
            )
            donor = folder / "donor.dng"
            donor.write_bytes(b"donor")
            write_geo(donor, GeoUpdate(lat=10, lon=20, city="Legacy City"))
            legacy = folder / "IMG_0001.DNG.xmp"
            legacy.write_text(sidecar_path(donor).read_text(encoding="utf-8"), encoding="utf-8")
            write_geo(raw, GeoUpdate(city=""))
            self.assertEqual(read_info(raw).city, "")
            write_geo(raw, GeoUpdate(heading=45, write_heading=True))
            later = read_info(raw)
            self.assertEqual(later.city, "")
            self.assertAlmostEqual(later.heading, 45, places=1)
            self.assertAlmostEqual(later.lat, 10, places=4)
            self.assertTrue(legacy.is_file())
            tags = _xmp_fields(sidecar)
            self.assertEqual(tags.get("Title"), "Keep this title")
            self.assertEqual(str(tags.get("Rating")), "3")

    def test_whitespace_place_clear_sticks_when_the_city_was_inherited(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            (folder / "IMG_0001.xmp").write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="RapidRAW">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="1"/>
 </rdf:RDF>
</x:xmpmeta>
""",
                encoding="utf-8",
            )
            donor = folder / "donor.dng"
            donor.write_bytes(b"donor")
            write_geo(donor, GeoUpdate(city="Legacy City"))
            legacy = folder / "IMG_0001.DNG.xmp"
            legacy.write_text(sidecar_path(donor).read_text(encoding="utf-8"), encoding="utf-8")
            write_geo(raw, GeoUpdate(city="   "))
            self.assertEqual(read_info(raw).city, "")
            self.assertTrue(legacy.is_file())
            self.assertEqual(str(_xmp_fields(folder / "IMG_0001.xmp").get("Rating")), "1")

    def test_utf16_sidecar_can_persist_an_inherited_city_clear(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            sidecar = folder / "IMG_0001.xmp"
            sidecar.write_bytes(
                """<?xml version="1.0" encoding="UTF-16"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="RapidRAW">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="2"/>
 </rdf:RDF>
</x:xmpmeta>
""".encode("utf-16")
            )
            donor = folder / "donor.dng"
            donor.write_bytes(b"donor")
            write_geo(donor, GeoUpdate(city="Legacy City"))
            legacy = folder / "IMG_0001.DNG.xmp"
            legacy.write_text(sidecar_path(donor).read_text(encoding="utf-8"), encoding="utf-8")
            write_geo(raw, GeoUpdate(city=""))
            self.assertEqual(read_info(raw).city, "")
            self.assertTrue(legacy.is_file())
            self.assertEqual(str(_xmp_fields(sidecar).get("Rating")), "2")

    def test_default_rdf_namespace_sidecar_can_persist_an_inherited_city_clear(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            sidecar = folder / "IMG_0001.xmp"
            sidecar.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="RapidRAW">
 <RDF xmlns="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <Description about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="4"/>
 </RDF>
</x:xmpmeta>
""",
                encoding="utf-8",
            )
            donor = folder / "donor.dng"
            donor.write_bytes(b"donor")
            write_geo(donor, GeoUpdate(city="Legacy City"))
            legacy = folder / "IMG_0001.DNG.xmp"
            legacy.write_text(sidecar_path(donor).read_text(encoding="utf-8"), encoding="utf-8")
            write_geo(raw, GeoUpdate(city=""))
            self.assertEqual(read_info(raw).city, "")
            self.assertTrue(legacy.is_file())
            text = sidecar.read_text(encoding="utf-8")
            self.assertIn('xmp:Rating="4"', text)
            ET.fromstring(text)

    def test_jpeg_geotag_keeps_unrelated_exif(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "frame.jpg"
            _jpeg(path)
            subprocess.run(
                [exiftool_bin(), "-overwrite_original_in_place", "-Artist=Ada Lovelace", "-Copyright=Keep me", str(path)],
                check=True,
                capture_output=True,
                text=True,
            )
            write_geo(path, GeoUpdate(lat=13.7, lon=-89.2, city="San Salvador", country="El Salvador"))
            completed = subprocess.run(
                [exiftool_bin(), "-json", "-Artist", "-Copyright", str(path)],
                check=True,
                capture_output=True,
                text=True,
            )
            tags = json.loads(completed.stdout)[0]
            self.assertEqual(tags["Artist"], "Ada Lovelace")
            self.assertEqual(tags["Copyright"], "Keep me")
            info = read_info(path)
            self.assertAlmostEqual(info.lat, 13.7, places=4)
            self.assertEqual(info.city, "San Salvador")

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
            self.assertEqual(sidecar.name, "IMG_0001.xmp")
            self.assertTrue(sidecar.is_file())
            self.assertFalse((Path(temporary) / "IMG_0001.DNG.xmp").exists())
            info = read_info(raw)
            self.assertAlmostEqual(info.lat, 13.794185, places=5)
            self.assertAlmostEqual(info.lon, -88.896530, places=5)
            self.assertEqual(info.city, "San Salvador")
            self.assertEqual(info.country, "El Salvador")
            self.assertEqual(classify(raw), "raw")

    def test_camera_raw_with_no_sidecar_creates_rapidraw_photo_xmp(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "20261225_151735_L1000300.dng"
            raw.write_bytes(b"camera-dng-with-no-xmp")
            before = raw.read_bytes()
            self.assertEqual(list(folder.glob("*.xmp")), [])
            write_geo(
                raw,
                GeoUpdate(
                    lat=37.464350,
                    lon=-107.805503,
                    altitude=2161,
                    write_altitude=True,
                    heading=12,
                    write_heading=True,
                    city="La Plata County",
                    state="Colorado",
                    country="United States",
                    country_code="US",
                    sublocation="Durango",
                ),
            )
            sidecar = folder / "20261225_151735_L1000300.xmp"
            self.assertEqual(sidecar_path(raw), sidecar)
            self.assertTrue(sidecar.is_file())
            self.assertFalse((folder / "20261225_151735_L1000300.dng.xmp").exists())
            self.assertEqual([path.name for path in folder.glob("*.xmp")], [sidecar.name])
            self.assertEqual(raw.read_bytes(), before)
            text = sidecar.read_text(encoding="utf-8")
            self.assertIn("x:xmpmeta", text)
            self.assertIn("rdf:RDF", text)
            self.assertIn("GPSLatitude", text)
            self.assertIn("La Plata County", text)
            self.assertIn("Colorado", text)
            self.assertIn("United States", text)
            completed = subprocess.run(
                [
                    exiftool_bin(),
                    "-json",
                    "-GPSLatitude",
                    "-GPSLongitude",
                    "-GPSAltitude",
                    "-City",
                    "-State",
                    "-Country",
                    "-CountryCode",
                    "-Location",
                    str(sidecar),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            tags = json.loads(completed.stdout)[0]
            self.assertIn("GPSLatitude", tags)
            self.assertIn("GPSLongitude", tags)
            self.assertEqual(tags.get("City"), "La Plata County")
            self.assertEqual(tags.get("State"), "Colorado")
            self.assertEqual(tags.get("Country"), "United States")
            self.assertEqual(tags.get("CountryCode"), "US")
            info = read_info(raw)
            self.assertAlmostEqual(info.lat, 37.464350, places=4)
            self.assertAlmostEqual(info.lon, -107.805503, places=4)
            self.assertAlmostEqual(info.altitude, 2161, places=1)
            self.assertAlmostEqual(info.heading, 12, places=1)
            self.assertEqual(info.city, "La Plata County")
            self.assertEqual(info.state, "Colorado")
            self.assertEqual(info.country, "United States")
            self.assertEqual(info.country_code, "US")
            self.assertEqual(info.sublocation, "Durango")
            inode = sidecar.stat().st_ino
            write_geo(raw, GeoUpdate(city="Durango"))
            self.assertEqual(sidecar.stat().st_ino, inode)
            self.assertFalse((folder / "20261225_151735_L1000300.dng.xmp").exists())
            self.assertEqual(read_info(raw).city, "Durango")
            self.assertAlmostEqual(read_info(raw).lat, 37.464350, places=4)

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
            changed, _warning = write_geo(path, GeoUpdate(clear_heading=True))
            self.assertTrue(changed)
            info = read_info(path)
            self.assertIsNone(info.heading)
            self.assertAlmostEqual(info.lat, 10, places=5)
            again, _warning = write_geo(path, GeoUpdate(clear_heading=True))
            self.assertTrue(again)

    def test_jpeg_does_not_read_a_raw_sidecar_with_the_same_stem(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            jpeg = folder / "IMG_0001.JPG"
            _jpeg(jpeg)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            write_geo(raw, GeoUpdate(lat=13.7, lon=-89.2, city="San Salvador"))
            shared = folder / "IMG_0001.xmp"
            self.assertTrue(shared.is_file())
            info = read_info(jpeg)
            self.assertFalse(info.has_gps)
            self.assertEqual(info.city, "")

    def test_embedded_jpeg_wins_over_a_stale_sidecar(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            jpeg = folder / "frame.jpg"
            _jpeg(jpeg)
            write_geo(jpeg, GeoUpdate(lat=10, lon=20, city="Embedded"))
            stale = folder / "frame.jpg.xmp"
            raw = folder / "other.dng"
            raw.write_bytes(b"raw")
            write_geo(raw, GeoUpdate(lat=1, lon=2, city="Sidecar"))
            stale.write_text(sidecar_path(raw).read_text(encoding="utf-8"), encoding="utf-8")
            self.assertFalse((folder / "frame.xmp").exists())
            info = read_info(jpeg)
            self.assertAlmostEqual(info.lat, 10, places=5)
            self.assertEqual(info.city, "Embedded")
            write_geo(jpeg, GeoUpdate(city=""))
            self.assertEqual(read_info(jpeg).city, "")

    def test_raw_city_edit_keeps_a_magnetic_heading(self):
        with TemporaryDirectory() as temporary:
            raw = Path(temporary) / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            write_geo(
                raw,
                GeoUpdate(lat=1, lon=2, heading=90, write_heading=True, heading_ref="M", city="First"),
            )
            write_geo(raw, GeoUpdate(city="Later"))
            info = read_info(raw)
            self.assertEqual(info.city, "Later")
            self.assertAlmostEqual(info.heading, 90, places=2)
            self.assertTrue(str(info.heading_ref).upper().startswith("M"))

    def test_raw_clear_and_partial_edit_keep_the_sidecar_complete(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / "IMG_0001.DNG"
            raw.write_bytes(b"raw-bytes")
            legacy = folder / "IMG_0001.xmp"
            donor = folder / "donor.dng"
            donor.write_bytes(b"donor")
            write_geo(donor, GeoUpdate(lat=40.7, lon=-74.0, city="New York", altitude=10, write_altitude=True))
            legacy.write_text(sidecar_path(donor).read_text(encoding="utf-8"), encoding="utf-8")
            write_geo(raw, GeoUpdate(heading=180, write_heading=True))
            info = read_info(raw)
            self.assertAlmostEqual(info.lat, 40.7, places=4)
            self.assertAlmostEqual(info.heading, 180, places=2)
            self.assertEqual(info.city, "New York")
            write_geo(raw, GeoUpdate(city="", sublocation=""))
            cleared = read_info(raw)
            self.assertEqual(cleared.city, "")
            self.assertAlmostEqual(cleared.lat, 40.7, places=4)
            self.assertAlmostEqual(cleared.heading, 180, places=2)

    def test_jpeg_write_updates_an_existing_rapidraw_cache(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            path = folder / "frame.jpg"
            _jpeg(path)
            sidecar = folder / "frame.xmp"
            sidecar.write_text("keep this xmp\n", encoding="utf-8")
            cache = folder / "frame.jpg.rrdata"
            cache.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "rating": 5,
                        "flag": "pick",
                        "title": "Keep this title",
                        "caption": "Keep this caption",
                        "tags": ["user:keep"],
                        "exif": {
                            "Make": "SONY",
                            "Model": "ILCE-7RM5",
                            "DateTimeOriginal": "2023:09:12 12:22:03",
                        },
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            os.chmod(cache, 0o600)
            write_geo(
                path,
                GeoUpdate(
                    lat=-77.956086,
                    lon=166.757097,
                    altitude=9,
                    write_altitude=True,
                    city="Phoenix Airfield",
                    country="Antarctica",
                    country_code="AQ",
                ),
            )
            payload = json.loads(cache.read_text(encoding="utf-8"))
            self.assertEqual(payload["rating"], 5)
            self.assertEqual(payload["flag"], "pick")
            self.assertEqual(payload["title"], "Keep this title")
            self.assertEqual(payload["caption"], "Keep this caption")
            self.assertEqual(payload["tags"], ["user:keep"])
            self.assertEqual(payload["exif"]["Make"], "SONY")
            self.assertEqual(payload["exif"]["Model"], "ILCE-7RM5")
            self.assertEqual(payload["exif"]["GPSLatitudeRef"], "S")
            self.assertEqual(payload["exif"]["GPSLongitudeRef"], "E")
            self.assertIn("deg", payload["exif"]["GPSLatitude"])
            self.assertIn("min", payload["exif"]["GPSLatitude"])
            self.assertIn("sec", payload["exif"]["GPSLatitude"])
            self.assertAlmostEqual(payload["gps"]["lat"], -77.956086, places=6)
            self.assertAlmostEqual(payload["gps"]["lon"], 166.757097, places=6)
            self.assertEqual(payload["gps"]["alt"], 9)
            self.assertEqual(payload["location"]["city"], "Phoenix Airfield")
            self.assertEqual(payload["location"]["country"], "Antarctica")
            self.assertEqual(payload["location"]["country_code"], "AQ")
            self.assertEqual(payload["exif"]["City"], "Phoenix Airfield")
            self.assertEqual(cache.stat().st_mode & 0o777, 0o600)
            self.assertEqual(sidecar.read_text(encoding="utf-8"), "keep this xmp\n")
            self.assertEqual(list(folder.glob("*.tmp")), [])

    def test_jpeg_write_does_not_create_a_rapidraw_cache(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            path = folder / "frame.jpg"
            _jpeg(path)
            write_geo(path, GeoUpdate(lat=-77.956086, lon=166.757097, city="Phoenix Airfield"))
            self.assertFalse((folder / "frame.jpg.rrdata").exists())
            self.assertEqual(list(folder.glob("*.rrdata")), [])

    def test_heic_write_updates_an_existing_rapidraw_cache(self):
        if shutil.which("heif-enc") is None:
            self.skipTest("heif-enc is needed to make a HEIC")
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            source = folder / "source.jpg"
            _jpeg(source)
            path = folder / "frame.heic"
            encoded = subprocess.run(
                ["heif-enc", "-q", "80", str(source), "-o", str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
            if encoded.returncode != 0 or not path.is_file():
                self.skipTest("this libheif build cannot encode a HEIC")
            cache = folder / "frame.heic.rrdata"
            cache.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "rating": 3,
                        "exif": {"Make": "Apple", "Model": "iPhone"},
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            write_geo(
                path,
                GeoUpdate(
                    lat=-77.956086,
                    lon=166.757097,
                    city="Phoenix Airfield",
                    country="Antarctica",
                    country_code="AQ",
                ),
            )
            payload = json.loads(cache.read_text(encoding="utf-8"))
            self.assertEqual(payload["rating"], 3)
            self.assertEqual(payload["exif"]["Make"], "Apple")
            self.assertEqual(payload["exif"]["GPSLatitudeRef"], "S")
            self.assertEqual(payload["exif"]["GPSLongitudeRef"], "E")
            self.assertAlmostEqual(payload["gps"]["lat"], -77.956086, places=6)
            self.assertEqual(payload["location"]["city"], "Phoenix Airfield")

    def test_tiff_write_leaves_a_rapidraw_cache_alone(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            path = folder / "frame.tif"
            Image.new("RGB", (24, 16), (20, 40, 60)).save(path, "TIFF")
            cache = folder / "frame.tif.rrdata"
            original = {
                "version": 1,
                "rating": 2,
                "exif": {"Make": "SONY"},
            }
            cache.write_text(json.dumps(original, indent=2) + "\n", encoding="utf-8")
            write_geo(path, GeoUpdate(lat=1.5, lon=2.5, city="Keep cache"))
            self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), original)

    def test_jpeg_write_succeeds_when_the_rapidraw_cache_cannot_be_updated(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            path = folder / "frame.jpg"
            _jpeg(path)
            cache = folder / "frame.jpg.rrdata"
            cache.write_text(json.dumps({"version": 1, "exif": {"Make": "SONY"}}, indent=2) + "\n", encoding="utf-8")
            with patch("geophoto.rapidraw_cache.refresh_rrdata", side_effect=OSError("cache is busy")):
                changed, warning = write_geo(path, GeoUpdate(lat=-77.956086, lon=166.757097, city="Phoenix Airfield"))
            self.assertTrue(changed)
            self.assertIsNotNone(warning)
            self.assertIn("RapidRAW cache", warning)
            info = read_info(path)
            self.assertAlmostEqual(info.lat, -77.956086, places=5)
            self.assertEqual(info.city, "Phoenix Airfield")
            self.assertEqual(json.loads(cache.read_text(encoding="utf-8"))["exif"], {"Make": "SONY"})

    def test_jpeg_write_does_not_invent_a_partial_exif_cache(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            path = folder / "frame.jpg"
            _jpeg(path)
            cache = folder / "frame.jpg.rrdata"
            cache.write_text(json.dumps({"version": 1, "rating": 4}, indent=2) + "\n", encoding="utf-8")
            write_geo(
                path,
                GeoUpdate(
                    lat=-77.956086,
                    lon=166.757097,
                    city="Phoenix Airfield",
                    country="Antarctica",
                    country_code="AQ",
                ),
            )
            payload = json.loads(cache.read_text(encoding="utf-8"))
            self.assertEqual(payload["rating"], 4)
            self.assertNotIn("exif", payload)
            self.assertAlmostEqual(payload["gps"]["lat"], -77.956086, places=6)
            self.assertEqual(payload["location"]["city"], "Phoenix Airfield")

    def test_dms_carries_rounded_sixty_seconds(self):
        self.assertEqual(_dms(59.99996 / 3600), "0 deg 1 min 0 sec")
        self.assertEqual(_dms((59 * 60 + 59.99996) / 3600), "1 deg 0 min 0 sec")
        self.assertNotIn("60 sec", _dms(59.99996 / 3600))
        self.assertEqual(_dms(-77.956086), "77 deg 57 min 21.9096 sec")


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

    def test_existing_rapidraw_sidecar_is_backed_up_before_the_first_write(self):
        with TemporaryDirectory() as temporary:
            os.environ["GEOPHOTO_BACKUP_DIR"] = temporary + "/backups"
            try:
                raw = Path(temporary) / "IMG_0001.DNG"
                raw.write_bytes(b"raw-bytes")
                sidecar = sidecar_path(raw)
                original = (
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="RapidRAW">\n'
                    '  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
                    '    <rdf:Description rdf:about=""\n'
                    '      xmlns:xmp="http://ns.adobe.com/xap/1.0/"\n'
                    '      xmp:Rating="3"/>\n'
                    "  </rdf:RDF>\n"
                    "</x:xmpmeta>\n"
                )
                sidecar.write_text(original, encoding="utf-8")
                commit(raw, GeoUpdate(lat=1, lon=2, city="First"))
                copies = list(Path(temporary, "backups").rglob("IMG_0001.xmp"))
                self.assertEqual(len(copies), 1)
                self.assertEqual(copies[0].read_text(encoding="utf-8"), original)
                commit(raw, GeoUpdate(lat=3, lon=4, city="Second"))
                again = list(Path(temporary, "backups").rglob("IMG_0001.xmp"))
                self.assertEqual(len(again), 1)
                self.assertEqual(again[0].read_text(encoding="utf-8"), original)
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
