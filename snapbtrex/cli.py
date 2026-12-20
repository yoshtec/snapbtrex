# SPDX-License-Identifier: BSD-2-Clause

import argparse
import logging
import sys
import time

from . import __version__, operations, remotehelper, sudoers
from .operations import (
    DATE_FORMAT,
    DEFAULT_KEEP_BACKUPS,
    DryOperations,
    FakeOperations,
    Operations,
)
from .units import parse_age, parse_rate, parse_size

log = logging.getLogger("snapbtrex")

# snapshots of the built-in test mode (--test) and their size
TEST_SNAPSHOTS = {f"20101201-0{hour}0000": hour for hour in range(9)}


class _Formatter(logging.Formatter):
    """Messages with UTC timestamps (optional) and a level prefix for
    warnings and errors"""

    @staticmethod
    def converter(secs: float | None = None) -> time.struct_time:
        return time.gmtime(secs)

    def __init__(self, timestamps):
        fmt = ("%(asctime)s: " if timestamps else "") + "%(prefix)s%(message)s"
        super().__init__(fmt, datefmt=DATE_FORMAT)

    def format(self, record):
        record.prefix = (
            f"{record.levelname}: " if record.levelno >= logging.WARNING else ""
        )
        return super().format(record)


def setup_logging(verbose):
    """--verbose: log everything to stdout, with timestamps unless stdout is a
    terminal. Warnings and errors always reach stderr (once on a terminal)."""
    log.handlers.clear()
    log.propagate = False
    log.setLevel(logging.INFO if verbose else logging.WARNING)
    to_terminal = sys.stdout.isatty()
    if verbose:
        out = logging.StreamHandler(sys.stdout)
        out.setFormatter(_Formatter(timestamps=not to_terminal))
        log.addHandler(out)
    if not (verbose and to_terminal):
        err = logging.StreamHandler(sys.stderr)
        err.setLevel(logging.WARNING)
        err.setFormatter(_Formatter(timestamps=False))
        log.addHandler(err)


def build_parser():
    parser = argparse.ArgumentParser(
        description="Keep btrfs snapshots for backup, optionally sync to snapshots locally or sends snapshots to "
        "remote systems via ssh. Visit https://github.com/yoshtec/snapbtrex for more insight."
    )

    parser.add_argument(
        "--path",
        "-p",
        "--snap-to",
        metavar="PATH",
        required=False,
        help="Target path for new snapshots and cleanup operations",
    )

    target_group = parser.add_argument_group(
        title="Cleanup", description="Delete backup snapshots until the targets are met"
    )

    target_group.add_argument(
        "--target-freespace",
        "-F",
        dest="target_freespace",
        metavar="SIZE",
        default=None,
        type=parse_size,
        help="Cleanup PATH until at least SIZE is free. SIZE is #bytes, "
        "or given with K, M, G or T respectively for kilo, ...",
    )

    target_group.add_argument(
        "--target-backups",
        "-B",
        dest="target_backups",
        metavar="#",
        type=int,
        help="Cleanup PATH until at most B backups remain",
    )

    target_group.add_argument(
        "--keep-backups",
        "-K",
        metavar="N",
        type=int,
        default=DEFAULT_KEEP_BACKUPS,
        help="Keep minimum of N backups -> This is a lower bound. the lower bound is valid for all other options",
    )

    target_group.add_argument(
        "--max-age",
        "-A",
        dest="max_age",
        metavar="MAX_AGE",
        default=None,
        type=parse_age,
        help="Prefer removal of backups older than MAX_AGE. MAX_AGE is #seconds, "
        "or given with m (minutes), h (hours), d (days), w (weeks), y (years = 52w + 1d).",
    )

    target_group.add_argument(
        "--keep-only-latest",
        "-L",
        dest="keep_latest",
        action="store_true",
        help="lets you keep only the latest snapshots",
    )

    snap_group = parser.add_mutually_exclusive_group(required=False)

    snap_group.add_argument(
        "--snap",
        "-s",
        "--snap-this",
        metavar="SUBVOL",
        default=".",
        help="Take snapshot of SUBVOL on invocation",
    )

    snap_group.add_argument(
        "--no-snap",
        "-S",
        dest="snap",
        help="Do not take snapshot",
        action="store_const",
        const=None,
    )

    parser.add_argument("--test", help="Execute built-in tests", action="store_true")

    parser.add_argument(
        "--explain", help="Explain what %(prog)s does (and stop)", action="store_true"
    )

    parser.add_argument(
        "--dry-run",
        help="Do not execute commands, but print shell commands to stdout that would be executed",
        dest="dry_run",
        action="store_true",
    )

    parser.add_argument("--verbose", "-v", help="Verbose output", action="store_true")

    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )

    sudoers_group = parser.add_argument_group(
        title="Permissions",
        description="Print what is needed to run the given command line as an "
        "unprivileged user, then stop without executing anything.",
    )

    permissions = sudoers_group.add_mutually_exclusive_group()

    permissions.add_argument(
        "--sudoers",
        help="Print sudoers rules for the sending (and receiving) host and stop. "
        "The rules need sudo >= 1.9.10, not sudo-rs.",
        action="store_true",
    )

    permissions.add_argument(
        "--remote-helper-script",
        dest="remote_helper_script",
        help="Print the helper script for the receiving host (see --remote-helper) "
        "and stop",
        action="store_true",
    )

    sudoers_group.add_argument(
        "--sudoers-user",
        metavar="USER",
        dest="sudoers_user",
        help="User the rules are for (default: current user; "
        "on the receiving host the user of --remote-host USER@HOST, if given)",
    )

    transfer_group = parser.add_argument_group(
        title="Transfer",
        description="Transfer snapshots to other hosts via ssh. "
        "It is assumed that the user running the script is run can connect to the remote host "
        "via keys and without passwords. See --explain or visit the homepage for more info",
    )

    transfer_group.add_argument(
        "--remote-host",
        metavar="HOST",
        dest="remote_host",
        help="Transfer to target host via ssh.",
    )

    transfer_group.add_argument(
        "--remote-dir",
        metavar="PATH",
        dest="remote_dir",
        help="Transfer the snapshot to this PATH on the target host",
    )

    transfer_group.add_argument(
        "--remote-link",
        metavar="LINK",
        dest="remote_link",
        help="Create a link the transferred snapshot to this LINK",
    )

    transfer_group.add_argument(
        "--remote-keep",
        metavar="N",
        type=int,
        dest="remote_keep",
        help="Cleanup remote backups until N backups remain, if unset keep all remote transferred backups",
    )

    transfer_group.add_argument(
        "--remote-helper",
        metavar="HELPER",
        dest="remote_helper",
        help="Run btrfs and ln on the remote host via this helper script with sudo, "
        "which needs only one sudoers rule and also works with sudo-rs. "
        f"Create it with --remote-helper-script (default {remotehelper.HELPER_PATH})",
    )

    transfer_group.add_argument(
        "--ssh-port", metavar="SSHPORT", dest="ssh_port", default="22", help="SSH port"
    )

    transfer_group.add_argument(
        "--rate-limit",
        metavar="RATE",
        dest="rate_limit",
        default="0",
        type=parse_rate,
        help="Limit the transfer to a maximum of RATE bytes per "
        'second. A suffix of "k", "m", "g", or "t" can be added '
        "to denote kilobytes (*1024), megabytes, and so on. 0 means no limit.",
    )

    sync_group = parser.add_argument_group(
        title="Sync Local",
        description="Transfer snapshots to another local (btrfs) filesystem.",
    )

    sync_group.add_argument(
        "--sync-target",
        metavar="PATH",
        dest="sync_dir",
        help="Copy snapshot to this path",
    )

    sync_group.add_argument(
        "--sync-keep",
        metavar="N",
        type=int,
        dest="sync_keep",
        help="Cleanup local synced backups until N backups remain, if unset keep all locally synced backups",
    )

    return parser


