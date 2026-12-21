# SPDX-License-Identifier: BSD-2-Clause

import re
import shlex
import types
import unittest

from snapbtrex import sudoers
from snapbtrex.operations import FakeOperations

PATH = "/mnt/btrfs/.mysnapshots/subvol1/"
SNAP = "/mnt/btrfs/@subvol1/"
REMOTE_DIR = "/mnt/btrfs/.backup/subvol1/"
REMOTE_LINK = "/mnt/btrfs/.backup/current"
SYNC_DIR = "/mnt/archive/subvol1"
BIN = {"btrfs": "/usr/bin/btrfs", "ln": "/usr/bin/ln"}


def args(**kw):
    values = {
        "path": PATH,
        "snap": SNAP,
        "target_freespace": None,
        "target_backups": 3,
        "remote_host": "snapbtr@backuphost",
        "remote_dir": REMOTE_DIR,
        "remote_link": REMOTE_LINK,
        "remote_keep": 2,
        "sync_dir": SYNC_DIR,
        "sync_keep": 2,
        "sudoers_user": "snapbtr",
        "dry_run": False,
        "test": False,
    }
    values.update(kw)
    return types.SimpleNamespace(**values)


class Recorder(FakeOperations):
    """Records the sudo commands of the real operations as (host, argv)"""

    def __init__(self, **kw):
        super().__init__(
            path=PATH,
            dirs={"20101201-000000": 1, "20101201-030000": 1, "20101201-090000": 1},
            space=5,
            **kw,
        )
        self.commands = []

    def check_call(self, args, shell=False, dry_safe=False):
        self._record(args)

    def pipe(self, send_args, receive_args, rate_limit=0):
        self._record(send_args)
        self._record(receive_args)

    def _record(self, argv):
        host = "local"
        if argv[0] == "ssh":
            host, argv = "remote", shlex.split(argv[-1])
        if argv and argv[0] == "sudo":
            self.commands.append((host, argv[1:]))


def parse(rule_lines):
    """sudoers rule lines -> list of (cmd regex, args regex)"""
    out = []
    for line in rule_lines:
        parts = line.split(" ", 4)
        out.append((parts[3], parts[4]))
    return out


def allowed(rules, argv):
    cmd = BIN[argv[0]]
    # sudo matches the arguments as one string, joined by spaces
    arg_str = " ".join(argv[1:])
    return any(re.fullmatch(c, cmd) and re.fullmatch(a, arg_str) for c, a in rules)


