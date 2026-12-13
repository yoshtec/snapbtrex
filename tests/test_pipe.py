# SPDX-License-Identifier: BSD-2-Clause
import time
import unittest

from snapbtrex.operations import Operations, format_bytes, parse_rate


class TestPipe(unittest.TestCase):
    def setUp(self):
        self.log = []
        self.ops = Operations(path=".", trace=self.log.append)

    def test_copies_data(self):
        total = self.ops.pipe(["head", "-c", "3000000", "/dev/zero"], ["wc", "-c"])
        self.assertEqual(total, 3000000)
        self.assertTrue(any("3000000" in line for line in self.log), self.log)

    def test_failing_sender(self):
        with self.assertRaisesRegex(RuntimeError, "send exit code 1"):
            self.ops.pipe(["false"], ["cat"])

    def test_failing_receiver(self):
        # must not hang although the sender keeps writing
        with self.assertRaisesRegex(RuntimeError, "receive exit code 1"):
            self.ops.pipe(["yes"], ["false"])

    def test_missing_command(self):
        with self.assertRaisesRegex(RuntimeError, "failed"):
            self.ops.pipe(["true"], ["/nonexistent/receive"])
        with self.assertRaisesRegex(RuntimeError, "failed"):
            self.ops.pipe(["/nonexistent/send"], ["cat"])

    def test_rate_limit(self):
        start = time.monotonic()
        total = self.ops.pipe(["head", "-c", "300000", "/dev/zero"], ["cat"], "1m")
        elapsed = time.monotonic() - start
        self.assertEqual(total, 300000)
        # 300000 bytes at 1MiB/s take about 0.29s
        self.assertGreater(elapsed, 0.2)
        self.assertLess(elapsed, 2)

    def test_parse_rate(self):
        self.assertEqual(parse_rate("0"), 0)
        self.assertEqual(parse_rate(0), 0)
        self.assertEqual(parse_rate("100"), 100)
        self.assertEqual(parse_rate("2k"), 2048)
        self.assertEqual(parse_rate("1.5M"), 1572864)
        self.assertEqual(parse_rate("1g"), 1024**3)
        for bad in ["", "abc", "-1", "1x", "1 kb"]:
            with self.subTest(bad=bad):
                self.assertRaises(ValueError, parse_rate, bad)

    def test_format_bytes(self):
        self.assertEqual(format_bytes(0), "0B")
        self.assertEqual(format_bytes(1536), "1.5KiB")
        self.assertEqual(format_bytes(3 * 1024**3), "3.0GiB")


if __name__ == "__main__":
    unittest.main()