def make_operations(pa):
    """Operations for the mode selected on the command line"""
    if pa.test:
        log.info("## TEST ## all operations are only displayed without execution")
        ops = FakeOperations(path=pa.path, dirs=dict(TEST_SNAPSHOTS), space=5)
    elif pa.dry_run:
        log.info(
            "## DRY RUN ## disk-modifying operations are only displayed "
            "without execution"
        )
        ops = DryOperations(path=pa.path)
    else:
        ops = Operations(path=pa.path)
    ops.remote_helper = pa.remote_helper
    return ops


def run(ops, pa):
    """Run the steps selected on the command line, return the exit code.

    A failed step is logged and the next steps still run, except for a failed
    snapshot, which stops right away so nothing gets deleted.
    """
    failed = False

    # 1. Snapshot
    if pa.snap:
        try:
            ops.snap(path=pa.snap)
        except RuntimeError as e:
            log.error("snapshot failed: %s", e)
            return 1

    # 2. remote transfer: host and remote dir are needed
    if pa.remote_host is not None:
        try:
            ops.transfer(
                pa.remote_host,
                pa.remote_dir,
                pa.remote_link,
                pa.ssh_port,
                pa.rate_limit,
            )
            if pa.remote_keep is not None:
                ops.remotecleandir(
                    pa.remote_host,
                    pa.remote_dir,
                    pa.remote_keep,
                    pa.ssh_port,
                )
        except RuntimeError as e:
            log.error("transfer to remote host failed: %s", e)
            failed = True

    # 3. Local sync to another path
    if pa.sync_dir is not None:
        try:
            ops.sync_local(pa.sync_dir)
            if pa.sync_keep is not None:
                ops.sync_cleandir(pa.sync_dir, pa.sync_keep)
        except RuntimeError as e:
            log.error("local sync failed: %s", e)
            failed = True

    # 4. Cleanup local
    if pa.target_freespace is not None or pa.target_backups is not None:
        try:
            if pa.keep_backups == DEFAULT_KEEP_BACKUPS:
                ops.log_local(
                    f"using default value for --keep-backups: {DEFAULT_KEEP_BACKUPS}"
                )
            ops.cleandir(pa)
        except RuntimeError as e:
            log.error("cleanup failed: %s", e)
            failed = True
    else:
        ops.log_local("no options for cleaning were passed -> keeping all snapshots")

    return 1 if failed else 0


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]

    parser = build_parser()

    # safety net if no arguments are given call for usage
    if not argv:
        parser.print_usage()
        return 0

    pa = parser.parse_args(argv)
    setup_logging(pa.verbose)

    if pa.explain:
        sys.stdout.write(operations.__doc__)
        return 0

    if pa.path is None:
        print("Path is missing")
        parser.print_help()
        return 1

    if (pa.remote_host is None) != (pa.remote_dir is None):
        print("--remote-host and --remote-dir have to be given together")
        return 1

    if pa.remote_helper is not None:
        try:
            remotehelper.check_helper_path(pa.remote_helper)
        except ValueError as e:
            print(f"Error: {e}")
            return 1

    if pa.sudoers or pa.remote_helper_script:
        try:
            if pa.sudoers:
                sudo = sudoers.sudo_info()
                for warning in sudoers.warnings(sudo):
                    log.warning("%s", warning)
                text = sudoers.generate(pa, argv, sudo)
            else:
                text = remotehelper.generate(pa, argv)
        except ValueError as e:
            print(f"Error: {e}")
            return 1
        sys.stdout.write(text)
        return 0

    return run(make_operations(pa), pa)
