# snapbtrex

snapbtrex is a small utility that keeps snapshots of btrfs filesystems and optionally send it to a remote system.

The script came originally from <https://btrfs.wiki.kernel.org/index.php/SnapBtr> . This is an extended version which is
capable of transferring snapshots to remote systems.

You can run it regularly (for example in a small script in cron.hourly or in crontab), or once in a while, to maintain
an "interesting" (see below) set of snapshots (backups). You may manually add or remove snapshots as you like,
use `snapbtrex.DATE_FORMAT` (in GMT) as snapshot-name.

It will keep at most `--target-backups` snapshots and ensure that
`--target-freespace` is available on the file-system by selecting snapshots to remove.

Using `--keep-backups`, you can ensure that at least some backups are kept, even if `--target-freespace` cannot be
satisfied.

snapbtrex will keep backups with exponentially increasing distance as you go back in time. It does this by selecting
snapshots to remove as follows.

The snapshots to remove is selected by "scoring" each space between snapshots, (newer, older). snapbtrex will remove the
older of the two snapshots in the space that have the lowest score.

The scoring mechanism integrates e^x from (now-newer) to (now-older)
so, new pairs will have high value, even if they are tightly packed, while older pairs will have high value if they are
far apart.

Alternatively you can also keep only the latest snapshots via `--keep-only-latest`
or set a maximum age for your snapshots with the `--max-age` parameter.

## Installation

```sh
pip install snapbtrex
```

snapbtrex needs Python 3.10 or newer and the btrfs tools (`btrfs-progs`).

## Transferring Snapshots to Remote Host

snapbtrex uses the btrfs send and receive commands to transfer snapshots from a sending host to a receiving host via
SSH. Using `--ssh-port`, you can specify the port on which such SSH connections will be attempted.
With `--rate-limit` you can limit the transfer to a number of bytes per second, e.g. `--rate-limit 10m` for
10 MiB/s (suffixes `k`, `m`, `g`, `t`). With `--remote-helper` the commands on the receiving host run via a
helper script, which works with sudo-rs, see below.

Both hosts have to be prepared as in the setup instructions if you want to call the script via cronjob. You can always
call snapbtrex as standalone script if you have appropriate rights.

Specify your target host via `--remote-host` and the directory with the `--remote-dir` options. Both options have to be
present. The target directory has to be located within a btrfs file system, and it has to be mounted via the root
volume, or else btrfs might fail to receive snapshots.

### Setup instructions

For transfer backups with SSH within an automated script (cronjob) you have to prepare the systems with the following
steps.

1\. create user `snapbtr` on both systems

```sh
sudo adduser snapbtr
```

2\. generate SSH key on the sender and copy public key to receiving machine

```sh
su - snapbtr
ssh-keygen
ssh-copy-id snapbtr@123.45.56.78
```

3\. create the sudoers include files

The `snapbtr` user needs to run a few `btrfs` commands (and `ln` for `--remote-link`) as root via `sudo`.
This also applies to the sending host when you do not transfer anything: taking snapshots, cleaning up and
`--sync-target` all need sudoers rules there if snapbtrex does not run as root.
snapbtrex can generate the exact sudoers rules for your call: append `--sudoers` (and `--sudoers-user` if you
generate the rules as a different user than the one running the cronjob) to the command line you want to run.
Nothing is executed, only the rules for the sending host and, if `--remote-host` is given, for the receiving host
are printed:

```sh
snapbtrex --snap /mnt/btrfs/@subvol2/ --path /mnt/btrfs/.mysnapshots/subvol2/ --target-backups 10 \
  --remote-host snapbtr@123.45.56.78 --remote-dir /mnt/btrfs/.backup/subvol2/ --remote-keep 50 \
  --sudoers --sudoers-user snapbtr
```

Output:

