# SPDX-License-Identifier: BSD-2-Clause
"""
The snapbtrex command line: all settings come from the config file (see
snapbtrex.config), the command line only selects what to do.
"""

import argparse
import getpass
import logging
import os
import shlex
import shutil
import sys
import time

from . import __version__, config
from .config import DEFAULT_CONFIG, NAME, ConfigError
from .operations import DATE_FORMAT, DryOperations, Operations

log = logging.getLogger("snapbtrex")

README = "https://github.com/yoshtec/snapbtrex#migrating-from-snapbtrex-2"

# options of snapbtrex 2, which had no config file
LEGACY_OPTIONS = {
    "--path",
    "-p",
    "--snap-to",
    "--snap",
    "-s",
    "--snap-this",
    "--no-snap",
    "-S",
    "--target-freespace",
    "-F",
    "--target-backups",
    "-B",
    "--keep-backups",
    "-K",
    "--max-age",
    "-A",
    "--keep-only-latest",
    "-L",
    "--test",
    "--explain",
    "--remote-host",
    "--remote-dir",
    "--remote-link",
    "--remote-keep",
    "--ssh-port",
    "--rate-limit",
    "--sync-target",
    "--sync-keep",
    "--sudoers",
    "--sudoers-user",
}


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


def setup_logging(verbose, out=None):
    """--verbose: log everything to out (stdout), with timestamps unless it is
    a terminal. Warnings and errors always reach stderr (once on a terminal)."""
    out = sys.stdout if out is None else out
    log.handlers.clear()
    log.propagate = False
    log.setLevel(logging.INFO if verbose else logging.WARNING)
    to_terminal = out.isatty()
    if verbose:
        handler = logging.StreamHandler(out)
        handler.setFormatter(_Formatter(timestamps=not to_terminal))
        log.addHandler(handler)
    if not (verbose and (to_terminal or out is sys.stderr)):
        err = logging.StreamHandler(sys.stderr)
        err.setLevel(logging.WARNING)
        err.setFormatter(_Formatter(timestamps=False))
        log.addHandler(err)


def _common_options(suppress):
    """--config and --verbose, before or after the command. The copy for the
    commands has no defaults, so it does not overwrite values given before."""
    default = argparse.SUPPRESS if suppress else None
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config",
        "-c",
        metavar="FILE",
        default=default if suppress else DEFAULT_CONFIG,
        help=f"config file (default: {DEFAULT_CONFIG})",
    )
    common.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        default=default if suppress else False,
        help="log every step and command",
    )
    return common


