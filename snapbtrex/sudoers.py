# SPDX-License-Identifier: BSD-2-Clause
"""
Generate sudoers rules for a given snapbtrex invocation.

The generated rules use regular expressions, which sudo supports since
version 1.9.10, see:
https://www.sudo.ws/posts/2022/03/sudo-1.9.10-using-regular-expressions-in-the-sudoers-file/

Unlike the classic wildcard rules (``/bin/btrfs send*``), each rule only
allows the exact btrfs (or ln) command line snapbtrex runs for the given
paths, with the snapshot name restricted to snapbtrex's date format.
"""

import getpass
import re
import shlex
import subprocess

# sudoers matches the command path separately from the arguments, so the
# path may be a regular expression too. This covers /bin, /sbin, /usr/bin and
# /usr/sbin, which differ between Linux distributions.
BTRFS_CMD = "^/(usr/)?s?bin/btrfs$"
LN_CMD = "^/(usr/)?bin/ln$"

# matches snapbtrex.operations.DATE_FORMAT ("%Y%m%d-%H%M%S")
SNAPSHOT_NAME = "[0-9]{8}-[0-9]{6}"

RUNAS_TAGS = "ALL=(root:nobody) NOPASSWD:NOEXEC:"

MIN_SUDO_VERSION = (1, 9, 10)

# characters that may appear in a path as they are
_PLAIN = re.compile(r"[A-Za-z0-9/_@%~-]")
# characters that are regular expression operators, written as a bracket
# expression, so no backslash is needed (backslashes are unescaped by the
# sudoers parser before the regular expression is compiled)
_BRACKETED = set(".+")


def escape_path(path):
    """Escape a path for use in a sudoers regular expression.

    A trailing slash is removed. Paths with characters that would need sudoers
    or shell escaping (white space, quotes, '#', '\\', ',', ':', '=', '*', ...)
    are refused: snapbtrex does not quote all paths when calling sudo either.
    """
    stripped = path.rstrip("/") or "/"
    out = []
    for c in stripped:
        if _PLAIN.fullmatch(c):
            out.append(c)
        elif c in _BRACKETED:
            out.append(f"[{c}]")
        else:
            raise ValueError(
                f"unsupported character {c!r} in path {path!r}: "
                "use a path with letters, digits and '/._-+@%~' only"
            )
    return "".join(out)


def dir_regex(path):
    """Regex for a directory passed to btrfs as given, trailing slash optional"""
    escaped = escape_path(path)
    return escaped if escaped == "/" else escaped + "/?"


def snap_regex(path):
    """Regex for a snapshot inside path, as built by os.path.join(path, snap)"""
    escaped = escape_path(path)
    prefix = "" if escaped == "/" else escaped
    return f"{prefix}/{SNAPSHOT_NAME}"


def rule(user, cmd, args_regex):
    return f"{user} {RUNAS_TAGS} {cmd} ^{args_regex}$"


def split_remote_host(remote_host):
    """'user@host' -> ('user', 'host'), 'host' -> (None, 'host')"""
    if remote_host and "@" in remote_host:
        user, host = remote_host.rsplit("@", 1)
        return user, host
    return None, remote_host


def sender_rules(pa, user):
    """Rules for the host snapbtrex runs on, as (comment, rule) tuples"""
    rules = []
    path = pa.path
    cleanup = pa.target_freespace is not None or pa.target_backups is not None

    if pa.snap:
        rules.append(
            (
                "--snap: take a read-only snapshot",
                rule(
                    user,
                    BTRFS_CMD,
                    f"subvolume snapshot -r {dir_regex(pa.snap)} {snap_regex(path)}",
                ),
            )
        )
    if pa.snap or pa.target_freespace is not None:
        rules.append(
            (
                "--snap / --target-freespace: sync the filesystem",
                rule(user, BTRFS_CMD, f"filesystem sync {dir_regex(path)}"),
            )
        )
    if cleanup:
        rules.append(
            (
                "--target-backups / --target-freespace: delete old snapshots",
                rule(user, BTRFS_CMD, f"subvolume delete {snap_regex(path)}"),
            )
        )
    if pa.remote_host is not None or pa.remote_dir is not None:
        rules.append(
            (
                "--remote-host: send snapshots (with and without parent)",
                rule(
                    user,
                    BTRFS_CMD,
                    f"send( -p {snap_regex(path)})? {snap_regex(path)}",
                ),
            )
        )
    if pa.sync_dir is not None:
        rules.append(
            (
                "--sync-target: send snapshots (with and without parent)",
                rule(
                    user,
                    BTRFS_CMD,
                    f"send( -v -p {snap_regex(path)})? {snap_regex(path)}",
                ),
            )
        )
        rules.append(
            (
                "--sync-target: receive snapshots",
                rule(user, BTRFS_CMD, f"receive( -v)? {dir_regex(pa.sync_dir)}"),
            )
        )
        if pa.sync_keep is not None:
            rules.append(
                (
                    "--sync-keep: delete old synced snapshots",
                    rule(
                        user, BTRFS_CMD, f"subvolume delete {snap_regex(pa.sync_dir)}"
                    ),
                )
            )
    return rules