```sh
# sending host
# file: /etc/sudoers.d/90_snapbtrsnd on this host
#   install with: sudo visudo -f /etc/sudoers.d/90_snapbtrsnd
# --snap: take a read-only snapshot
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: ^/(usr/)?s?bin/btrfs$ ^subvolume snapshot -r /mnt/btrfs/@subvol2/? /mnt/btrfs/[.]mysnapshots/subvol2/[0-9]{8}-[0-9]{6}$
# --snap / --target-freespace: sync the filesystem
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: ^/(usr/)?s?bin/btrfs$ ^filesystem sync /mnt/btrfs/[.]mysnapshots/subvol2/?$
# --target-backups / --target-freespace: delete old snapshots
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: ^/(usr/)?s?bin/btrfs$ ^subvolume delete /mnt/btrfs/[.]mysnapshots/subvol2/[0-9]{8}-[0-9]{6}$
# --remote-host: send snapshots (with and without parent)
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: ^/(usr/)?s?bin/btrfs$ ^send( -p /mnt/btrfs/[.]mysnapshots/subvol2/[0-9]{8}-[0-9]{6})? /mnt/btrfs/[.]mysnapshots/subvol2/[0-9]{8}-[0-9]{6}$

# receiving host
# file: /etc/sudoers.d/90_snapbtrrcv on 123.45.56.78
#   install with: sudo visudo -f /etc/sudoers.d/90_snapbtrrcv
# --remote-dir: receive snapshots
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: ^/(usr/)?s?bin/btrfs$ ^receive /mnt/btrfs/[.]backup/subvol2/?$
# --remote-keep: delete old remote snapshots
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: ^/(usr/)?s?bin/btrfs$ ^subvolume delete /mnt/btrfs/[.]backup/subvol2/[0-9]{8}-[0-9]{6}$
```

Copy each section into the named file with `sudo visudo -f <file>` on the respective host. Generate the rules
again whenever you change paths or add options such as `--remote-link`, `--remote-keep`, `--sync-target` or
`--sync-keep`.

