# SPDX-License-Identifier: BSD-2-Clause
import os
import time
import types
import unittest
import unittest.mock

from snapbtrex.operations import FakeOperations, Operations, timef, timestamp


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


def snapshots(count, start=1700000000, step=3600):
    """count snapshot names, one per step seconds"""
    return {Operations.datestamp(start + i * step): 1 for i in range(count)}


def cleanup(dirs, **targets):
    values = {
        "keep_backups": 1,
        "keep_latest": False,
        "target_freespace": None,
        "target_backups": None,
        "max_age": None,
    }
    values.update(targets)
    ops = FakeOperations(path="/snaps", dirs=dict(dirs), space=0)
    ops.cleandir(types.SimpleNamespace(**values))
    return sorted(ops.dirs)


class TestCleanup(unittest.TestCase):
    def test_target_backups(self):
        dirs = snapshots(10)
        left = cleanup(dirs, target_backups=4)
        self.assertEqual(len(left), 4)
        # the newest snapshot is always kept
        self.assertEqual(left[-1], max(dirs))

    def test_keep_latest(self):
        dirs = snapshots(10)
        left = cleanup(dirs, target_backups=3, keep_latest=True)
        self.assertEqual(left, sorted(dirs)[-3:])

    def test_keep_latest_wins_over_max_age(self):
        dirs = snapshots(10)
        left = cleanup(dirs, target_backups=3, keep_latest=True, max_age=1)
        self.assertEqual(left, sorted(dirs)[-3:])

    def test_max_age_deletes_old_ones_first(self):
        now = int(time.time())
        old = snapshots(3, start=now - 100 * 86400, step=60)
        new = snapshots(3, start=now - 3600, step=60)
        left = cleanup({**old, **new}, target_backups=3, max_age=30 * 86400)
        self.assertEqual(left, sorted(new))

    def test_keep_backups_is_lower_bound(self):
        dirs = snapshots(10)
        left = cleanup(dirs, target_backups=2, keep_backups=5)
        self.assertEqual(len(left), 5)


if __name__ == "__main__":
    unittest.main()
