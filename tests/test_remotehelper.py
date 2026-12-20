# SPDX-License-Identifier: BSD-2-Clause

import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest

from snapbtrex import cli, remotehelper, sudoers
from snapbtrex.operations import FakeOperations, Operations

from .test_sudoers import PATH, REMOTE_DIR, REMOTE_LINK, args

BASH = shutil.which("bash")


class RemoteRecorder(FakeOperations):
    """Records the command strings sent via ssh, as sshd passes them on in
    SSH_ORIGINAL_COMMAND"""

    def __init__(self, remote_helper=None):
        super().__init__(
            path=PATH,
            dirs={"20101201-000000": 1, "20101201-030000": 1, "20101201-090000": 1},
            space=5,
        )
        self.remote = []
        self.remote_helper = remote_helper

    def check_call(self, args, dry_safe=False):
        self._record(args)
        if args[0] == "ssh" and args[-1].startswith("ls "):
            return "20101201-000000\n20101201-030000\nlost+found\n"
        return ""

    # the real listing, which runs ls via ssh
    listremote_dir = Operations.listremote_dir

    def pipe(self, send_args, receive_args, rate_limit=0):
        self._record(send_args)
        self._record(receive_args)

    def _record(self, argv):
        if argv[0] == "ssh":
            self.remote.append(argv[-1])


REJECTED = [
    "",
    "bash",
    "btrfs receive /",
    "btrfs receive /etc",
    f"btrfs receive {REMOTE_DIR} ; id",
    f"btrfs receive {REMOTE_DIR}\nid",
    f"btrfs receive  {REMOTE_DIR}",
    f"btrfs receive {REMOTE_DIR}$(id)",
    "btrfs subvolume delete /mnt/btrfs/@subvol1",
    f"btrfs subvolume delete {REMOTE_DIR}20101201-000000 /",
    f"btrfs subvolume delete {REMOTE_DIR}../../@subvol1",
    "btrfs send /mnt/btrfs/@subvol1",
    f"ln -sfn /etc/shadow {REMOTE_LINK}",
    f"ln -sfn {REMOTE_DIR}20101201-000000 /etc/passwd",
    "ls -1 /root",
    f"sudo sudo btrfs receive {REMOTE_DIR}",
    f"/bin/btrfs receive {REMOTE_DIR}",
]


