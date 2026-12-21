# SPDX-License-Identifier: BSD-2-Clause
"""
The configuration file of snapbtrex (TOML, default /etc/snapbtrex.toml).

The sending host describes one ``[snapshot.NAME]`` table per subvolume, with
any number of ``[[snapshot.NAME.remote]]`` and ``[[snapshot.NAME.local]]``
targets. The receiving host describes what it accepts in ``[receive.NAME]``
tables: the sender only names the table, the receiver decides directory,
retention and link.

snapbtrex runs as root (via sudo), so the file is only read when root owns
it and nobody else can change it (see check_trusted()).
"""

import dataclasses
import os
import re
import stat
import tomllib

from .operations import DEFAULT_KEEP_BACKUPS
from .units import parse_age, parse_rate, parse_size

DEFAULT_CONFIG = "/etc/snapbtrex.toml"

# names of jobs and receive tables, the only thing sent over ssh
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


class ConfigError(ValueError):
    """Invalid or untrusted configuration"""


@dataclasses.dataclass(frozen=True)
class RemoteTarget:
    """Sends the snapshots of a job to [receive.NAME] on another host"""

    host: str
    name: str
    user: str | None = None
    port: int = 22
    rate_limit: int = 0
    identity_file: str | None = None
    ssh_options: tuple[str, ...] = ()
    remote_command: str = "snapbtrex"

    @property
    def destination(self):
        return f"{self.user}@{self.host}" if self.user else self.host

    @property
    def sudo(self):
        """snapbtrex has to run via sudo on the remote host"""
        return self.user != "root"


@dataclasses.dataclass(frozen=True)
class LocalTarget:
    """Copies the snapshots of a job to another local (btrfs) file system"""

    dir: str
    keep: int | None = None
    link: str | None = None


@dataclasses.dataclass(frozen=True)
class Job:
    """One subvolume: snapshot, transfer to the targets, clean up.

    The cleanup attributes have the names Operations.cleandir() reads.
    """

    name: str
    dir: str
    subvolume: str | None = None
    target_backups: int | None = None
    target_freespace: int | None = None
    max_age: int | None = None
    keep_backups: int = DEFAULT_KEEP_BACKUPS
    keep_latest: bool = False
    remote: tuple[RemoteTarget, ...] = ()
    local: tuple[LocalTarget, ...] = ()

    @property
    def cleanup(self):
        return self.target_backups is not None or self.target_freespace is not None


@dataclasses.dataclass(frozen=True)
class Receive:
    """What the receiving host accepts as NAME"""

    name: str
    dir: str
    keep: int | None = None
    link: str | None = None


@dataclasses.dataclass(frozen=True)
class Config:
    path: str
    jobs: dict[str, Job]
    receive: dict[str, Receive]


# --- value checks, each takes the value and its location for messages ---


def _str(value, where):
    if not isinstance(value, str) or not value or "\0" in value or "\n" in value:
        raise ConfigError(f"{where}: expected a non-empty string")
    return value


def _path(value, where):
    value = _str(value, where)
    if not value.startswith("/"):
        raise ConfigError(f"{where}: {value!r} is not an absolute path")
    return value


def _name(value, where):
    value = _str(value, where)
    if not NAME.fullmatch(value):
        raise ConfigError(
            f"{where}: {value!r} is not a valid name "
            "(letters, digits, '_', '.', '-', starting with a letter or digit)"
        )
    return value


def _ssh_word(value, where):
    """host or user: must not be taken for an ssh option"""
    value = _str(value, where)
    if value.startswith("-") or any(c.isspace() for c in value):
        raise ConfigError(f"{where}: invalid value {value!r}")
    return value


def _int(minimum, maximum=None):
    def check(value, where):
        # bool is a subclass of int, but true = 1 backup is surely a mistake
        if not isinstance(value, int) or isinstance(value, bool):
            raise ConfigError(f"{where}: expected a whole number")
        if value < minimum or (maximum is not None and value > maximum):
            raise ConfigError(f"{where}: {value} is out of range")
        return value

    return check


def _bool(value, where):
    if not isinstance(value, bool):
        raise ConfigError(f"{where}: expected true or false")
    return value


def _units(parse, what):
    def check(value, where):
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise ConfigError(f"{where}: expected a number or a string like {what}")
        try:
            return parse(value)
        except ValueError as e:
            raise ConfigError(f"{where}: {e}") from None

    return check


def _ssh_options(value, where):
    if not isinstance(value, list):
        raise ConfigError(f"{where}: expected a list of strings")
    return tuple(_str(v, f"{where}[{i}]") for i, v in enumerate(value))


def _table(value, where, fields, required=()):
    """Check a TOML table against fields (key -> check), return the values"""
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: expected a table")
    unknown = sorted(set(value) - set(fields))
    if unknown:
        raise ConfigError(f"{where}: unknown key {', '.join(unknown)}")
    missing = [k for k in required if k not in value]
    if missing:
        raise ConfigError(f"{where}: missing key {', '.join(missing)}")
    return {
        k: check(value[k], f"{where}.{k}") for k, check in fields.items() if k in value
    }


def _list_of_tables(value, where):
    if not isinstance(value, list):
        raise ConfigError(f"{where}: expected [[{where}]] tables")
    return value


_REMOTE = {
    "host": _ssh_word,
    "name": _name,
    "user": _ssh_word,
    "port": _int(1, 65535),
    "rate_limit": _units(parse_rate, "'10m'"),
    "identity_file": _path,
    "ssh_options": _ssh_options,
    "remote_command": _ssh_word,
}

