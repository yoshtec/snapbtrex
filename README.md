# snapbtrex

snapbtrex is a small utility that keeps snapshots of btrfs filesystems and optionally sends them to remote systems
or other local file systems.

The script came originally from <https://btrfs.wiki.kernel.org/index.php/SnapBtr> . This is an extended version which is
capable of transferring snapshots to remote systems.

You can run it regularly (for example from cron), or once in a while, to maintain an "interesting" (see below) set of
snapshots (backups). You may manually add or remove snapshots as you like, name them like snapbtrex does, by the time in UTC
(`%Y%m%d-%H%M%S`, e.g. `20240131-235959`).

It will keep at most `target_backups` snapshots and ensure that `target_freespace` is available on the file system by
selecting snapshots to remove. Using `keep_backups`, you can ensure that at least some backups are kept, even if
`target_freespace` cannot be satisfied.

snapbtrex will keep backups with exponentially increasing distance as you go back in time. It does this by selecting
snapshots to remove as follows.

The snapshots to remove is selected by "scoring" each space between snapshots, (newer, older). snapbtrex will remove the
older of the two snapshots in the space that have the lowest score.

The scoring mechanism integrates e^x from (now-newer) to (now-older)
so, new pairs will have high value, even if they are tightly packed, while older pairs will have high value if they are
far apart.

Alternatively you can also keep only the latest snapshots via `keep_only_latest` or set a maximum age for your snapshots
with `max_age`.

## Installation

snapbtrex runs as root, usually via `sudo`, so install it as root, on every host that takes snapshots or receives them:

```sh
sudo pipx install --global snapbtrex
# or, with the Python of your distribution:
sudo pip install --break-system-packages snapbtrex
```

snapbtrex needs Python 3.11 or newer and the btrfs tools (`btrfs-progs`). When it runs via `sudo` (or `doas`), it
refuses to start if a user other than root could change its own files, for example after `pip install --user`: that
user would get root.

## Configuration

All settings are in `/etc/snapbtrex.toml` (or the file given with `--config`). As root, snapbtrex only reads it if root
owns it and nobody else can write to it or to one of its directories.

A sending host has one `[snapshot.NAME]` table per subvolume, with any number of remote and local targets. A
receiving host has one `[receive.NAME]` table per name it accepts. A host can be both.

```toml
# Sending host: snapshot /mnt/btrfs/@home, keep 10 snapshots locally,
# send them to two hosts and copy them to a local archive disk.
[snapshot.home]
subvolume = "/mnt/btrfs/@home"
dir = "/mnt/btrfs/.snapshots/home"
target_backups = 10
keep_backups = 3

[[snapshot.home.remote]]
host = "backup.example.org"
user = "snapbtr"
rate_limit = "10m"

[[snapshot.home.remote]]
host = "offsite.example.org"
user = "snapbtr"
port = 2222
name = "laptop-home"

[[snapshot.home.local]]
dir = "/mnt/archive/home"
keep = 20

# Receiving host (e.g. backup.example.org): what arrives as "home" goes to
# /mnt/btrfs/.backup/home, 50 snapshots are kept there.
[receive.home]
dir = "/mnt/btrfs/.backup/home"
keep = 50
link = "/mnt/btrfs/.backup/home-current"
```

`snapbtrex check` checks the config file and shows what it means, the SSH commands for the remote targets and the
lines for sudoers and `authorized_keys`.

### `[snapshot.NAME]`

| Key                | Meaning                                                                                                      |
| ------------------ | ------------------------------------------------------------------------------------------------------------ |
| `dir`              | directory of the snapshots of this job (required)                                                            |
| `subvolume`        | take a read-only snapshot of this subvolume on every run; without it, snapbtrex only transfers and cleans up |
| `target_backups`   | clean up until at most this many snapshots are left                                                          |
| `target_freespace` | clean up until this much space is free, e.g. `"50G"` (suffixes `K`, `M`, `G`, `T`)                           |
| `max_age`          | delete snapshots older than this first, e.g. `"4w"` (suffixes `s`, `m`, `h`, `d`, `w`, `y`)                  |
| `keep_backups`     | keep at least this many snapshots, even if the targets above are not met (default 10)                        |
| `keep_only_latest` | `true`: delete the oldest snapshots instead of thinning them out                                             |

Cleanup only happens with `target_backups` or `target_freespace`.