def receiver_rules(pa, user):
    """Rules for the remote host, as (comment, rule) tuples"""
    if pa.remote_helper:
        from . import remotehelper

        helper = remotehelper.check_helper_path(pa.remote_helper)
        return [
            (
                "--remote-helper: create it with --remote-helper-script",
                remotehelper.sudoers_rule(user, helper),
            )
        ]
    rules = [
        (
            "--remote-dir: receive snapshots",
            rule(user, BTRFS_CMD, f"receive {dir_regex(pa.remote_dir)}"),
        )
    ]
    if pa.remote_link is not None:
        rules.append(
            (
                "--remote-link: link the latest snapshot",
                rule(
                    user,
                    LN_CMD,
                    f"-sfn {snap_regex(pa.remote_dir)} {dir_regex(pa.remote_link)}",
                ),
            )
        )
    if pa.remote_keep is not None:
        rules.append(
            (
                "--remote-keep: delete old remote snapshots",
                rule(user, BTRFS_CMD, f"subvolume delete {snap_regex(pa.remote_dir)}"),
            )
        )
    return rules


def sudo_info():
    """Name and version of the local sudo, e.g. ("sudo", (1, 9, 15)) or
    ("sudo-rs", (0, 2, 8)), or None if unknown"""
    try:
        result = subprocess.run(
            ["sudo", "-V"], capture_output=True, text=True, check=False
        )
    except OSError:
        return None
    # sudo-rs prints its version to stderr
    return parse_sudo_version(result.stdout + result.stderr)


def parse_sudo_version(out):
    """Parse the output of sudo -V, see sudo_info()"""
    name = "sudo-rs" if re.search(r"sudo-rs", out, re.IGNORECASE) else "sudo"
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    if not m:
        return None
    return name, tuple(int(x) for x in m.groups())


def warnings(sudo):
    """Warnings about the local sudo (from sudo_info()), as text lines"""
    if sudo is None:
        return []
    name, version = sudo
    v = ".".join(map(str, version))
    if name == "sudo-rs":
        msg = (
            f"local sudo is sudo-rs {v}, which does not support regular "
            "expressions: these rules will not work here. Switch to the original "
            "sudo (Ubuntu: update-alternatives --config sudo), run snapbtrex as "
            "root, and use --remote-helper for the receiving host."
        )
        return [msg]
    if version < MIN_SUDO_VERSION:
        return [f"local sudo is {v}, these rules need 1.9.10 or newer."]
    return []


def _section(title, filename, rules, host_hint):
    lines = [
        f"# {title}",
        f"# file: {filename} on {host_hint}",
        f"#   install with: sudo visudo -f {filename}",
    ]
    for comment, r in rules:
        lines.append(f"# {comment}")
        lines.append(r)
    return "\n".join(lines) + "\n"


def generate(pa, argv, sudo=None):
    """Return the sudoers file content(s) for the parsed arguments pa as text"""
    user = pa.sudoers_user or getpass.getuser()
    remote_user, remote_host = split_remote_host(pa.remote_host)
    remote_user = remote_user or user

    out = [
        "# sudoers rules generated by snapbtrex for:",
        "#   snapbtrex " + shlex.join(a for a in argv if a != "--sudoers"),
        "# requires sudo >= 1.9.10 (regular expressions in sudoers) on every host,",
        "# sudo-rs does not support them; check with: sudo -V",
    ]
    out.extend(f"# WARNING: {w}" for w in warnings(sudo))
    if user == "root":
        out.append("# NOTE: running as root needs no sudoers rules, use --sudoers-user")
    if pa.dry_run or pa.test:
        out.append("# NOTE: --dry-run / --test only run 'ls' on the remote host")
    for p in (pa.path, pa.snap, pa.sync_dir, pa.remote_dir):
        if p and not p.startswith("/"):
            out.append(
                f"# WARNING: relative path {p!r}: sudo sees it exactly as given, "
                "use absolute paths"
            )
    out.append("")

    out.append(
        _section(
            "sending host",
            "/etc/sudoers.d/90_snapbtrsnd",
            sender_rules(pa, user),
            "this host",
        )
    )
    if pa.remote_host is not None and pa.remote_dir is not None:
        out.append(
            _section(
                "receiving host",
                "/etc/sudoers.d/90_snapbtrrcv",
                receiver_rules(pa, remote_user),
                remote_host,
            )
        )
        if not pa.remote_helper:
            out.append("# receiving host with sudo-rs: see --remote-helper\n")
    return "\n".join(out)
