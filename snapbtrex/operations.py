#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause

# Author: Helge Jensen <hej@actua.dk>
# Author: Jonas von Malottki (yt) <yoshtec@gmx.net>
#
# Version history:
#
# 20150831 1.1 (yt)
# * made snapshots default to readonly
# * added EXEC as Keyword to find out on verbose what is actually executed
#
# 20160515 1.2 (yt)
# * remote linking to latest transferred snapshot
# * logging improvements
#
# 20160516 1.3 (yt)
# * remote deleting of snapshots
#
# 20160527 1.4 (yt)
# * Allowing just taking a snapshot without cleanup
#
# 20171202 1.5 (yt)
# * Local syncing of snapshots
# * Dry run mode
#
# 20171223 1.6 (yt)
# * Error handling
#
# 20180419 1.7 (yt)
# * Added --keep-only-latest modifier
# * --dry-run should not exit on deletion anymore
#
# 20191124 1.8 (yt)
# * fixed --sync-keep
#
#
# IDEA: change to different time format for integration with samba vfs
# https://www.samba.org/samba/docs/man/manpages/vfs_shadow_copy2.8.html


"""
The btrfs operations of snapbtrex: snapshots, cleanup, and transfers to
local and remote targets.

snapbtrex keeps snapshots named after their creation time in UTC
(snapbtrex.operations.DATE_FORMAT). You may manually add or remove
snapshots as you like.

The cleanup keeps at most target_backups snapshots and ensures that
target_freespace is available on the file system by selecting snapshots to
remove, but always keeps at least keep_backups.

snapbtrex will keep backups with exponentially increasing distance as
you go back in time. It does this by selecting snapshots to remove as
follows.

The snapshots to remove is selected by "scoring" each space between
snapshots, (newer,older). snapbtrex will remove the older of the two
snapshots in the space that have the lowest score.

The scoring mechanism integrates e^x from (now-newer) to (now-older)
so, new pairs will have high value, even if they are tightly packed,
while older pairs will have high value if they are far apart.

The mechanism is completely self-contained, and you can delete any
snapshot manually.

snapbtrex runs as root. Remote targets are reached via ssh, where snapbtrex
runs again (via sudo): 'snapbtrex list NAME' and 'snapbtrex receive NAME'.
The receiving host's own configuration decides where NAME goes, how many
snapshots it keeps and where the link to the newest one is.

btrfs receive makes a snapshot read-only when it is complete, so only those
count as received. A writable one is left over from a receive that did not
finish: it would be taken for the parent of the next transfer, which then
fails. When a receive fails, snapbtrex deletes what it created; what a crash
or a reboot left behind, the next receive deletes.
"""

import calendar
import contextlib
import fcntl
import itertools
import logging
import math
import os
import os.path
import shlex
import subprocess
import tempfile
import time

from .units import format_bytes, parse_rate

log = logging.getLogger("snapbtrex")

DATE_FORMAT = "%Y%m%d-%H%M%S"  # date format used for directories to clean

DEFAULT_KEEP_BACKUPS = 10

LOG_LOCAL = "Local  > "
LOG_REMOTE = "Remote > "
LOG_EXEC = "EXEC  >-> "
LOG_STDERR = "STDERR > "
LOG_OUTPUT = "OUTPUT > "


# bytes copied at once between btrfs send and btrfs receive
PIPE_CHUNK = 1024 * 1024

# find TIME_SCALE: t < 2**32 => e**(t/c) < 2**32
TIME_SCALE = math.ceil(float((2**32) / math.log(2**32)))


def timef(x):
    """Value growing exponentially with the snapshot time of x, None if x is
    not a snapshot name"""
    ts = timestamp(x)
    return None if ts is None else math.exp(ts / TIME_SCALE)


def timestamp(x):
    """Seconds since the epoch of snapshot name x (in UTC), None if x is not
    a snapshot name"""
    try:
        return calendar.timegm(time.strptime(os.path.split(x)[1], DATE_FORMAT))
    except ValueError:
        return None