@unittest.skipIf(BASH is None, "needs bash")
class TestSshFilter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin = os.path.join(self.tmp.name, "bin")
        os.mkdir(self.bin)
        # fake commands that only print what they were called with
        for name in ("btrfs", "ln", "ls"):
            self.fake(name, f'echo "RAN {name} $*"')
        self.fake("id", 'echo "$FAKE_UID"')
        # fake sudo: runs the filter again as "root"
        self.fake(
            "sudo",
            f'[ "$1 $2" = "-n {remotehelper.HELPER_PATH}" ] || exit 99\n'
            'shift 2\nFAKE_UID=0 exec "$BASH" "$TEST_FILTER" "$@"',
        )

    def fake(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(f"#!/bin/sh\n{body}\n")
        os.chmod(path, 0o755)

    def script(self, pa):
        text = remotehelper.generate(pa, ["--remote-helper-script"])
        self.assertIn(remotehelper.SAFE_PATH + "\n", text)
        path = os.path.join(self.tmp.name, "filter")
        with open(path, "w") as f:
            f.write(text.replace(remotehelper.SAFE_PATH, f"PATH={self.bin}"))
        return path

    def call(self, script, command, uid, args=()):
        """Run the filter like sshd with command, or like sudo with args"""
        env = {"FAKE_UID": str(uid), "BASH": BASH, "TEST_FILTER": script}
        if command is not None:
            env["SSH_ORIGINAL_COMMAND"] = command
        return subprocess.run(
            [BASH, script, *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def remote_commands(self, pa, remote_helper=None):
        ops = RemoteRecorder(remote_helper)
        ops.transfer(pa.remote_host, pa.remote_dir, pa.remote_link, "22", "0")
        ops.remotecleandir(pa.remote_host, pa.remote_dir, 1, "22")
        return ops.remote

    def test_all_commands_allowed(self):
        pa = args()
        script = self.script(pa)
        prefix = f"sudo -n {remotehelper.HELPER_PATH} "
        kinds = set()
        for helper in (None, remotehelper.HELPER_PATH):
            for command in self.remote_commands(pa, helper):
                if helper and not command.startswith("ls "):
                    self.assertTrue(command.startswith(prefix), command)
                expected = command.removeprefix(prefix).removeprefix("sudo ")
                kinds.add(expected.split()[0:2][-1])
                # as forced command, as root or another user (via sudo)
                for uid in (0, 1000):
                    with self.subTest(command=command, uid=uid):
                        result = self.call(script, command, uid)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(result.stdout, f"RAN {expected}\n")
                # called by sudo, as the remote shell runs 'sudo -n HELPER ...'
                with self.subTest(command=command, args=True):
                    result = self.call(script, None, 0, expected.split())
                    self.assertEqual(result.stdout, f"RAN {expected}\n")
        # make sure the interesting code paths ran
        self.assertEqual(kinds, {"-1", "receive", "-sfn", "subvolume"})

    def test_other_commands_rejected(self):
        script = self.script(args())
        for command in REJECTED:
            for uid in (0, 1000):
                with self.subTest(command=command, uid=uid):
                    result = self.call(script, command, uid)
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout, "")
                    self.assertIn("command not allowed", result.stderr)

    def test_other_arguments_rejected(self):
        """the user may call sudo snapbtrex-filter ... directly"""
        script = self.script(args())
        for argv in [
            *(c.split(" ") for c in REJECTED if c),
            ["btrfs", f"receive {REMOTE_DIR}", "/etc"],
            ["btrfs", "receive", f"{REMOTE_DIR}\n", "id"],
        ]:
            with self.subTest(argv=argv):
                # sudo resets the environment, but try anyway
                result = self.call(script, f"btrfs receive {REMOTE_DIR}", 0, argv)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")

    def test_only_needed_commands(self):
        text = remotehelper.generate(
            args(remote_link=None, remote_keep=None), ["--remote-helper-script"]
        )
        self.assertNotIn("ln -sfn", text)
        self.assertNotIn("subvolume delete", text)
        self.assertIn("btrfs receive", text)

    def test_install_steps(self):
        rule = f"snapbtr ALL=(root) NOPASSWD: {remotehelper.HELPER_PATH}\n"
        text = remotehelper.generate(args(), ["x"])
        self.assertIn("~snapbtr/.ssh/authorized_keys", text)
        self.assertIn(rule, text)
        self.assertIn(f"--remote-helper {remotehelper.HELPER_PATH}\n", text)
        text = remotehelper.generate(args(remote_host="root@h"), ["x"])
        self.assertIn("/root/.ssh/authorized_keys", text)
        # without user@ ssh uses the local user name
        text = remotehelper.generate(args(remote_host="h", sudoers_user="x"), ["x"])
        self.assertIn("x ALL=(root)", text)
        # another path
        text = remotehelper.generate(args(remote_helper="/opt/h"), ["x"])
        self.assertIn("\nHELPER=/opt/h\n", text)
        self.assertIn("snapbtr ALL=(root) NOPASSWD: /opt/h\n", text)

    def test_sudoers_with_helper(self):
        text = sudoers.generate(args(remote_helper="/opt/h"), ["x"])
        receiving = text.split("# receiving host")[1]
        self.assertIn("\nsnapbtr ALL=(root) NOPASSWD: /opt/h\n", receiving)
        self.assertNotIn("btrfs", receiving)
        self.assertIn("^receive( -v)? /mnt/archive", text)  # local rules unchanged

    def test_unsupported_paths(self):
        self.assertRaises(
            ValueError, remotehelper.generate, args(remote_dir="~/backup"), ["x"]
        )
        self.assertRaises(
            ValueError, remotehelper.generate, args(remote_dir="/a b"), ["x"]
        )
        self.assertRaises(
            ValueError, remotehelper.generate, args(remote_host=None), ["x"]
        )
        for bad in ["helper", "/a b", "/a;b", "/a$b", "/a'b"]:
            with self.subTest(bad=bad):
                self.assertRaises(ValueError, remotehelper.check_helper_path, bad)
                self.assertRaises(
                    ValueError, remotehelper.generate, args(remote_helper=bad), ["x"]
                )


class TestCli(unittest.TestCase):
    def main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(["-p", "/snaps", *argv])
        return code, out.getvalue()

    def test_invalid_helper(self):
        code, out = self.main("--remote-helper", "helper", "--test")
        self.assertEqual(code, 1)
        self.assertIn("unsupported helper path", out)

    def test_helper_used(self):
        code, out = self.main(
            "--test",
            "--verbose",
            "--remote-host",
            "h",
            "--remote-dir",
            "/backup",
            "--remote-keep",
            "1",
            "--remote-helper",
            "/opt/h",
        )
        self.assertEqual(code, 0, out)
        self.assertIn("sudo -n /opt/h btrfs receive /backup", out)

    def test_script(self):
        code, out = self.main(
            "--remote-host", "h", "--remote-dir", "/backup", "--remote-helper-script"
        )
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("#!/bin/bash\n"))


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
        self.assertIn("--remote-helper", rs[0])
        text = sudoers.generate(args(), ["--sudoers"], ("sudo-rs", (0, 2, 8)))
        self.assertIn("# WARNING: local sudo is sudo-rs", text)


if __name__ == "__main__":
    unittest.main()