# keep: the newest snapshot is the parent of the next transfer, it always stays
_LOCAL = {"dir": _path, "keep": _int(1), "link": _path}

_JOB = {
    "subvolume": _path,
    "dir": _path,
    "target_backups": _int(0),
    "target_freespace": _units(parse_size, "'50G'"),
    "max_age": _units(parse_age, "'4w'"),
    "keep_backups": _int(0),
    "keep_only_latest": _bool,
    # checked separately
    "remote": lambda value, where: value,
    "local": lambda value, where: value,
}

_RECEIVE = {"dir": _path, "keep": _int(1), "link": _path}


def _job(name, value):
    where = f"snapshot.{name}"
    _name(name, where)
    fields = _table(value, where, _JOB, required=("dir",))
    remote = tuple(
        RemoteTarget(
            **{"name": name, **_table(t, f"{where}.remote[{i}]", _REMOTE, ("host",))}
        )
        for i, t in enumerate(
            _list_of_tables(fields.pop("remote", []), f"{where}.remote")
        )
    )
    local = tuple(
        LocalTarget(**_table(t, f"{where}.local[{i}]", _LOCAL, ("dir",)))
        for i, t in enumerate(
            _list_of_tables(fields.pop("local", []), f"{where}.local")
        )
    )
    if "keep_only_latest" in fields:
        fields["keep_latest"] = fields.pop("keep_only_latest")
    job = Job(name=name, remote=remote, local=local, **fields)
    for t in local:
        if _same(t.dir, job.dir):
            raise ConfigError(f"{where}.local: dir is the snapshot dir of the job")
    return job


def _same(a, b):
    return os.path.normpath(a) == os.path.normpath(b)


def parse(data, path="<config>"):
    """Build a Config from the parsed TOML data, or raise ConfigError"""
    unknown = sorted(set(data) - {"snapshot", "receive"})
    if unknown:
        raise ConfigError(f"{path}: unknown table {', '.join(unknown)}")

    snapshot = data.get("snapshot", {})
    if not isinstance(snapshot, dict):
        raise ConfigError(f"{path}: expected [snapshot.NAME] tables")
    jobs = {name: _job(name, value) for name, value in snapshot.items()}
    dirs = {}
    for job in jobs.values():
        other = dirs.setdefault(os.path.normpath(job.dir), job.name)
        if other != job.name:
            raise ConfigError(
                f"snapshot.{job.name}: same dir as snapshot.{other}, "
                "their cleanups would delete each other's snapshots"
            )

    receive_tables = data.get("receive", {})
    if not isinstance(receive_tables, dict):
        raise ConfigError(f"{path}: expected [receive.NAME] tables")
    receive = {}
    for name, value in receive_tables.items():
        where = f"receive.{name}"
        _name(name, where)
        receive[name] = Receive(
            name=name, **_table(value, where, _RECEIVE, required=("dir",))
        )

    return Config(path=path, jobs=jobs, receive=receive)


# --- trust: snapbtrex runs as root, so only root may be able to change it ---


def _untrusted(st, is_dir):
    """Reason why a file or directory with stat result st could be changed by
    someone other than root, or None"""
    if st.st_uid != 0:
        return "not owned by root"
    writable = st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    # like /tmp: others may create entries, but not replace root's
    if writable and not (is_dir and st.st_mode & stat.S_ISVTX):
        return "writable by group or others"
    return None


def _untrusted_parent(path):
    """(directory, reason) for the first parent directory of path that is not
    trusted, or None"""
    parent = os.path.dirname(path)
    while True:
        reason = _untrusted(os.stat(parent), is_dir=True)
        if reason:
            return parent, reason
        if parent == "/":
            return None
        parent = os.path.dirname(parent)


def check_trusted(path, st=None):
    """Raise ConfigError unless path (with stat result st, if given) and all
    its parent directories are owned by root and only writable by root"""
    real = os.path.realpath(path)
    st = os.stat(real) if st is None else st
    if not stat.S_ISREG(st.st_mode):
        raise ConfigError(f"{path}: not a regular file")
    reason = _untrusted(st, is_dir=False)
    if reason:
        raise ConfigError(f"{path}: {reason}, refusing to use it as root")
    bad = _untrusted_parent(real)
    if bad:
        raise ConfigError(f"{path}: directory {bad[0]} is {bad[1]}")


def load(path=DEFAULT_CONFIG):
    """Read and check the config file. As root, only a trusted file is read."""
    try:
        with open(path, "rb") as f:
            if os.geteuid() == 0:
                check_trusted(path, os.fstat(f.fileno()))
            data = tomllib.load(f)
    except OSError as e:
        raise ConfigError(f"cannot read {path}: {e.strerror}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None
    return parse(data, path)


def via_sudo():
    """Running as root on behalf of another user (sudo, sudo-rs or doas)"""
    return os.geteuid() == 0 and bool(
        os.environ.get("SUDO_USER") or os.environ.get("DOAS_USER")
    )


def check_installation(package=None):
    """Raise ConfigError if a non-root user could change snapbtrex's own code,
    e.g. after 'pip install --user': running it via sudo would hand them root"""
    package = package or os.path.dirname(os.path.realpath(__file__))
    bad = None
    for entry in sorted(os.listdir(package)):
        if entry.endswith(".py"):
            path = os.path.join(package, entry)
            reason = _untrusted(os.stat(path), is_dir=False)
            if reason:
                bad = path, reason
                break
    bad = bad or _untrusted_parent(os.path.join(package, "__init__.py"))
    if bad:
        raise ConfigError(
            f"{bad[0]} is {bad[1]}: install snapbtrex as root to run it via sudo"
        )
