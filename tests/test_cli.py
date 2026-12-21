# SPDX-License-Identifier: BSD-2-Clause
import contextlib
import io
import os
import stat
import tempfile
import unittest
from unittest import mock

from snapbtrex import cli
from snapbtrex.operations import Operations

CONFIG = """
[snapshot.home]
subvolume = "/mnt/@home"
dir = "/snaps/home"
target_backups = 3

[[snapshot.home.remote]]
host = "first"

[[snapshot.home.remote]]
host = "second"
user = "root"

[[snapshot.home.local]]
dir = "/archive/home"

[snapshot.data]
dir = "/snaps/data"

[receive.home]
dir = "{receive_dir}"
"""


class CliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.receive_dir = os.path.join(tmp.name, "backup")
        os.mkdir(self.receive_dir)
        self.config = os.path.join(tmp.name, "snapbtrex.toml")
        with open(self.config, "w") as f:
            f.write(CONFIG.format(receive_dir=self.receive_dir))

    def main(self, *argv, root=True):
        """Run main() with --config, return (code, stdout, stderr)"""
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli, "_needs_root", return_value=not root),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli.main(["--config", self.config, *argv])
        return code, out.getvalue(), err.getvalue()


class TestRun(CliTest):
    def run_with(self, *argv, failing=(), root=True):
        """run, with the Operations methods replaced (failing ones raise)"""
        calls = []

        def method(name):
            def call(ops, *args):
                calls.append((name, ops.path, *args))
                if name in failing:
                    raise RuntimeError("boom")

            return call

        names = ("snap", "transfer", "sync_local", "cleandir")
        with mock.patch.multiple(Operations, **{n: method(n) for n in names}):
            code, _, err = self.main("run", *argv, root=root)
        return code, err, calls

    def test_success(self):
        code, err, calls = self.run_with()
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            [(c[0], c[1]) for c in calls],
            [
                ("snap", "/snaps/home"),
                ("transfer", "/snaps/home"),
                ("transfer", "/snaps/home"),
                ("sync_local", "/snaps/home"),
                ("cleandir", "/snaps/home"),
            ],
        )
        self.assertEqual(
            [c[2].host for c in calls if c[0] == "transfer"], ["first", "second"]
        )

    def test_select_jobs(self):
        code, _, calls = self.run_with("data")
        self.assertEqual((code, calls), (0, []))  # data has nothing to do
        code, err, _ = self.run_with("nope")
        self.assertEqual(code, 1)
        self.assertIn("no [snapshot.nope]", err)

    def test_transfer_fails_others_still_run(self):
        code, err, calls = self.run_with(failing=["transfer"])
        self.assertEqual(code, 1)
        self.assertIn("ERROR: home: transfer to first (home) failed: boom", err)
        self.assertIn("ERROR: home: transfer to root@second (home) failed: boom", err)
        self.assertIn("cleandir", [c[0] for c in calls])
        self.assertIn("sync_local", [c[0] for c in calls])

    def test_sync_fails(self):
        code, err, _ = self.run_with(failing=["sync_local"])
        self.assertEqual(code, 1)
        self.assertIn("ERROR: home: sync to /archive/home failed: boom", err)

    def test_cleanup_fails(self):
        code, err, _ = self.run_with(failing=["cleandir"])
        self.assertEqual(code, 1)
        self.assertIn("ERROR: home: cleanup failed: boom", err)

    def test_snapshot_fails_stops_the_job(self):
        code, err, calls = self.run_with(failing=["snap"])
        self.assertEqual(code, 1)
        self.assertIn("ERROR: home: snapshot failed: boom", err)
        self.assertEqual([c[0] for c in calls], ["snap"])

    def test_needs_root(self):
        code, _, calls = self.run_with(root=False)
        self.assertEqual((code, calls), (1, []))
        # a dry run does not
        code, _, calls = self.run_with("--dry-run", root=False)
        self.assertEqual(code, 0)
        self.assertTrue(calls)

    def test_needs_root_message(self):
        with mock.patch("os.geteuid", return_value=1000):
            self.assertTrue(cli._needs_root("run"))
        with mock.patch("os.geteuid", return_value=0):
            self.assertFalse(cli._needs_root("run"))


def read_only(snapshot):
    """Operations.complete by the mode, as root may write to anything"""
    return not os.stat(snapshot).st_mode & stat.S_IWUSR