def sorted_age(dirs, max_age):
    for xv, x in sorted((timestamp(y), y) for y in dirs):
        if xv < max_age:
            yield x


def first(it):
    for x in it:
        return x


def sorted_value(dirs):
    if len(dirs) <= 0:
        return dirs
    else:
        return _sorted_value(dirs)


def _sorted_value(dirs):
    # Iterate dirs, sorted by their relative value when deleted
    def poles(items):
        # Yield (items[0], items[1]), (items[1], items[2]), ... (items[n-1], items[n])
        rest = iter(items)
        last = next(rest)
        for n in rest:
            yield last, n
            last = n

    def all_but_last(items):
        # Yield items[0], ..., items[n-1]
        rest = iter(items)
        last = next(rest)
        for x in rest:
            yield last
            last = x

    # Remaining candidates for yield,
    # except the "max" one (latest)
    candidates = dict(
        all_but_last((x, xf) for xf, x in sorted((timef(y), y) for y in dirs) if xf)
    )
    # Keep going as long as there is anything to remove
    while len(candidates) > 1:
        # Get candidates ordered by timestamp (as v is monotonic in timestamp)
        remain = sorted((v, k) for k, v in candidates.items())
        # Find the "amount of information we loose by deleting the
        # latest of the pair"
        diffs = [
            (to_tf - frm_tf, frm, to) for ((frm_tf, frm), (to_tf, to)) in poles(remain)
        ]
        # Select the least important one
        _, _, mto = min(diffs)

        del candidates[mto]  # That's not a candidate any longer, it's got to go
        yield mto

    # also, we must delete the last entry
    yield next(iter(candidates.keys()))


