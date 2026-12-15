# SPDX-License-Identifier: BSD-2-Clause
import unittest

from snapbtrex.units import format_bytes, parse_age, parse_rate, parse_size


class TestUnits(unittest.TestCase):
    def check(self, parse, good, bad):
        for value, expected in good.items():
            with self.subTest(value=value):
                self.assertEqual(parse(value), expected)
        for value in bad:
            with self.subTest(value=value):
                self.assertRaises(ValueError, parse, value)

    def test_parse_size(self):
        self.check(
            parse_size,
            {"0": 0, "100": 100, "2k": 2048, "15M": 15 * 1024**2, "1T": 1024**4},
            ["", "M", "2x", "15MB", "1.5M", "-1", " 1"],
        )

    def test_parse_rate(self):
        self.check(
            parse_rate,
            {"0": 0, 0: 0, "100": 100, "2k": 2048, "1.5M": 1572864, "1g": 1024**3},
            ["", "abc", "-1", "1x", "1 kb"],
        )

    def test_parse_age(self):
        self.check(
            parse_age,
            {
                "3600": 3600,
                "30s": 30,
                "5m": 300,
                "12h": 43200,
                "1d": 86400,
                "2w": 1209600,
                "1y": 365 * 86400,
                "1H": 3600,
            },
            ["", "h", "5q", "20 w", "1.5d", "-1"],
        )

    def test_format_bytes(self):
        self.assertEqual(format_bytes(0), "0B")
        self.assertEqual(format_bytes(1536), "1.5KiB")
        self.assertEqual(format_bytes(3 * 1024**3), "3.0GiB")


if __name__ == "__main__":
    unittest.main()
