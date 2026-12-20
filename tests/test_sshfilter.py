# SPDX-License-Identifier: BSD-2-Clause

import os
import shutil
import subprocess
import tempfile
import unittest

from snapbtrex import sshfilter, sudoers
from snapbtrex.operations import FakeOperations, Operations

from .test_sudoers import PATH, REMOTE_DIR, REMOTE_LINK, args

BASH = shutil.which("bash")


class RemoteRecorder(FakeOperations):
    """Records the command strings sent via ssh, as sshd passes them on in
    SSH_ORIGINAL_COMMAND"""

    def __init__(self):
        super().__init__(
            path=PATH,
            dirs={"20101201-000000": 1, "20101201-030000": 1, "20101201-090000": 1},
            space=5,
        )
        self.remote = []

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


@unittest.skipIf(BASH is None, "needs bash")
class TestSshFilter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # fake commands that only print what they were called with
        self.bin = os.path.join(self.tmp.name, "bin")
        os.mkdir(self.bin)
        for name in ("btrfs", "ln", "ls"):
            path = os.path.join(self.bin, name)
            with open(path, "w") as f:
                f.write(f'#!/bin/sh\necho "RAN {name} $*"\n')
            os.chmod(path, 0o755)

    def script(self, pa):
        text = sshfilter.generate(pa, ["--ssh-filter"])
        self.assertIn(sshfilter.SAFE_PATH + "\n", text)
        path = os.path.join(self.tmp.name, "filter")
        with open(path, "w") as f:
            f.write(text.replace(sshfilter.SAFE_PATH, f"PATH={self.bin}"))
        return path

    def call(self, script, command):
        env = {"SSH_ORIGINAL_COMMAND": command}
        return subprocess.run(
            [BASH, script], env=env, capture_output=True, text=True, check=False
        )

    def test_all_commands_allowed(self):
        pa = args()
        ops = RemoteRecorder()
        ops.transfer(pa.remote_host, pa.remote_dir, pa.remote_link, "22", "0")
        ops.remotecleandir(pa.remote_host, pa.remote_dir, 1, "22")
        script = self.script(pa)
        kinds = set()
        for command in ops.remote:
            with self.subTest(command=command):
                result = self.call(script, command)
                self.assertEqual(result.returncode, 0, result.stderr)
                expected = command.removeprefix("sudo ")
                self.assertEqual(result.stdout, f"RAN {expected}\n")
                kinds.add(expected.split()[0:2][-1])
        # make sure the interesting code paths ran
        self.assertEqual(kinds, {"-1", "receive", "-sfn", "subvolume"})

    def test_other_commands_rejected(self):
        script = self.script(args())
        snap = REMOTE_DIR + "20101201-000000"
        for command in [
            "",
            "bash",
            "btrfs receive /",
            "btrfs receive /etc",
            f"btrfs receive {REMOTE_DIR} ; id",
            f"btrfs receive {REMOTE_DIR}\nid",
            f"btrfs receive  {REMOTE_DIR}",
            f"btrfs receive {REMOTE_DIR}$(id)",
            "btrfs subvolume delete /mnt/btrfs/@subvol1",
            f"btrfs subvolume delete {snap} /",
            f"btrfs subvolume delete {REMOTE_DIR}../../@subvol1",
            "btrfs send /mnt/btrfs/@subvol1",
            f"ln -sfn /etc/shadow {REMOTE_LINK}",
            f"ln -sfn {snap} /etc/passwd",
            "ls -1 /root",
            f"sudo sudo btrfs receive {REMOTE_DIR}",
            f"/bin/btrfs receive {REMOTE_DIR}",
        ]:
            with self.subTest(command=command):
                result = self.call(script, command)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertIn("command not allowed", result.stderr)

    def test_only_needed_commands(self):
        text = sshfilter.generate(
            args(remote_link=None, remote_keep=None), ["--ssh-filter"]
        )
        self.assertNotIn("ln -sfn", text)
        self.assertNotIn("subvolume delete", text)
        self.assertIn("btrfs receive", text)

    def test_root_warning(self):
        warning = "WARNING: --remote-host is"
        self.assertIn(warning, sshfilter.generate(args(), ["x"]))
        self.assertIn(warning, sshfilter.generate(args(remote_host="h"), ["x"]))
        self.assertNotIn(warning, sshfilter.generate(args(remote_host="root@h"), ["x"]))

    def test_unsupported_paths(self):
        self.assertRaises(
            ValueError, sshfilter.generate, args(remote_dir="~/backup"), ["x"]
        )
        self.assertRaises(
            ValueError, sshfilter.generate, args(remote_dir="/a b"), ["x"]
        )
        self.assertRaises(ValueError, sshfilter.generate, args(remote_host=None), ["x"])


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
        self.assertIn("--ssh-filter", rs[0])
        text = sudoers.generate(args(), ["--sudoers"], ("sudo-rs", (0, 2, 8)))
        self.assertIn("# WARNING: local sudo is sudo-rs", text)


if __name__ == "__main__":
    unittest.main()
