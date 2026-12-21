# SPDX-License-Identifier: BSD-2-Clause

import os
import stat
import tempfile
import tomllib
import types
import unittest
from unittest import mock

from snapbtrex import config
from snapbtrex.config import ConfigError, LocalTarget, Receive, RemoteTarget
from snapbtrex.operations import DEFAULT_KEEP_BACKUPS

EXAMPLE = """
[snapshot.home]
subvolume = "/mnt/btrfs/@home"
dir = "/mnt/btrfs/.snapshots/home"
target_backups = 10
target_freespace = "50G"
max_age = "4w"
keep_backups = 3
keep_only_latest = false

[[snapshot.home.remote]]
host = "backup.example.org"
user = "snapbtr"
port = 2222
name = "home-laptop"
rate_limit = "10m"
identity_file = "/root/.ssh/snapbtrex_ed25519"
ssh_options = ["UserKnownHostsFile=/etc/snapbtrex/known_hosts"]
remote_command = "/usr/local/bin/snapbtrex"

[[snapshot.home.remote]]
host = "offsite.example.org"

[[snapshot.home.local]]
dir = "/mnt/archive/home"
keep = 20
link = "/mnt/archive/home-current"

[snapshot.data]
dir = "/mnt/btrfs/.snapshots/data"

[receive.home]
dir = "/mnt/btrfs/.backup/home"
keep = 50
link = "/mnt/btrfs/.backup/home-current"
"""


def parse(text):
    return config.parse(tomllib.loads(text), "test.toml")


def fake_stat(uid=0, mode=0o644, is_dir=False):
    kind = stat.S_IFDIR if is_dir else stat.S_IFREG
    return types.SimpleNamespace(st_uid=uid, st_mode=kind | mode)


