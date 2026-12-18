import unittest

from geophoto.formats import format_coord


class FormatTests(unittest.TestCase):
    def test_decimal_degrees_are_signed(self):
        self.assertEqual(format_coord(48.858260, 2.294501, "dd"), "48.858260, 2.294501")
        self.assertEqual(format_coord(-33.868820, -70.669300, "dd"), "-33.868820, -70.669300")

    def test_hemisphere_formats(self):
        self.assertEqual(format_coord(48.858260, 2.294501, "ddh"), "48.858260° N, 2.294501° E")
        self.assertEqual(format_coord(48.858260, 2.294501, "dms"), "48°51'29.74\" N, 2°17'40.20\" E")
        self.assertEqual(format_coord(48.858260, 2.294501, "ddm"), "48°51.496' N, 2°17.670' E")
        self.assertIn("S", format_coord(-33.868820, 151.209290, "dms"))
        self.assertIn("W", format_coord(48.0, -2.294501, "ddh"))

    def test_unknown_format(self):
        with self.assertRaises(ValueError):
            format_coord(1, 2, "utm")


if __name__ == "__main__":
    unittest.main()
