# SPDX-License-Identifier: BSD-2-Clause
import contextlib
import fcntl
import os
import stat
import tempfile
import time
import types
import unittest
import unittest.mock

from snapbtrex.config import LocalTarget, Receive, RemoteTarget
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

    def test_no_snapshots_is_fine(self):
        self.assertEqual(cleanup({}, target_backups=2), [])
        self.assertEqual(cleanup({}, target_freespace=1), [])

    def test_keep_backups_is_lower_bound(self):
        dirs = snapshots(10)
        left = cleanup(dirs, target_backups=2, keep_backups=5)
        self.assertEqual(len(left), 5)


A, B, C, D = (f"2024010{i}-000000" for i in range(1, 5))


class Recorder(Operations):
    """Records commands; local snapshots in a list, remote ones answer list.
    on_receive(dir) plays btrfs receive into dir; deleting a snapshot that
    exists as a directory removes it. A directory without write permission
    stands for a read-only, completely received snapshot."""

    def __init__(self, local=(), remote=(), on_receive=None):
        super().__init__(path="/snaps")
        self.local = list(local)
        self.remote = list(remote)
        self.on_receive = on_receive
        self.calls = []
        self.pass_fds = []

    def listdir(self):
        return list(self.local)

    @staticmethod
    def complete(snapshot):
        # the mode, not os.access: root may write to anything
        return not os.stat(snapshot).st_mode & stat.S_IWUSR

    def check_call(self, args, dry_safe=False, pass_fds=()):
        self.calls.append(args)
        self.pass_fds.append(pass_fds)
        if args[0] == "ssh" and " list " in args[-1]:
            return "\n".join([*self.remote, "lost+found", "some log line"])
        if args[:2] == ["btrfs", "receive"] and self.on_receive:
            self.on_receive(args[-1])
        if args[:3] == ["btrfs", "subvolume", "delete"] and os.path.isdir(args[-1]):
            os.rmdir(args[-1])
        return ""

    def pipe(self, send_args, receive_args, rate_limit=0, pass_fds=()):
        self.calls.append((send_args, receive_args, rate_limit))
        self.pass_fds.append(pass_fds)
        if self.on_receive:
            self.on_receive(receive_args[-1])

    def sends(self):
        """(snapshot, parent) of each btrfs send"""
        out = []
        for call in self.calls:
            if isinstance(call, tuple):
                send = call[0]
                parent = send[send.index("-p") + 1] if "-p" in send else None
                out.append(
                    (os.path.basename(send[-1]), parent and os.path.basename(parent))
                )
        return out


class TestRemote(unittest.TestCase):
    target = RemoteTarget(host="h", name="home", user="snapbtr", rate_limit=1000)

    def test_ssh_args(self):
        self.assertEqual(
            Operations.ssh_args(RemoteTarget(host="h", name="x"), "ls", "/a b"),
            ["ssh", "-o", "BatchMode=yes", "-p", "22", "h", "ls '/a b'"],
        )
        target = RemoteTarget(
            host="h",
            name="x",
            user="u",
            port=2222,
            identity_file="/k",
            ssh_options=("A=1", "B=2"),
        )
        self.assertEqual(
            Operations.ssh_args(target, "x"),
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "IdentitiesOnly=yes",
                "-i",
                "/k",
                "-o",
                "A=1",
                "-o",
                "B=2",
                "-p",
                "2222",
                "u@h",
                "x",
            ],
        )

    def test_remote_snapbtrex(self):
        self.assertEqual(
            Operations.remote_snapbtrex(self.target, "list", "home"),
            ["sudo", "-n", "snapbtrex", "list", "home"],
        )
        root = RemoteTarget(host="h", name="home", user="root", remote_command="/x")
        self.assertEqual(
            Operations.remote_snapbtrex(root, "list", "home"), ["/x", "list", "home"]
        )

    def test_remote_list_skips_other_lines(self):
        ops = Recorder(remote=[A, B])
        self.assertEqual(ops.remote_list(self.target), [A, B])
        self.assertEqual(ops.calls[0][-1], "sudo -n snapbtrex list home")

    def test_transfer_from_newest_common(self):
        ops = Recorder(local=[A, B, C, D], remote=[A, B])
        ops.transfer(self.target)
        self.assertEqual(ops.sends(), [(C, B), (D, C)])
        _, receive, rate = ops.calls[-1]
        self.assertEqual(receive[-2:], ["snapbtr@h", "sudo -n snapbtrex receive home"])
        self.assertEqual(rate, 1000)

    def test_transfer_without_common(self):
        ops = Recorder(local=[A, B, C], remote=[])
        ops.transfer(self.target)
        self.assertEqual(ops.sends(), [(A, None), (B, A), (C, B)])

    def test_transfer_nothing_new(self):
        ops = Recorder(local=[A, B], remote=[A, B, C])
        ops.transfer(self.target)
        self.assertEqual(ops.sends(), [])