class TestParse(unittest.TestCase):
    def test_example(self):
        cfg = parse(EXAMPLE)
        self.assertEqual(list(cfg.jobs), ["home", "data"])
        home = cfg.jobs["home"]
        self.assertEqual(home.subvolume, "/mnt/btrfs/@home")
        self.assertEqual(home.dir, "/mnt/btrfs/.snapshots/home")
        self.assertEqual(home.target_backups, 10)
        self.assertEqual(home.target_freespace, 50 * 1024**3)
        self.assertEqual(home.max_age, 4 * 7 * 24 * 3600)
        self.assertEqual(home.keep_backups, 3)
        self.assertFalse(home.keep_latest)
        self.assertTrue(home.cleanup)
        self.assertEqual(
            home.remote[0],
            RemoteTarget(
                host="backup.example.org",
                name="home-laptop",
                user="snapbtr",
                port=2222,
                rate_limit=10 * 1024**2,
                identity_file="/root/.ssh/snapbtrex_ed25519",
                ssh_options=("UserKnownHostsFile=/etc/snapbtrex/known_hosts",),
                remote_command="/usr/local/bin/snapbtrex",
            ),
        )
        self.assertEqual(home.remote[0].destination, "snapbtr@backup.example.org")
        self.assertTrue(home.remote[0].sudo)
        self.assertEqual(
            home.local,
            (LocalTarget("/mnt/archive/home", 20, "/mnt/archive/home-current"),),
        )
        self.assertEqual(
            cfg.receive,
            {
                "home": Receive(
                    "home",
                    "/mnt/btrfs/.backup/home",
                    50,
                    "/mnt/btrfs/.backup/home-current",
                )
            },
        )

    def test_defaults(self):
        cfg = parse(EXAMPLE)
        offsite = cfg.jobs["home"].remote[1]
        self.assertEqual(offsite.name, "home")  # the job name
        self.assertEqual(offsite.port, 22)
        self.assertEqual(offsite.rate_limit, 0)
        self.assertIsNone(offsite.user)
        self.assertEqual(offsite.destination, "offsite.example.org")
        self.assertEqual(offsite.remote_command, "snapbtrex")
        data = cfg.jobs["data"]
        self.assertIsNone(data.subvolume)
        self.assertEqual(data.keep_backups, DEFAULT_KEEP_BACKUPS)
        self.assertFalse(data.cleanup)
        self.assertEqual((data.remote, data.local), ((), ()))

    def test_root_needs_no_sudo(self):
        cfg = parse('[snapshot.a]\ndir = "/a"\n[[snapshot.a.remote]]\nhost = "h"\n')
        self.assertTrue(cfg.jobs["a"].remote[0].sudo)
        cfg = parse(
            '[snapshot.a]\ndir = "/a"\n[[snapshot.a.remote]]\nhost = "h"\n'
            'user = "root"\n'
        )
        self.assertFalse(cfg.jobs["a"].remote[0].sudo)

    def test_empty(self):
        cfg = parse("")
        self.assertEqual((cfg.jobs, cfg.receive), ({}, {}))

    def test_errors(self):
        job = '[snapshot.a]\ndir = "/a"\n'
        remote = job + '[[snapshot.a.remote]]\nhost = "h"\n'
        for text, message in [
            ("[other]\n", "unknown table other"),
            ("snapshot = 1\n", "expected [snapshot.NAME]"),
            ('[snapshot.a]\ndir = "/a"\ntarget_backup = 3\n', "unknown key"),
            ("[snapshot.a]\n", "missing key dir"),
            ('[snapshot.a]\ndir = "a"\n', "not an absolute path"),
            ('[snapshot.a]\ndir = ""\n', "non-empty string"),
            ('[snapshot."a b"]\ndir = "/a"\n', "not a valid name"),
            ('[snapshot."-a"]\ndir = "/a"\n', "not a valid name"),
            (job + "target_backups = -1\n", "out of range"),
            (job + "target_backups = true\n", "whole number"),
            (job + "target_backups = 1.5\n", "whole number"),
            (job + 'target_freespace = "50 G"\n', "invalid size"),
            (job + "max_age = 1.5\n", "number or a string"),
            (job + 'keep_only_latest = "yes"\n', "true or false"),
            (
                job + '[snapshot.a.remote]\nhost = "h"\n',
                "expected [[snapshot.a.remote]]",
            ),
            (job + "[[snapshot.a.remote]]\n", "missing key host"),
            (
                job + '[[snapshot.a.remote]]\nhost = "-oProxyCommand=x"\n',
                "invalid value",
            ),
            (job + '[[snapshot.a.remote]]\nhost = "a b"\n', "invalid value"),
            (remote + 'user = "-l"\n', "invalid value"),
            (remote + "port = 0\n", "out of range"),
            (remote + "port = 65536\n", "out of range"),
            (remote + 'name = "../x"\n', "not a valid name"),
            (remote + 'rate_limit = "fast"\n', "invalid rate"),
            (remote + 'identity_file = "id"\n', "not an absolute path"),
            (remote + 'ssh_options = "x"\n', "list of strings"),
            (remote + "ssh_options = [1]\n", "non-empty string"),
            (job + "[[snapshot.a.local]]\nkeep = 1\n", "missing key dir"),
            (job + '[[snapshot.a.local]]\ndir = "/a/"\n', "snapshot dir of the job"),
            (job + '[snapshot.b]\ndir = "/a/"\n', "same dir as snapshot.a"),
            ("[receive.a]\nkeep = 1\n", "missing key dir"),
            ('[receive.a]\ndir = "/r"\nkeep = 0\n', "out of range"),
            (job + '[[snapshot.a.local]]\ndir = "/l"\nkeep = 0\n', "out of range"),
            ('[receive.a]\ndir = "/r"\nlink = "r"\n', "not an absolute path"),
            ('[receive."a/b"]\ndir = "/r"\n', "not a valid name"),
        ]:
            with self.subTest(text=text):
                with self.assertRaises(ConfigError) as cm:
                    parse(text)
                self.assertIn(message, str(cm.exception))