@mock.patch.object(Operations, "complete", staticmethod(read_only))
class TestReceiveAndList(CliTest):
    def have(self, *names, mode=0o555):
        for name in names:
            os.mkdir(os.path.join(self.receive_dir, name), mode)

    def test_list(self):
        self.have("20240102-000000", "20240101-000000", "lost+found")
        self.have("20240103-000000", mode=0o755)  # incomplete
        code, out, _ = self.main("list", "home")
        self.assertEqual((code, out), (0, "20240101-000000\n20240102-000000\n"))

    def test_unknown_name(self):
        for command in ("list", "receive"):
            with self.subTest(command=command):
                code, out, err = self.main(command, "other")
                self.assertEqual((code, out), (1, ""))
                self.assertIn("no [receive.other]", err)

    def test_receive(self):
        with mock.patch.object(Operations, "receive") as receive:
            code, _, _ = self.main("receive", "home")
        self.assertEqual(code, 0)
        self.assertEqual(receive.call_args.args[0].dir, self.receive_dir)

    def test_receive_fails(self):
        with mock.patch.object(Operations, "receive", side_effect=RuntimeError("x")):
            code, _, err = self.main("receive", "home")
        self.assertEqual(code, 1)
        self.assertIn("ERROR: receive home failed: x", err)

    def test_receive_needs_root(self):
        with mock.patch.object(Operations, "receive") as receive:
            code, _, _ = self.main("receive", "home", root=False)
        self.assertEqual(code, 1)
        receive.assert_not_called()

    def test_verbose_list_keeps_stdout_clean(self):
        self.have("20240101-000000")
        code, out, _ = self.main("list", "home", "-v")
        self.assertEqual((code, out), (0, "20240101-000000\n"))


class TestServe(unittest.TestCase):
    def serve(self, command, uid=1000):
        """main(['serve']) with SSH_ORIGINAL_COMMAND, returns (code, exec'd)"""
        execs = []

        def record(name):
            def call(path, args):
                execs.append((name, path, args))
                raise SystemExit(0)

            return call

        with (
            mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": command}),
            mock.patch("os.execv", record("execv")),
            mock.patch("os.execvp", record("execvp")),
            mock.patch("os.geteuid", return_value=uid),
            mock.patch.object(cli, "_executable", return_value="/bin/snapbtrex"),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            try:
                code = cli.main(["serve"])
            except SystemExit as e:
                code = e.code
        return code, execs

    def test_allowed(self):
        for command, args in [
            ("sudo -n snapbtrex list home", ["/bin/snapbtrex", "list", "home"]),
            ("sudo snapbtrex receive home", ["/bin/snapbtrex", "receive", "home"]),
            ("/usr/bin/snapbtrex list a-b.c", ["/bin/snapbtrex", "list", "a-b.c"]),
        ]:
            with self.subTest(command=command):
                self.assertEqual(
                    self.serve(command),
                    (0, [("execvp", "sudo", ["sudo", "-n", *args])]),
                )
        # as root without sudo
        self.assertEqual(
            self.serve("snapbtrex list home", uid=0),
            (0, [("execv", "/bin/snapbtrex", ["/bin/snapbtrex", "list", "home"])]),
        )

    def test_refused(self):
        for command in [
            "",
            "id",
            "snapbtrex run",
            "snapbtrex check",
            "snapbtrex list",
            "snapbtrex list ../etc",
            "snapbtrex list home extra",
            "snapbtrex list 'home x'",
            "snapbtrex --config /tmp/x list home",
            "sudo -n /usr/bin/evil list home",
            "sudo -n snapbtrex list home; id",
            "snapbtrex list 'unclosed",
        ]:
            with self.subTest(command=command):
                self.assertEqual(self.serve(command), (1, []))


class TestOther(CliTest):
    def test_legacy_options(self):
        for argv in (["--path", "/x"], ["-S"], ["--remote-host=h"], ["run", "--test"]):
            with self.subTest(argv=argv):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertEqual(cli.main(argv), 2)
                self.assertIn("#migrating-from-snapbtrex-2", err.getvalue())

    def test_missing_config(self):
        os.remove(self.config)
        code, _, err = self.main("check")
        self.assertEqual(code, 1)
        self.assertIn("ERROR: cannot read", err)

    def test_invalid_config(self):
        with open(self.config, "a") as f:
            f.write("[receive.x]\n")
        code, _, err = self.main("check")
        self.assertEqual(code, 1)
        self.assertIn("receive.x: missing key dir", err)

    def test_check(self):
        with mock.patch.object(cli, "_executable", return_value="/bin/snapbtrex"):
            code, out, _ = self.main("check")
        self.assertEqual(code, 0)
        self.assertIn("ALL=(root) NOPASSWD: /bin/snapbtrex\n", out)
        self.assertIn(
            "ssh -o BatchMode=yes -p 22 first 'sudo -n snapbtrex list home'", out
        )
        self.assertIn("-p 22 root@second 'snapbtrex list home'", out)
        self.assertIn('restrict,command="/bin/snapbtrex serve"', out)

    def test_options_before_and_after_the_command(self):
        parser = cli.build_parser()
        for argv in (["-v", "-c", "/x", "check"], ["check", "-v", "-c", "/x"]):
            with self.subTest(argv=argv):
                pa = parser.parse_args(argv)
                self.assertEqual((pa.verbose, pa.config), (True, "/x"))
        pa = parser.parse_args(["check"])
        self.assertEqual((pa.verbose, pa.config), (False, "/etc/snapbtrex.toml"))

    def test_untrusted_installation_via_sudo(self):
        with (
            mock.patch("snapbtrex.config.via_sudo", return_value=True),
            mock.patch(
                "snapbtrex.config.check_installation",
                side_effect=cli.ConfigError("x.py is not owned by root"),
            ),
        ):
            code, _, err = self.main("check")
        self.assertEqual(code, 1)
        self.assertIn("not owned by root", err)


if __name__ == "__main__":
    unittest.main()