class Operations:
    """The btrfs commands for the snapshots in path (None on the receiving
    side). snapbtrex runs as root, so they run without sudo."""

    def __init__(self, path=None):
        self.path = path

    def check_call(self, args, dry_safe=False, pass_fds=()):
        """Run args, log its output and return stdout; fail on exit code != 0.

        dry_safe marks commands that only read and run in dry-run mode too.
        pass_fds: file descriptors the command inherits
        """
        cmd_str = " ".join(args)
        log.info(LOG_EXEC + cmd_str)
        try:
            p = subprocess.run(
                args,
                check=False,
                capture_output=True,
                text=True,
                errors="replace",
                pass_fds=pass_fds,
            )
        except OSError as e:
            raise RuntimeError(f"failed {cmd_str}: {e}") from e
        if p.stderr:
            log.info(LOG_STDERR + p.stderr)
        if p.stdout:
            log.info(LOG_OUTPUT + p.stdout)
        if p.returncode != 0:
            reason = p.stderr.strip().splitlines()
            detail = reason[-1] if reason else f"exit code {p.returncode}"
            raise RuntimeError(f"failed {cmd_str}: {detail}")
        return p.stdout

    @staticmethod
    def _log_output(prefix, file):
        file.seek(0)
        text = file.read().decode(errors="replace")
        if text:
            log.info(prefix + text)

    def pipe(self, send_args, receive_args, rate_limit=0, pass_fds=()):
        """Run send_args | receive_args, e.g. btrfs send | btrfs receive.

        The data is copied in Python, limited to rate_limit bytes per second
        if it is not 0. Fails if either side fails. receive_args inherits the
        file descriptors pass_fds.
        """
        cmd_str = f"{' '.join(send_args)} | {' '.join(receive_args)}"
        log.info(LOG_EXEC + cmd_str)

        rate = parse_rate(rate_limit)
        # read less at once when limiting, to keep the rate smooth
        chunk = min(PIPE_CHUNK, max(4096, rate // 10)) if rate else PIPE_CHUNK

        # output goes to files: pipes could fill up and block both processes
        with tempfile.TemporaryFile() as send_err, tempfile.TemporaryFile() as recv_out:
            try:
                receiver = subprocess.Popen(
                    receive_args,
                    stdin=subprocess.PIPE,
                    stdout=recv_out,
                    stderr=recv_out,
                    pass_fds=pass_fds,
                )
            except OSError as e:
                raise RuntimeError(f"failed {cmd_str}: {e}") from e
            try:
                sender = subprocess.Popen(
                    send_args, stdout=subprocess.PIPE, stderr=send_err
                )
            except OSError as e:
                receiver.stdin.close()
                receiver.wait()
                raise RuntimeError(f"failed {cmd_str}: {e}") from e

            total = 0
            start = time.monotonic()
            try:
                while True:
                    data = sender.stdout.read1(chunk)
                    if not data:
                        break
                    receiver.stdin.write(data)
                    total += len(data)
                    if rate:
                        ahead = total / rate - (time.monotonic() - start)
                        if ahead > 0:
                            time.sleep(ahead)
            except BrokenPipeError:
                pass  # receiver stopped, its exit code tells why
            finally:
                # closing makes a still running sender stop with EPIPE
                sender.stdout.close()
                with contextlib.suppress(BrokenPipeError):
                    receiver.stdin.close()
            send_code = sender.wait()
            receive_code = receiver.wait()
            elapsed = time.monotonic() - start

            self._log_output(LOG_STDERR, send_err)
            self._log_output(LOG_OUTPUT, recv_out)

        log.info(
            f"{LOG_EXEC}transferred {format_bytes(total)} in {elapsed:.1f}s "
            f"({format_bytes(total / elapsed if elapsed else 0)}/s)"
        )
        if send_code != 0 or receive_code != 0:
            raise RuntimeError(
                f"failed {cmd_str}: send exit code {send_code}, "
                f"receive exit code {receive_code}"
            )
        return total

    # --- remote targets ---

    @staticmethod
    def ssh_args(target, *remote_cmd):
        """ssh command running remote_cmd on target (a RemoteTarget), quoted
        for the remote shell"""
        # BatchMode: fail instead of waiting for a password (e.g. in cron)
        args = ["ssh", "-o", "BatchMode=yes"]
        if target.identity_file:
            args += ["-o", "IdentitiesOnly=yes", "-i", target.identity_file]
        for option in target.ssh_options:
            args += ["-o", option]
        args += ["-p", str(target.port), target.destination, shlex.join(remote_cmd)]
        return args

    @staticmethod
    def remote_snapbtrex(target, *args):
        """snapbtrex on target, via sudo unless logging in as root"""
        cmd = [target.remote_command, *args]
        return ["sudo", "-n", *cmd] if target.sudo else cmd

    def remote_list(self, target):
        """Snapshots target has already received"""
        self.log_remote(f"list snapshots of {target.name} on {target.destination}")
        args = self.ssh_args(
            target, *self.remote_snapbtrex(target, "list", target.name)
        )
        output = self.check_call(args, dry_safe=True)
        return [d for d in output.splitlines() if timef(d)]

    def transfer(self, target):
        """Send the snapshots target does not have yet"""
        receive = self.ssh_args(
            target, *self.remote_snapbtrex(target, "receive", target.name)
        )
        for snap, parent in self.missing(self.remote_list(target)):
            self.send(snap, parent, receive, target.rate_limit)

    # --- local targets ---

    def sync_local(self, target):
        """Copy the snapshots target (a LocalTarget) does not have yet, then
        link and clean up there"""
        self.log_local(f"sync to {target.dir}")
        receive = ["btrfs", "receive", target.dir]
        for snap, parent in self.missing(self.complete_snapshots(target.dir)):
            with self.received(target.dir) as lock:
                self.send(snap, parent, receive, pass_fds=lock)
        self.finish(target.dir, target.keep, target.link)

    def missing(self, target_snaps):
        """(snapshot, parent) for the snapshots newer than the newest one both
        sides have, oldest first, each with its predecessor as parent; all of
        them if there is none in common, the first one without parent"""
        local_snaps = sorted(self.listdir())
        common = set(target_snaps).intersection(local_snaps)
        parent = max(common) if common else None
        if parent is not None:
            self.log_local(f"newest snapshot on both sides: {parent}")
        for snap in local_snaps:
            if parent is None or snap > parent:
                yield snap, parent
                parent = snap

    def send(self, snap, parent, receive_args, rate_limit=0, pass_fds=()):
        args = ["btrfs", "send"]
        if parent is None:
            self.log_local(f"send {snap} without parent")
        else:
            self.log_local(f"send {snap} with parent {parent}")
            args += ["-p", os.path.join(self.path, parent)]
        args.append(os.path.join(self.path, snap))
        self.pipe(args, receive_args, rate_limit, pass_fds)

    # --- receiving side ---

    def receive(self, rcv):
        """Receive one snapshot from stdin into rcv (a Receive), then link and
        clean up"""
        self.log_local(f"receive {rcv.name} into {rcv.dir}")
        with self.received(rcv.dir) as lock:
            self.check_call(["btrfs", "receive", rcv.dir], pass_fds=lock)
        self.finish(rcv.dir, rcv.keep, rcv.link)

    @contextlib.contextmanager
    def received(self, dir):
        """Lock dir for a btrfs receive into it, and check what it received.

        Yields the file descriptors btrfs receive has to inherit, so the lock
        lasts as long as snapbtrex or btrfs receive runs. With the lock, a
        writable snapshot in dir is left over from a receive that did not
        finish (a crash, a reboot), and is deleted. If this receive fails, the
        snapshots it created are deleted.
        """
        try:
            fd = os.open(dir, os.O_RDONLY | os.O_DIRECTORY)
        except OSError as e:
            raise RuntimeError(f"cannot receive into {dir}: {e.strerror}") from e
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError(
                    f"another receive into {dir} is still running"
                ) from None
            for name in self.listdir_path(dir):
                if not self.complete(os.path.join(dir, name)):
                    log.warning(
                        f"deleting incomplete snapshot {name} in {dir}, "
                        "left over from an interrupted receive"
                    )
                    self.unsnapx(os.path.join(dir, name))
            before = set(os.listdir(dir))
            try:
                yield (fd,)
                self._check_received(dir, sorted(set(os.listdir(dir)) - before))
            except RuntimeError:
                for name in sorted(set(os.listdir(dir)) - before):
                    if timef(name):
                        log.warning(f"deleting incomplete snapshot {name} in {dir}")
                        with contextlib.suppress(RuntimeError):
                            self.unsnapx(os.path.join(dir, name))
                raise
        finally:
            os.close(fd)

    def _check_received(self, dir, names):
        """names: what a successful btrfs receive created in dir"""
        others = [n for n in names if not timef(n)]
        if others:
            raise RuntimeError(
                f"received {', '.join(others)} in {dir}, not a snapshot name"
            )
        if not names:
            raise RuntimeError(f"btrfs receive created nothing in {dir}")
        for name in names:
            if not self.complete(os.path.join(dir, name)):
                raise RuntimeError(f"received {name} in {dir}, but it is writable")
            self.log_local(f"received {os.path.join(dir, name)}")

    @staticmethod
    def complete(snapshot):
        """Whether snapshot is read-only, as btrfs receive leaves a complete
        one. btrfs refuses to write to a read-only snapshot even for root."""
        return not os.access(snapshot, os.W_OK)

    def complete_snapshots(self, dir):
        """The snapshots in dir received completely"""
        return [
            n for n in self.listdir_path(dir) if self.complete(os.path.join(dir, n))
        ]

    def finish(self, dir, keep=None, link=None):
        """Link to the newest snapshot in dir, then thin out to keep"""
        if link is not None:
            self.link_latest(dir, link)
        if keep is not None:
            self.thin_out(dir, keep)

    def link_latest(self, dir, link):
        snaps = sorted(self.complete_snapshots(dir))
        if snaps:
            target = os.path.join(dir, snaps[-1])
            self.log_local(f"link {link} -> {target}")
            self.symlink(target, link)

    @staticmethod
    def symlink(target, link):
        """Point the symbolic link link to target, atomically"""
        if os.path.lexists(link) and not os.path.islink(link):
            raise RuntimeError(f"{link} exists and is not a symbolic link")
        tmp = os.path.join(os.path.dirname(link), f".{os.path.basename(link)}.new")
        try:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
            os.symlink(target, tmp)
            os.replace(tmp, link)
        except OSError as e:
            raise RuntimeError(f"cannot link {link} to {target}: {e}") from e

    def thin_out(self, dir, keep):
        """Delete snapshots in dir until keep are left, chosen like the
        cleanup does; the newest one always stays. Snapshots still being
        received do not count."""
        snaps = sorted(self.complete_snapshots(dir))
        if len(snaps) <= keep:
            self.log_local(f"{len(snaps)} snapshots in {dir}, keeping {keep}")
            return
        count = len(snaps) - keep
        self.log_local(f"deleting {count} of {len(snaps)} snapshots in {dir}")
        for name in itertools.islice(sorted_value(snaps), count):
            self.unsnapx(os.path.join(dir, name))

    # --- snapshots of this job ---

    def sync(self, dir):
        # syncing to be sure the operation is on the disc
        log.info(f"{LOG_LOCAL} sync filesystem {dir}")
        self.check_call(["btrfs", "filesystem", "sync", dir])
        log.info(f"{LOG_LOCAL} done sync filesystem {dir}")

    def unsnap(self, dir):
        self.unsnapx(os.path.join(self.path, dir))

    def unsnapx(self, dir):
        log.info(f"{LOG_LOCAL} remove snapshot {dir}")
        self.check_call(["btrfs", "subvolume", "delete", dir])
        log.info(f"{LOG_LOCAL} done remove snapshot {dir}")

    def freespace(self):
        # sync filesystem before assessing the free space
        self.sync(self.path)
        st = os.statvfs(self.path)
        log.info(f"{LOG_LOCAL} filesystem info: {st}")
        # https://www.spinics.net/lists/linux-btrfs/msg103660.html
        return st.f_bavail * st.f_bsize

    def listdir(self):
        return self.listdir_path(self.path)

    def listdir_path(self, target_path):
        return [d for d in os.listdir(target_path) if timef(d)]

    def snap(self, subvolume):
        """Take a read-only snapshot of subvolume, named after the time"""
        newdir = os.path.join(self.path, self.datestamp())
        log.info(f"{LOG_LOCAL} snapshotting {subvolume} to {newdir}")
        self.check_call(["btrfs", "subvolume", "snapshot", "-r", subvolume, newdir])
        self.sync(self.path)  # make sure the new snapshot is on the disk
        log.info(LOG_LOCAL + "done snapshotting")
        return newdir

    @staticmethod
    def datestamp(secs=None):
        return time.strftime(DATE_FORMAT, time.gmtime(secs))

    @staticmethod
    def log_local(message: str):
        log.info(LOG_LOCAL + message)

    @staticmethod
    def log_remote(message: str):
        log.info(LOG_REMOTE + message)

    def cleandir(self, targets):
        """Perform actual cleanup of using 'operations' until 'targets' are met"""

        keep_backups = targets.keep_backups
        keep_latest = targets.keep_latest
        target_fsp = targets.target_freespace
        target_backups = targets.target_backups
        max_age = targets.max_age
        was_above_target_freespace = None
        was_above_target_backups = None
        last_dirs = []

        self.log_local(
            f"Parameters for clean dir: keep_backups={keep_backups}, target_freespace={target_fsp}, "
            f"target_backups={target_backups}, max_age={max_age}, keep_latest={keep_latest}"
        )
        next_del = None

        while True:
            do_del = None
            dirs = sorted(self.listdir())
            dirs_len = len(dirs)
            if dirs_len <= 0:
                if next_del is None:
                    # nothing deleted yet: no snapshots, nothing to clean up
                    self.log_local("no snapshots to clean up")
                    break
                raise RuntimeError("No more directories to clean")
            elif dirs == last_dirs:
                raise RuntimeError(f"Could not delete last snapshot: {next_del}")
            else:
                last_dirs = dirs

            # check at least keep this amount of backups
            if keep_backups is not None and dirs_len <= keep_backups:
                self.log_local(
                    f"current amount of backups: {dirs_len} have to keep a minimum of {keep_backups}, "
                    f"stopping further deletion"
                )
                break

            if target_fsp is not None:
                fsp = self.freespace()
                # print "+++ ", fsp, target_fsp, fsp >= target_fsp
                if fsp >= target_fsp:
                    if was_above_target_freespace or was_above_target_freespace is None:
                        self.log_local(
                            f"Satisfied freespace target={target_fsp}; current free space={fsp}"
                        )
                        was_above_target_freespace = False
                    if do_del is None:
                        do_del = False
                else:
                    if was_above_target_freespace is None:
                        was_above_target_freespace = True
                    do_del = True

            if target_backups is not None:
                if dirs_len <= target_backups:
                    if was_above_target_backups or was_above_target_backups is None:
                        self.log_local(
                            f"Satisfied target number of backups: {target_backups} with {dirs_len}"
                        )
                        was_above_target_backups = False
                    if do_del is None:
                        do_del = False
                else:
                    if was_above_target_backups is None:
                        was_above_target_backups = True
                    do_del = True

            if not do_del:
                break

            next_del = None
            if keep_latest:
                # keep only the latest: delete the oldest snapshot first
                next_del = first(dirs)
            elif max_age is not None:
                oldest = time.time() - max_age
                next_del = first(sorted_age(dirs, oldest))
                if next_del is not None:
                    self.log_local(
                        f"deleting backups older than '{self.datestamp(oldest)}'"
                    )
            if next_del is None:
                next_del = first(sorted_value(dirs))
            if next_del is None:
                self.log_local("No more backups left")
                break
            else:
                self.unsnap(next_del)


class DryOperations(Operations):
    """Only logs the commands that would change something"""

    def __init__(self, path=None):
        super().__init__(path=path)
        self.dirs = None

    def check_call(self, args, dry_safe=False, pass_fds=()):
        cmd_str = " ".join(args)
        if dry_safe:
            log.info(LOG_EXEC + "executing dry-safe command: " + cmd_str)
            return super().check_call(args, dry_safe, pass_fds)
        log.info(LOG_EXEC + cmd_str)
        return ""

    def pipe(self, send_args, receive_args, rate_limit=0, pass_fds=()):
        parse_rate(rate_limit)
        log.info(f"{LOG_EXEC}{' '.join(send_args)} | {' '.join(receive_args)}")

    @contextlib.contextmanager
    def received(self, dir):
        yield ()

    @staticmethod
    def symlink(target, link):
        log.info(f"{LOG_EXEC}ln -sfn {target} {link}")

    # added to simulate also the deletion of snapshots
    def listdir(self):
        if self.dirs is None:
            self.dirs = [d for d in os.listdir(self.path) if timef(d)]
        return self.dirs

    def unsnap(self, dir):
        Operations.unsnap(self, dir)
        self.dirs.remove(dir)


class FakeOperations(DryOperations):
    """For tests: snapshots and free space only exist in memory"""

    def __init__(self, path, dirs=None, space=None, snap_space=None):
        super().__init__(path=path)
        self.dirs = {} if dirs is None else dirs
        self.space = 0 if space is None else space
        self.snap_space = 1 if snap_space is None else snap_space

    def snap(self, subvolume):
        self.dirs[self.datestamp()] = self.snap_space
        return Operations.snap(self, subvolume)

    def unsnap(self, dir):
        self.space += self.dirs[dir]
        Operations.unsnap(self, dir)
        del self.dirs[dir]

    def listdir(self):
        log.info(f"listdir() = {self.dirs.keys()}")
        return self.dirs.keys()

    def listdir_path(self, target_path):
        dirs = ["20101201-030000", "20101201-040000", "20101201-050000"]
        log.info(f"listdir_path() values={dirs}")
        return dirs

    @staticmethod
    def complete(snapshot):
        return True

    def remote_list(self, target):
        dirs = [
            "20101201-030000",
            "20101201-040000",
            "20101201-050000",
            "20101201-070000",
        ]
        log.info(f"remote_list() {target.destination} {target.name}: {dirs}")
        return dirs

    def freespace(self):
        log.info(f"freespace() = {self.space}")
        return self.space