### `[[snapshot.NAME.remote]]`

| Key              | Meaning                                                                                    |
| ---------------- | ------------------------------------------------------------------------------------------ |
| `host`           | host to send the snapshots to (required)                                                   |
| `user`           | user to log in as; snapbtrex then runs there via `sudo`, except for `root`                 |
| `port`           | SSH port (default 22)                                                                      |
| `name`           | the `[receive.NAME]` table on the receiving host (default: the name of the snapshot table) |
| `rate_limit`     | bytes per second, e.g. `"10m"` (suffixes `k`, `m`, `g`, `t`, default 0: no limit)          |
| `identity_file`  | SSH key to use (default: root's keys, snapbtrex runs as root)                              |
| `ssh_options`    | list of further SSH options, each passed with `-o`, e.g. `["UserKnownHostsFile=/etc/x"]`   |
| `remote_command` | snapbtrex on the receiving host (default `snapbtrex`, found via sudo's `secure_path`)      |

### `[[snapshot.NAME.local]]`

| Key    | Meaning                                                                    |
| ------ | -------------------------------------------------------------------------- |
| `dir`  | directory on another btrfs file system to copy the snapshots to (required) |
| `keep` | thin out to this many snapshots there (at least 1, default: keep all)      |
| `link` | symbolic link to update to the newest snapshot there                       |

### `[receive.NAME]`

| Key    | Meaning                                                                                                       |
| ------ | ------------------------------------------------------------------------------------------------------------- |
| `dir`  | directory to receive the snapshots in (required), on btrfs and mounted via the root volume of the file system |
| `keep` | thin out to this many snapshots after each received one (at least 1, default: keep all)                       |
| `link` | symbolic link to update to the newest snapshot                                                                |

## Running

```sh
sudo snapbtrex run              # all [snapshot.NAME] jobs
sudo snapbtrex run home         # only [snapshot.home]
sudo snapbtrex run --dry-run -v # show what would happen, change nothing
snapbtrex check                 # check the config file
```

`run` takes the snapshot, sends it to the remote targets, copies it to the local targets and cleans up, for each job.
If a step fails, snapbtrex prints an `ERROR:` line to stderr and exits with code 1; the other steps and jobs still
run (a failed snapshot stops its job right away). `--verbose` (`-v`) logs every step and command to stdout.
A dry run also works without root, as far as the files are readable; it then cannot use root's SSH key.

From root's crontab, every day at 4:10 am, with a log file; cron mails the errors to you if mail is set up:

```sh
10 4 * * * snapbtrex run --verbose >> /var/log/snapbtrex.log
```

To run it as another user, e.g. `snapbtr`, allow that user to run snapbtrex as root with
`sudo visudo -f /etc/sudoers.d/snapbtrex` (`snapbtrex check` shows the path of snapbtrex):

```text
snapbtr ALL=(root) NOPASSWD: /usr/local/bin/snapbtrex
```

The line has no arguments, so it works with sudo and with sudo-rs, the default `sudo` since Ubuntu 25.10. snapbtrex
only does what the config file says, so the user cannot do anything else as root with it.

## Transferring Snapshots to Remote Hosts

snapbtrex uses `btrfs send` and `btrfs receive` via SSH. The sending host asks the receiving host which snapshots it
already has (`snapbtrex list NAME`), and sends the newer ones, each based on the one before
(`btrfs send -p ... | ssh ... snapbtrex receive NAME`). The sending host only names the `[receive.NAME]` table: the
receiving host's own config decides where the snapshots go, how many it keeps and where the link points to. No paths
and no delete commands go over SSH.

A snapshot only counts as received once `btrfs receive` has finished it, which makes it read-only at the end. If a
transfer is interrupted, the receiving side deletes the incomplete, writable snapshot. If the receiving host crashed
or rebooted, the next receive deletes it, and the snapshot is sent again. Only one receive into a directory runs at a
time; a second one fails with `another receive into DIR is still running`. The same applies to local targets.
Do not make snapshots in a receiving directory or a local target writable: snapbtrex takes them for incomplete
ones and deletes them.

If the connection breaks without the receiving host noticing, its `btrfs receive` waits for data until sshd gives up
on the connection, by default after about two hours, and receives into that directory fail until then. With
`ClientAliveInterval 60` in the `sshd_config` of the receiving host, sshd notices within a few minutes.

Setup, with the user `snapbtr` on the receiving host:

1\. Install snapbtrex as root on both hosts, see [Installation](#installation).

2\. On the receiving host, create the user and allow it to run snapbtrex as root:

```sh
sudo adduser snapbtr
sudo visudo -f /etc/sudoers.d/snapbtrex
# snapbtr ALL=(root) NOPASSWD: /usr/local/bin/snapbtrex
```

Add a `[receive.NAME]` table for every name it accepts to its `/etc/snapbtrex.toml`.

3\. On the sending host, snapbtrex runs as root, so it uses root's SSH key and known hosts. Create a key, copy it to
the receiving host and accept its host key:

```sh
sudo ssh-keygen -t ed25519 -f /root/.ssh/snapbtrex_ed25519 -N ""
sudo ssh-copy-id -i /root/.ssh/snapbtrex_ed25519 snapbtr@backup.example.org
sudo ssh -i /root/.ssh/snapbtrex_ed25519 snapbtr@backup.example.org true
```

and add `identity_file = "/root/.ssh/snapbtrex_ed25519"` to the remote target.

4\. Optional, but recommended: on the receiving host, limit the key to snapbtrex, in `~snapbtr/.ssh/authorized_keys`,
as one line with these options in front (`from=` limits it to the sender's address):

```text
restrict,from="12.34.56.78",command="/usr/local/bin/snapbtrex serve" ssh-ed25519 AAAA... root@sender
```

`snapbtrex serve` only lets `snapbtrex list NAME` and `snapbtrex receive NAME` through and runs them via sudo; the key
cannot be used for a shell, port forwarding or anything else.

5\. Test it on the sending host: `sudo snapbtrex run --dry-run --verbose` already asks the receiving host for its
snapshots.

With `user = "root"`, snapbtrex logs in as root and needs no sudo on the receiving host; then use the forced command of
step 4 in root's `authorized_keys`.

## Migrating from snapbtrex 2

snapbtrex 3 reads its settings from the config file instead of the command line, and runs as root on both hosts. The
regular expression sudoers rules of `--sudoers` are not needed anymore: replace them with the one line from
[Running](#running), on the receiving host too. Install snapbtrex 3 on the receiving host as well.

| snapbtrex 2                   | snapbtrex 3                                      |
| ----------------------------- | ------------------------------------------------ |
| `--path`, `-p`                | `dir` in `[snapshot.NAME]`                       |
| `--snap`, `-s`                | `subvolume`                                      |
| `--no-snap`, `-S`             | leave out `subvolume`                            |
| `--target-backups`, `-B`      | `target_backups`                                 |
| `--target-freespace`, `-F`    | `target_freespace`                               |
| `--keep-backups`, `-K`        | `keep_backups`                                   |
| `--max-age`, `-A`             | `max_age`                                        |
| `--keep-only-latest`, `-L`    | `keep_only_latest = true`                        |
| `--remote-host`               | `host` and `user` in `[[snapshot.NAME.remote]]`  |
| `--ssh-port`                  | `port`                                           |
| `--rate-limit`                | `rate_limit`                                     |
| `--remote-dir`                | `dir` in `[receive.NAME]` on the receiving host  |
| `--remote-keep`               | `keep` in `[receive.NAME]` on the receiving host |
| `--remote-link`               | `link` in `[receive.NAME]` on the receiving host |
| `--sync-target`               | `dir` in `[[snapshot.NAME.local]]`               |
| `--sync-keep`                 | `keep` in `[[snapshot.NAME.local]]`              |
| `--dry-run`                   | `snapbtrex run --dry-run`                        |
| `--verbose`                   | `snapbtrex run --verbose`                        |
| `--sudoers`, `--sudoers-user` | `snapbtrex check`                                |
| `--test`, `--explain`         | gone                                             |

Existing snapshots stay as they are: point `dir` to the old `--path`, and the receiving host's `dir` to the old
`--remote-dir`, and snapbtrex continues incrementally.

## Migrating from SnapBtr

If you created snapshots with [snapbtr](https://btrfs.wiki.kernel.org/index.php/SnapBtr)
then those snapshots were created as read/write snapshots. The sending of snapshots to remote hosts demands that those
snaps are read only. You can change rw snaps to ro snaps in the directory of the snapshots via:

```sh
sudo find . -maxdepth 1 -type d -exec btrfs property set -t s {} ro true \;
```