def build_parser():
    parser = argparse.ArgumentParser(
        prog="snapbtrex",
        description="Keep btrfs snapshots and transfer them to other hosts or "
        "file systems. All settings are in the config file, see "
        "https://github.com/yoshtec/snapbtrex",
        parents=[_common_options(suppress=False)],
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    common = [_common_options(suppress=True)]
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    run = commands.add_parser(
        "run",
        parents=common,
        help="snapshot, transfer to all targets and clean up (as root)",
        description="For each job ([snapshot.NAME] in the config): take a "
        "snapshot, send it to the remote and local targets, clean up.",
    )
    run.add_argument(
        "jobs", nargs="*", metavar="JOB", help="only these jobs (default: all)"
    )
    run.add_argument(
        "--dry-run",
        "-n",
        action="store_true",
        help="only log the commands that would change something",
    )

    receive = commands.add_parser(
        "receive",
        parents=common,
        help="receive a snapshot from stdin into [receive.NAME] (as root)",
    )
    receive.add_argument("name", metavar="NAME")

    listing = commands.add_parser(
        "list",
        parents=common,
        help="list the snapshots received as [receive.NAME]",
    )
    listing.add_argument("name", metavar="NAME")

    commands.add_parser(
        "check",
        parents=common,
        help="check the config file and show how to set up sudo and ssh",
    )

    commands.add_parser(
        "serve",
        parents=common,
        help="forced command for authorized_keys: only allow list and receive",
        description="Runs as the ssh user: allows only the 'snapbtrex list NAME' "
        "and 'snapbtrex receive NAME' requests from SSH_ORIGINAL_COMMAND and "
        "runs them via sudo.",
    )
    return parser


def _executable():
    """Absolute path of the snapbtrex command, as sudoers has to name it"""
    if os.path.basename(sys.argv[0]) == "snapbtrex":
        path = shutil.which(sys.argv[0])
        if path:
            return os.path.abspath(path)
    # e.g. python -m snapbtrex
    return shutil.which("snapbtrex") or "/usr/local/bin/snapbtrex"


def _needs_root(command):
    if os.geteuid() != 0:
        log.error(f"snapbtrex {command} has to run as root, e.g. via sudo")
        return True
    return False


def run_job(ops, job):
    """Run one job, return True if something failed.

    A failed step is logged and the next steps still run, except for a failed
    snapshot, which stops the job right away so nothing gets deleted.
    """
    failed = False
    if job.subvolume:
        try:
            ops.snap(job.subvolume)
        except RuntimeError as e:
            log.error(f"{job.name}: snapshot failed: {e}")
            return True

    for target in job.remote:
        try:
            ops.transfer(target)
        except RuntimeError as e:
            log.error(
                f"{job.name}: transfer to {target.destination} "
                f"({target.name}) failed: {e}"
            )
            failed = True

    for target in job.local:
        try:
            ops.sync_local(target)
        except RuntimeError as e:
            log.error(f"{job.name}: sync to {target.dir} failed: {e}")
            failed = True

    if job.cleanup:
        try:
            ops.cleandir(job)
        except RuntimeError as e:
            log.error(f"{job.name}: cleanup failed: {e}")
            failed = True
    else:
        ops.log_local(f"{job.name}: no cleanup targets, keeping all snapshots")
    return failed


def cmd_run(pa, cfg):
    if not pa.dry_run and _needs_root("run"):
        return 1
    unknown = [name for name in pa.jobs if name not in cfg.jobs]
    if unknown:
        log.error(f"no [snapshot.{unknown[0]}] in {cfg.path}")
        return 1
    if not cfg.jobs:
        log.warning(f"no [snapshot.NAME] in {cfg.path}, nothing to do")
    failed = False
    for job in cfg.jobs.values():
        if pa.jobs and job.name not in pa.jobs:
            continue
        log.info(f"## {job.name} ##")
        ops = DryOperations(job.dir) if pa.dry_run else Operations(job.dir)
        failed |= run_job(ops, job)
    return 1 if failed else 0


def _receive_table(pa, cfg):
    rcv = cfg.receive.get(pa.name)
    if rcv is None:
        log.error(f"no [receive.{pa.name}] in {cfg.path}")
    return rcv


def cmd_receive(pa, cfg):
    if _needs_root("receive"):
        return 1
    rcv = _receive_table(pa, cfg)
    if rcv is None:
        return 1
    try:
        Operations().receive(rcv)
    except RuntimeError as e:
        log.error(f"receive {rcv.name} failed: {e}")
        return 1
    return 0


def cmd_list(pa, cfg):
    rcv = _receive_table(pa, cfg)
    if rcv is None:
        return 1
    try:
        snaps = sorted(Operations().complete_snapshots(rcv.dir))
    except OSError as e:
        log.error(f"cannot list {rcv.dir}: {e.strerror}")
        return 1
    for snap in snaps:
        print(snap)
    return 0


def cmd_check(pa, cfg):
    exe = _executable()
    user = os.environ.get("SUDO_USER") or getpass.getuser()
    if user == "root":
        user = "snapbtr"
    print(f"{cfg.path}: OK")
    for job in cfg.jobs.values():
        print(f"\n[snapshot.{job.name}] snapshots in {job.dir}")
        if job.subvolume:
            print(f"  snapshot of {job.subvolume}")
        if job.cleanup:
            print(
                f"  cleanup: target_backups={job.target_backups} "
                f"target_freespace={job.target_freespace} max_age={job.max_age} "
                f"keep_backups={job.keep_backups} keep_only_latest={job.keep_latest}"
            )
            if (job.target_backups or 0) < job.keep_backups:
                print(
                    f"  note: keep_backups={job.keep_backups} is the lower bound, "
                    "fewer snapshots are never left"
                )
        for t in job.remote:
            ssh = Operations.ssh_args(
                t, *Operations.remote_snapbtrex(t, "list", t.name)
            )
            print(f"  remote {t.destination}, [receive.{t.name}] there:")
            print(f"    {shlex.join(ssh)}")
        for t in job.local:
            print(f"  local {t.dir}, keep={t.keep}, link={t.link}")
    for rcv in cfg.receive.values():
        print(
            f"\n[receive.{rcv.name}] into {rcv.dir}, keep={rcv.keep}, link={rcv.link}"
        )

    print("\nTo let a user run snapbtrex as root, e.g. from cron or via ssh, add")
    print("with 'sudo visudo -f /etc/sudoers.d/snapbtrex':")
    print(f"  {user} ALL=(root) NOPASSWD: {exe}")
    if any(job.remote for job in cfg.jobs.values()):
        print("\nRemote targets are reached via ssh as root: the key and the known")
        print("hosts are root's, unless identity_file and ssh_options say otherwise.")
    if cfg.receive:
        print(
            "\nOptional, on this receiving host: limit the sender's key to snapbtrex,"
        )
        print("in ~/.ssh/authorized_keys of the user it logs in as:")
        print(f'  restrict,command="{exe} serve" ssh-ed25519 AAAA... root@sender')
    return 0


def cmd_serve(pa):
    """Forced command: run 'snapbtrex list|receive NAME' via sudo, nothing
    else. The sender asks for '[sudo -n] snapbtrex list|receive NAME'."""
    original = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    try:
        words = shlex.split(original)
    except ValueError:
        words = []
    if words[:2] == ["sudo", "-n"]:
        words = words[2:]
    elif words[:1] == ["sudo"]:
        words = words[1:]
    if (
        len(words) == 3
        and os.path.basename(words[0]) == "snapbtrex"
        and words[1] in ("list", "receive")
        and NAME.fullmatch(words[2])
    ):
        exe = _executable()
        args = [exe, words[1], words[2]]
        if os.geteuid() == 0:
            os.execv(exe, args)
        os.execvp("sudo", ["sudo", "-n", *args])
    log.error(f"snapbtrex serve: not allowed: {original!r}")
    return 1


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]

    legacy = [a for a in argv if a.split("=", 1)[0] in LEGACY_OPTIONS]
    if legacy:
        print(
            f"snapbtrex {__version__} reads its settings from a config file "
            f"(default {DEFAULT_CONFIG}) instead of options like {legacy[0]}, "
            f"see {README}",
            file=sys.stderr,
        )
        return 2

    pa = build_parser().parse_args(argv)
    # stdout of list is read by the sending host
    to_stderr = pa.command in ("list", "receive", "serve")
    setup_logging(pa.verbose, sys.stderr if to_stderr else sys.stdout)

    if pa.command == "serve":
        return cmd_serve(pa)

    try:
        if config.via_sudo():
            config.check_installation()
        cfg = config.load(pa.config)
    except ConfigError as e:
        log.error(str(e))
        return 1

    handler = {
        "run": cmd_run,
        "receive": cmd_receive,
        "list": cmd_list,
        "check": cmd_check,
    }[pa.command]
    return handler(pa, cfg)