class TestReceiving(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.join(tmp.name, "backup")
        self.link = os.path.join(tmp.name, "current")
        os.mkdir(self.dir)

    def have(self, *names, complete=True):
        """snapshots in the directory, read-only if complete"""
        for name in names:
            os.mkdir(os.path.join(self.dir, name), 0o555 if complete else 0o755)

    def contents(self):
        return sorted(os.listdir(self.dir))

    def deleted(self, ops):
        return [
            os.path.basename(c[-1])
            for c in ops.calls
            if isinstance(c, list) and c[:3] == ["btrfs", "subvolume", "delete"]
        ]

    def test_sync_local(self):
        self.have(A)
        pending = [B, C]
        ops = Recorder(local=[A, B, C], on_receive=lambda _: self.have(pending.pop(0)))
        ops.sync_local(LocalTarget(self.dir, keep=2, link=self.link))
        self.assertEqual(ops.sends(), [(B, A), (C, B)])
        self.assertEqual(ops.calls[0][1], ["btrfs", "receive", self.dir])
        self.assertEqual(os.readlink(self.link), os.path.join(self.dir, C))
        # the scoring thins out the middle, the newest always stays
        self.assertEqual(self.deleted(ops), [B])
        self.assertEqual(self.contents(), [A, C])

    def test_sync_local_resends_incomplete(self):
        self.have(A)
        self.have(B, complete=False)  # its receive crashed
        ops = Recorder(local=[A, B], on_receive=lambda _: self.have(B))
        ops.sync_local(LocalTarget(self.dir))
        self.assertEqual(ops.sends(), [(B, A)])
        self.assertEqual(self.deleted(ops), [B])
        self.assertTrue(ops.complete(os.path.join(self.dir, B)))

    def test_receive(self):
        self.have(A, B)
        ops = Recorder(on_receive=lambda _: self.have(C))
        ops.receive(Receive("home", self.dir, keep=2, link=self.link))
        self.assertEqual(ops.calls[0], ["btrfs", "receive", self.dir])
        self.assertEqual(os.readlink(self.link), os.path.join(self.dir, C))
        self.assertEqual(len(self.deleted(ops)), 1)
        self.assertNotIn(C, self.deleted(ops))
        self.assertIn(C, self.contents())

    def test_btrfs_receive_holds_the_lock(self):
        def receive(into):
            (fd,) = ops.pass_fds[-1]
            self.assertEqual(os.fstat(fd).st_ino, os.stat(into).st_ino)
            other = os.open(into, os.O_RDONLY)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(other)
            self.have(C)

        ops = Recorder(on_receive=receive)
        ops.receive(Receive("home", self.dir))
        self.assertEqual(self.contents(), [C])

    def test_concurrent_receive_is_refused(self):
        self.have(B, complete=False)  # being received by the other one
        fd = os.open(self.dir, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        ops = Recorder()
        with self.assertRaisesRegex(RuntimeError, "another receive into .* running"):
            ops.receive(Receive("home", self.dir))
        self.assertEqual(ops.calls, [])
        self.assertEqual(self.contents(), [B])

    def test_leftover_of_interrupted_receive_is_deleted(self):
        self.have(A)
        self.have(B, complete=False)  # no lock: its receive is gone
        ops = Recorder(on_receive=lambda _: self.have(B))
        with self.assertLogs("snapbtrex", "WARNING") as logs:
            ops.receive(Receive("home", self.dir))
        self.assertEqual(ops.calls[0][:3], ["btrfs", "subvolume", "delete"])
        self.assertIn("left over from an interrupted receive", logs.output[0])
        self.assertEqual(self.contents(), [A, B])
        self.assertTrue(ops.complete(os.path.join(self.dir, B)))

    def test_incomplete_snapshots_do_not_count(self):
        self.have(A, B)
        self.have(C, complete=False)  # being received
        ops = Recorder()
        self.assertEqual(sorted(ops.complete_snapshots(self.dir)), [A, B])
        ops.finish(self.dir, keep=1, link=self.link)
        self.assertEqual(os.readlink(self.link), os.path.join(self.dir, B))
        self.assertEqual(self.deleted(ops), [A])

    def test_failed_receive_deletes_incomplete_snapshot(self):
        self.have(A)

        def fail(_):
            self.have(B, complete=False)
            raise RuntimeError("broken stream")

        ops = Recorder(on_receive=fail)
        with self.assertRaisesRegex(RuntimeError, "broken stream"):
            ops.receive(Receive("home", self.dir, link=self.link))
        self.assertEqual(self.deleted(ops), [B])
        self.assertEqual(self.contents(), [A])
        self.assertFalse(os.path.lexists(self.link))

    def test_received_writable_snapshot(self):
        ops = Recorder(on_receive=lambda _: self.have(B, complete=False))
        with self.assertRaisesRegex(RuntimeError, "but it is writable"):
            ops.receive(Receive("home", self.dir))
        self.assertEqual(self.contents(), [])

    def test_receive_other_name(self):
        ops = Recorder(on_receive=lambda _: self.have("etc"))
        with self.assertRaisesRegex(RuntimeError, "etc in .* not a snapshot name"):
            ops.receive(Receive("home", self.dir))

    def test_receive_nothing(self):
        with self.assertRaisesRegex(RuntimeError, "created nothing"):
            Recorder().receive(Receive("home", self.dir))

    def test_receive_into_missing_dir(self):
        ops = Recorder()
        with self.assertRaisesRegex(RuntimeError, "cannot receive into .*nope"):
            ops.receive(Receive("home", os.path.join(self.dir, "nope")))
        self.assertEqual(ops.calls, [])

    def test_thin_out_keeps_newest(self):
        self.have(A, B, C, D)
        ops = Recorder()
        ops.thin_out(self.dir, 1)
        self.assertEqual(sorted(self.deleted(ops)), [A, B, C])

    def test_symlink(self):
        Operations.symlink("/a", self.link)
        Operations.symlink("/b", self.link)
        self.assertEqual(os.readlink(self.link), "/b")
        self.assertEqual(
            sorted(os.listdir(os.path.dirname(self.link))), ["backup", "current"]
        )
        for existing in (self.dir, __file__):
            with (
                self.subTest(existing=existing),
                self.assertRaisesRegex(RuntimeError, "not a symbolic link"),
            ):
                Operations.symlink("/a", existing)

    def test_dry_run_changes_nothing(self):
        self.have(A)
        ops = FakeOperations(path="/snaps", dirs={A: 1, B: 1})
        with contextlib.redirect_stdout(None):
            ops.sync_local(LocalTarget(self.dir, keep=1, link=self.link))
        self.assertFalse(os.path.lexists(self.link))
        self.assertEqual(os.listdir(self.dir), [A])


if __name__ == "__main__":
    unittest.main()
