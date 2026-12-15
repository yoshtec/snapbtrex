# SPDX-License-Identifier: BSD-2-Clause
import time
import unittest

from snapbtrex.operations import Operations


class TestPipe(unittest.TestCase):
    def setUp(self):
        self.ops = Operations(path=".")

    def test_copies_data(self):
        with self.assertLogs("snapbtrex", "INFO") as logs:
            total = self.ops.pipe(["head", "-c", "3000000", "/dev/zero"], ["wc", "-c"])
        self.assertEqual(total, 3000000)
        # output of the receiver is logged
        self.assertTrue(any("3000000" in line for line in logs.output), logs.output)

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


if __name__ == "__main__":
    unittest.main()