The rules use [regular expressions in sudoers](https://www.sudo.ws/posts/2022/03/sudo-1.9.10-using-regular-expressions-in-the-sudoers-file/),
which are available **since sudo 1.9.10**. Check the version on both hosts with `sudo -V`. A regular expression in
sudoers starts with `^` and ends with `$`; the command path and the arguments are matched separately, and the
arguments are matched as a whole. The generated rules therefore allow only the exact commands snapbtrex runs,
for your paths, with a snapshot name in snapbtrex's date format:

- `^/(usr/)?s?bin/btrfs$` matches `btrfs` in `/bin`, `/sbin`, `/usr/bin` or `/usr/sbin`, which differ between
  distributions.
- `[.]` matches a literal dot in a path without needing a backslash, `/?` allows an optional trailing slash.
- `[0-9]{8}-[0-9]{6}` only matches snapshot names like `20240131-235959`, so neither additional arguments nor
  `..` can be smuggled in.

Some operations run without `sudo` and need plain read access for the `snapbtr` user: on the sending host
listing the snapshots in `--path` and `--sync-target` and checking the free space of `--path`; on the receiving
host listing `--remote-dir` (via `ssh ... ls`).

Paths with whitespace or characters such as `#`, `,`, `:`, `=`, `\`, `*` or quotes are not supported by
`--sudoers`; use absolute paths.

If your sudo is older than 1.9.10, update it or run snapbtrex as root; wildcard rules such as
`/bin/btrfs subvolume delete *` are not recommended, because `*` also matches spaces and further arguments.

**sudo-rs** (the default `sudo` since Ubuntu 25.10) does not support regular expressions, and its only
argument wildcard is a trailing `*` that allows any arguments, so the rules above do not work with it.
`--sudoers` warns if the local `sudo` is sudo-rs. Your options are:

- switch back to the original sudo, on Ubuntu with `sudo update-alternatives --config sudo`,
- run snapbtrex as root on the sending host (e.g. from root's crontab), and
- use the remote helper below on the receiving host.

### Receiving host with sudo-rs: remote helper

With `--remote-helper`, snapbtrex does not run `sudo btrfs ...` on the receiving host, but
`sudo -n /usr/local/sbin/snapbtrex-helper btrfs ...`. The helper is a small script generated by snapbtrex. It
checks the command against the same regular expressions as the sudoers rules above and runs it, or refuses it
with exit code 1 and a line in the auth log. So the receiving host needs only a single sudoers rule without
regular expressions or wildcards, which works with the original sudo and with sudo-rs:

```text
snapbtr ALL=(root) NOPASSWD: /usr/local/sbin/snapbtrex-helper
```

As the helper checks its arguments itself, `snapbtr` gains nothing by calling it with other commands.

Generate the helper by appending `--remote-helper-script` to your command line, including `--remote-helper`:

```sh
snapbtrex --snap /mnt/btrfs/@subvol2/ --path /mnt/btrfs/.mysnapshots/subvol2/ --target-backups 10 \
  --remote-host snapbtr@123.45.56.78 --remote-dir /mnt/btrfs/.backup/subvol2/ --remote-keep 50 \
  --remote-helper /usr/local/sbin/snapbtrex-helper --remote-helper-script > snapbtrex-helper
```

The heart of the script is the list of allowed commands:

```sh
allowed=(
  # --remote-dir: list snapshots
  '^ls -1 /mnt/btrfs/[.]backup/subvol2/?$'
  # --remote-dir: receive snapshots
  '^btrfs receive /mnt/btrfs/[.]backup/subvol2/?$'
  # --remote-keep: delete old remote snapshots
  '^btrfs subvolume delete /mnt/btrfs/[.]backup/subvol2/[0-9]{8}-[0-9]{6}$'
)
```

Install it on the receiving host, the comments at the top of the script repeat these steps:

1. Save it as `/usr/local/sbin/snapbtrex-helper`, owned by root and not writable by others:
   `sudo install -o root -g root -m 755 snapbtrex-helper /usr/local/sbin/`.
2. Add the sudoers rule above with `sudo visudo -f /etc/sudoers.d/90_snapbtrrcv`. `--sudoers` prints it too,
   when `--remote-helper` is given. Do not add `NOEXEC`, the helper has to run `btrfs`.
3. Optional, but recommended: restrict the sending host's key to the helper as
   [forced command](https://man.openbsd.org/sshd#command=_command_), in `~snapbtr/.ssh/authorized_keys`, as one
   line with these options in front (`from=` limits the key to the sender's address):

   ```text
   restrict,from="12.34.56.78",command="/usr/local/sbin/snapbtrex-helper" ssh-ed25519 AAAA... snapbtr@sender
   ```

   sshd then runs only the helper, whatever command the client asks for, and the key cannot be used for a
   shell, port forwarding or anything else.

Generate the helper again whenever you change `--remote-dir`, `--remote-link` or `--remote-keep`.

## Examples

### Shell

Snapshot a volume and keep 20 versions:

```sh
sudo snapbtrex --snap /mnt/btrfs/@subvol1/ --path /mnt/btrfs/.mysnapshots/subvol1/ --target-backups 20
```

Snapshot a volume and copy the snapshot to different device

```sh
sudo snapbtrex --snap /mnt/btrfs/@subvol1/ --path /mnt/btrfs/.mysnapshots/subvol1/ --target-backups 20 --sync-target /mnt/btrfs_archive/backups
```

### Crontab

If a step fails, snapbtrex prints an `ERROR:` line to stderr and exits with code 1; the other steps still run (a
failed snapshot stops it right away). Since the examples below only redirect stdout to the log file, cron mails
the errors to you if mail is set up.

Snapshot and transfer to remote host every day at 4:10 am, keep 52 snapshots on the origin host (keeps all remote
backups, unless you delete them manually)

```sh
10 4    * * *   snapbtr snapbtrex --snap /mnt/btrfs/@subvol1/ --path /mnt/btrfs/.mysnapshots/subvol1/ --target-backups 52 --verbose --remote-host 123.45.56.78 --remote-dir /mnt/btrfs/.backup/subvol1/  >> /var/log/snapbtrex.log
```

Snapshot and transfer to remote host every day at 4:20 am, keep 10 snapshots on the origin host and keep only 50
snapshots on the remote host.

```sh
20 4    * * *   snapbtr snapbtrex --snap /mnt/btrfs/@subvol2/ --path /mnt/btrfs/.mysnapshots/subvol2/ --target-backups 10 --verbose --remote-host 123.45.56.78 --remote-dir /mnt/btrfs/.backup/subvol2/ --remote-keep 50 >> /var/log/snapbtrex.log
```

## Migrating from SnapBtr

If you created snapshots with [snapbtr](https://btrfs.wiki.kernel.org/index.php/SnapBtr)
then those snapshots were created as read/write snapshots. The sending of snapshots to remote hosts demands that those
snaps are read only. You can change rw snaps to ro snaps in the directory of the snapshots via:

```sh
sudo find . -maxdepth 1 -type d -exec btrfs property set -t s {} ro true \;
```