class TestLoad(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "snapbtrex.toml")

    def write(self, text):
        with open(self.path, "w") as f:
            f.write(text)

    def test_load(self):
        self.write(EXAMPLE)
        cfg = config.load(self.path)
        self.assertEqual(cfg.path, self.path)
        self.assertEqual(list(cfg.jobs), ["home", "data"])

    def test_missing_file(self):
        with self.assertRaisesRegex(ConfigError, "cannot read"):
            config.load(self.path)

    def test_syntax_error(self):
        self.write("[snapshot.a\n")
        with self.assertRaisesRegex(ConfigError, "snapbtrex.toml"):
            config.load(self.path)

    @unittest.skipIf(os.geteuid() == 0, "the test files must not belong to root")
    def test_root_refuses_untrusted_file(self):
        self.write(EXAMPLE)
        with (
            mock.patch("os.geteuid", return_value=0),
            self.assertRaisesRegex(ConfigError, "not owned by root"),
        ):
            config.load(self.path)


class TestTrust(unittest.TestCase):
    def test_untrusted(self):
        self.assertIsNone(config._untrusted(fake_stat(), is_dir=False))
        self.assertIsNone(config._untrusted(fake_stat(mode=0o600), is_dir=False))
        self.assertIn("owned", config._untrusted(fake_stat(uid=1000), is_dir=False))
        self.assertIn(
            "writable", config._untrusted(fake_stat(mode=0o664), is_dir=False)
        )
        self.assertIn(
            "writable", config._untrusted(fake_stat(mode=0o646), is_dir=False)
        )
        # /tmp-like directories are fine, their entries cannot be replaced
        sticky = fake_stat(mode=0o1777, is_dir=True)
        self.assertIsNone(config._untrusted(sticky, is_dir=True))
        world = fake_stat(mode=0o777, is_dir=True)
        self.assertIn("writable", config._untrusted(world, is_dir=True))
        # a sticky file is no protection
        self.assertIn(
            "writable", config._untrusted(fake_stat(mode=0o1666), is_dir=False)
        )

    def check(self, dirs):
        """check_trusted('/etc/snapbtrex/snapbtrex.toml') with these stat
        results for the parent directories"""
        stats = {path: fake_stat(*args, is_dir=True) for path, args in dirs.items()}
        with (
            mock.patch("os.path.realpath", side_effect=lambda p: p),
            mock.patch("os.stat", side_effect=lambda p: stats[p]),
        ):
            config.check_trusted("/etc/snapbtrex/snapbtrex.toml", fake_stat())

    def test_parents(self):
        ok = {"/etc/snapbtrex": (0, 0o755), "/etc": (0, 0o755), "/": (0, 0o755)}
        self.check(ok)
        for path, args, message in [
            ("/etc/snapbtrex", (1000, 0o755), "/etc/snapbtrex is not owned"),
            ("/etc", (0, 0o775), "/etc is writable"),
            ("/", (0, 0o777), "directory / is writable"),
        ]:
            with self.subTest(path=path), self.assertRaisesRegex(ConfigError, message):
                self.check({**ok, path: args})
        self.check({**ok, "/etc": (0, 0o1777)})

    def test_not_a_file(self):
        with self.assertRaisesRegex(ConfigError, "not a regular file"):
            config.check_trusted("/x", fake_stat(is_dir=True))

    @unittest.skipIf(os.geteuid() == 0, "the test files must not belong to root")
    def test_installation(self):
        with tempfile.TemporaryDirectory() as package:
            open(os.path.join(package, "cli.py"), "w").close()
            with self.assertRaisesRegex(ConfigError, "cli.py is not owned by root"):
                config.check_installation(package)
            with mock.patch("os.stat", return_value=fake_stat(is_dir=True)):
                config.check_installation(package)

    def test_via_sudo(self):
        for uid, env, expected in [
            (0, {"SUDO_USER": "snapbtr"}, True),
            (0, {"DOAS_USER": "snapbtr"}, True),
            (0, {}, False),
            (1000, {"SUDO_USER": "snapbtr"}, False),
        ]:
            with (
                self.subTest(uid=uid, env=env),
                mock.patch("os.geteuid", return_value=uid),
                mock.patch.dict(os.environ, env, clear=True),
            ):
                self.assertEqual(config.via_sudo(), expected)


if __name__ == "__main__":
    unittest.main()
