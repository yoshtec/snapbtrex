# SPDX-License-Identifier: BSD-2-Clause
import os
import time
import unittest
import unittest.mock

from snapbtrex.operations import Operations, timef, timestamp


class TestSnapshotNames(unittest.TestCase):
    def setUp(self):
        self.tz = os.environ.get("TZ")

    def tearDown(self):
        if self.tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.tz
        time.tzset()

    def test_timestamp_is_utc(self):
        now = int(time.time())
        for tz in ["UTC", "Europe/Berlin", "America/New_York", "Asia/Kolkata"]:
            with self.subTest(tz=tz):
                os.environ["TZ"] = tz
                time.tzset()
                self.assertEqual(timestamp(Operations.datestamp(now)), now)

    def test_not_a_snapshot(self):
        for name in ["lost+found", "README", "2024-01-01", ".snapshot"]:
            with self.subTest(name=name):
                self.assertIsNone(timestamp(name))
                self.assertIsNone(timef(name))

    def test_listdir_skips_other_entries(self):
        ops = Operations(path=".")
        names = ["20240101-120000", "lost+found", "notes.txt"]
        with unittest.mock.patch("os.listdir", return_value=names):
            self.assertEqual(ops.listdir(), ["20240101-120000"])

    def test_ssh_batch_mode(self):
        args = Operations.ssh_args("host", "22", "ls", "-1", "/a b")
        self.assertEqual(
            args, ["ssh", "-o", "BatchMode=yes", "-p", "22", "host", "ls -1 '/a b'"]
        )


if __name__ == "__main__":
    unittest.main()
