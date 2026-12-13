# SPDX-License-Identifier: BSD-2-Clause
import contextlib
import io
import unittest
from unittest import mock

from snapbtrex import cli
from snapbtrex.operations import Operations

REMOTE = ["--path", "/snaps", "-S", "--remote-host", "h", "--remote-dir", "/b"]


def run(argv, keep=(), **failing):
    """Run main() with Operations methods replaced, return (code, stderr)

    Methods in keep are not replaced (e.g. because the test mocks them).
    """

    def fail(*args, **kwargs):
        raise RuntimeError("boom")

    def ok(*args, **kwargs):
        return None

    patches = {
        name: fail if failing.get(name) else ok
        for name in ("snap", "transfer", "sync_local", "cleandir")
        if name not in keep
    }
    stderr = io.StringIO()
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.multiple(Operations, **patches))
        stack.enter_context(contextlib.redirect_stderr(stderr))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        code = cli.main(argv)
    return code, stderr.getvalue()


class TestExitCode(unittest.TestCase):
    def test_success(self):
        self.assertEqual(run(REMOTE), (0, ""))

    def test_transfer_fails(self):
        code, err = run(REMOTE, transfer=True)
        self.assertEqual(code, 1)
        self.assertIn("ERROR: transfer to remote host failed: boom", err)

    def test_sync_fails(self):
        code, err = run(
            ["--path", "/snaps", "-S", "--sync-target", "/s"], sync_local=True
        )
        self.assertEqual(code, 1)
        self.assertIn("ERROR: local sync failed: boom", err)

    def test_cleanup_fails(self):
        code, err = run(["--path", "/snaps", "-S", "-B", "3"], cleandir=True)
        self.assertEqual(code, 1)
        self.assertIn("ERROR: cleanup failed: boom", err)

    def test_snapshot_fails_stops(self):
        with mock.patch.object(Operations, "cleandir") as cleandir:
            code, err = run(
                ["--path", "/snaps", "-s", "/sub", "-B", "3"],
                keep=["cleandir"],
                snap=True,
            )
        self.assertEqual(code, 1)
        self.assertIn("ERROR: snapshot failed: boom", err)
        cleandir.assert_not_called()

    def test_transfer_fails_cleanup_still_runs(self):
        with mock.patch.object(Operations, "cleandir") as cleandir:
            code, _ = run(REMOTE + ["-B", "3"], keep=["cleandir"], transfer=True)
        self.assertEqual(code, 1)
        cleandir.assert_called_once()


if __name__ == "__main__":
    unittest.main()