class TestSudoers(unittest.TestCase):
    def run_all(self, pa):
        ops = Recorder()
        ops.snap(pa.snap)
        ops.cleandir(
            types.SimpleNamespace(
                keep_backups=1,
                keep_latest=False,
                target_freespace=None,
                target_backups=pa.target_backups,
                max_age=None,
            )
        )
        ops.transfer(pa.remote_host, pa.remote_dir, pa.remote_link, "22", "0")
        ops.remotecleandir(pa.remote_host, pa.remote_dir, pa.remote_keep, "22")
        ops.sync_local(pa.sync_dir)
        ops.sync_cleandir(pa.sync_dir, pa.sync_keep)
        return ops.commands

    def test_all_commands_allowed(self):
        pa = args()
        local = parse(r for _, r in sudoers.sender_rules(pa, "snapbtr"))
        remote = parse(r for _, r in sudoers.receiver_rules(pa, "snapbtr"))
        commands = self.run_all(pa)
        self.assertTrue(commands)
        seen = set()
        for host, argv in commands:
            seen.add(tuple(argv[1:3]))
            with self.subTest(host=host, argv=argv):
                self.assertTrue(
                    allowed(local if host == "local" else remote, argv),
                    f"{host}: {argv} not allowed",
                )
        # make sure the interesting code paths ran
        for expected in [
            ("subvolume", "snapshot"),
            ("subvolume", "delete"),
            ("filesystem", "sync"),
            ("send", "-p"),
            ("send", "-v"),
            ("receive", REMOTE_DIR),
        ]:
            self.assertIn(expected, seen)
        self.assertTrue(any(a[0] == "-sfn" for a in seen))

    def test_other_commands_rejected(self):
        pa = args()
        local = parse(r for _, r in sudoers.sender_rules(pa, "snapbtr"))
        remote = parse(r for _, r in sudoers.receiver_rules(pa, "snapbtr"))
        for argv in [
            ["btrfs", "subvolume", "delete", "/mnt/btrfs/@subvol1"],
            ["btrfs", "subvolume", "delete", PATH + "20101201-000000", "/etc"],
            ["btrfs", "subvolume", "delete", PATH + "../../@subvol1"],
            ["btrfs", "subvolume", "snapshot", "-r", "/", PATH + "20101201-000000"],
            ["btrfs", "send", "/mnt/btrfs/@subvol1"],
            ["btrfs", "receive", "/etc"],
            ["btrfs", "property", "set", PATH, "ro", "false"],
        ]:
            with self.subTest(argv=argv):
                self.assertFalse(allowed(local, argv))
        for argv in [
            ["btrfs", "receive", "/"],
            ["ln", "-sfn", "/etc/shadow", REMOTE_LINK],
            [
                "btrfs",
                "subvolume",
                "delete",
                "/mnt/btrfs/.backup/other/20101201-000000",
            ],
        ]:
            with self.subTest(argv=argv):
                self.assertFalse(allowed(remote, argv))

    def test_only_needed_rules(self):
        pa = args(
            snap=None,
            target_backups=None,
            remote_host=None,
            remote_dir=None,
            remote_link=None,
            remote_keep=None,
            sync_keep=None,
        )
        text = sudoers.generate(pa, ["--sync-target", SYNC_DIR])
        self.assertNotIn("subvolume delete", text)
        self.assertNotIn("receiving host", text)
        self.assertIn("receive( -v)? /mnt/archive/subvol1/?$", text)

    def test_escape_path(self):
        self.assertEqual(sudoers.escape_path("/a/.b+c/"), "/a/[.]b[+]c")
        self.assertEqual(sudoers.dir_regex("/"), "/")
        self.assertEqual(sudoers.snap_regex("/"), "/" + sudoers.SNAPSHOT_NAME)
        for bad in ["/a b", "/a#b", "/a,b", "/a\\b", "/a*", "/a'b"]:
            with self.subTest(bad=bad):
                self.assertRaises(ValueError, sudoers.escape_path, bad)

    def test_remote_user(self):
        self.assertEqual(sudoers.split_remote_host("u@h"), ("u", "h"))
        self.assertEqual(sudoers.split_remote_host("h"), (None, "h"))
        text = sudoers.generate(
            args(sudoers_user="local", remote_host="remote@h"), ["x"]
        )
        self.assertRegex(text, r"\nlocal ALL=.*\^subvolume snapshot")
        self.assertRegex(text, r"\nremote ALL=.*\^receive ")


class TestSudoRs(unittest.TestCase):
    def test_parse_version(self):
        self.assertEqual(
            sudoers.parse_sudo_version(
                "Sudo version 1.9.15p5\nSudoers policy plugin version 1.9.15p5\n"
            ),
            ("sudo", (1, 9, 15)),
        )
        self.assertEqual(
            sudoers.parse_sudo_version("sudo-rs 0.2.8\n"), ("sudo-rs", (0, 2, 8))
        )
        self.assertIsNone(sudoers.parse_sudo_version(""))

    def test_warnings(self):
        self.assertEqual(sudoers.warnings(None), [])
        self.assertEqual(sudoers.warnings(("sudo", (1, 9, 15))), [])
        self.assertIn("1.9.10", sudoers.warnings(("sudo", (1, 8, 31)))[0])
        rs = sudoers.warnings(("sudo-rs", (0, 2, 8)))
        self.assertIn("sudo-rs", rs[0])
        self.assertIn("update-alternatives", rs[0])
        text = sudoers.generate(args(), ["--sudoers"], ("sudo-rs", (0, 2, 8)))
        self.assertIn("# WARNING: local sudo is sudo-rs", text)


if __name__ == "__main__":
    unittest.main()
