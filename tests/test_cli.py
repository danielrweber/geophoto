import os
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from geophoto.cli import main
from geophoto.clipboard import clipboard_command, copy_text
from geophoto.geocode import Hit


class ClipboardTests(unittest.TestCase):
    def test_linux_uses_wl_copy(self):
        with mock.patch("geophoto.clipboard.sys.platform", "linux"):
            self.assertEqual(clipboard_command(), ["wl-copy"])

    def test_macos_uses_pbcopy(self):
        with mock.patch("geophoto.clipboard.sys.platform", "darwin"):
            self.assertEqual(clipboard_command(), ["pbcopy"])

    def test_copy_writes_only_the_coordinate_string(self):
        with TemporaryDirectory() as temporary:
            program = Path(temporary) / "wl-copy"
            output = Path(temporary) / "copied.txt"
            program.write_text(
                "#!/usr/bin/python3\nimport sys\n"
                f"open({str(output)!r}, 'w', encoding='utf-8').write(sys.stdin.read())\n",
                encoding="utf-8",
            )
            program.chmod(program.stat().st_mode | stat.S_IEXEC)
            with mock.patch.dict(os.environ, {"PATH": temporary}):
                copy_text("13.794185, -88.896530")
            self.assertEqual(output.read_text(encoding="utf-8"), "13.794185, -88.896530")


class CliTests(unittest.TestCase):
    def test_one_shot_prints_and_copies_the_pick(self):
        hits = [
            Hit(13.794185, -88.896530, "El Salvador", "nominatim", "boundary administrative"),
            Hit(13.692940, -89.218191, "San Salvador", "photon", "place city"),
        ]
        with TemporaryDirectory() as temporary:
            program = Path(temporary) / "wl-copy"
            output = Path(temporary) / "copied.txt"
            program.write_text(
                "#!/usr/bin/python3\nimport sys\n"
                f"open({str(output)!r}, 'w', encoding='utf-8').write(sys.stdin.read())\n",
                encoding="utf-8",
            )
            program.chmod(program.stat().st_mode | stat.S_IEXEC)
            with mock.patch.dict(os.environ, {"PATH": temporary, "GEO_THEME": "mono"}):
                with mock.patch("geophoto.cli.lookup") as lookup:
                    lookup.return_value = mock.Mock(hits=hits, provider="osm", requested="auto")
                    code = main(["-n", "2", "-f", "dd", "El Salvador"])
            self.assertEqual(code, 0)
            self.assertEqual(output.read_text(encoding="utf-8"), "13.692940, -89.218191")
            lookup.assert_called_once_with("El Salvador", "auto")


if __name__ == "__main__":
    unittest.main()
