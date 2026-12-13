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

## Transferring Snapshots to Remote Host

snapbtrex uses the btrfs send and receive commands to transfer snapshots from a sending host to a receiving host via
ssh. Using `--ssh-port`, you can specify the port on which such ssh connections will be attempted.
With `--rate-limit` you can limit the transfer to a number of bytes per second, e.g. `--rate-limit 10m` for
10 MiB/s (suffixes `k`, `m`, `g`, `t`).

Both hosts have to be prepared as in the setup instructions if you want to call the script via cronjob. You can always
call snapbtrex as standalone script if you have appropriate rights.

Specify your target host via  `--remote-host` and the directory with the `--remote-dir` options. Both options have to be
present. The target directory has to be located within a btrfs file system, and it has to be mounted via the root
volume, or else btrfs might fail to receive snapshots.

### Setup instructions

For transfer backups with ssh within an automated script (cronjob) you have to prepare the systems with the following
steps.

1\. create user `snapbtr` on both systems

```sh
sudo adduser snapbtr
```

2\. generate ssh key on the sender and copy public key to receiving machine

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

* `^/(usr/)?s?bin/btrfs$` matches `btrfs` in `/bin`, `/sbin`, `/usr/bin` or `/usr/sbin`, which differ between
  distributions.
* `[.]` matches a literal dot in a path without needing a backslash, `/?` allows an optional trailing slash.
* `[0-9]{8}-[0-9]{6}` only matches snapshot names like `20240131-235959`, so neither additional arguments nor
  `..` can be smuggled in.

Some operations run without `sudo` and need plain read access for the `snapbtr` user: on the sending host
listing the snapshots in `--path` and `--sync-target` and checking the free space of `--path`; on the receiving
host listing `--remote-dir` (via `ssh ... ls`).

Paths with white space or characters such as `#`, `,`, `:`, `=`, `\`, `*` or quotes are not supported by
`--sudoers`; use absolute paths.

#### Older sudo versions (before 1.9.10)

Without regular expression support you can only use wildcards. Be aware that a `*` in the arguments matches
*any* characters including spaces, `/` and `-`, so the rules below allow more than snapbtrex needs (e.g.
`btrfs subvolume delete` of any subvolume). Use them only if you cannot update sudo.

Receiving machine, file `/etc/sudoers.d/90_snapbtrrcv`:

```sh
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: /bin/btrfs receive*
# only with --remote-link (adapt the paths)
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: /bin/ln -sfn /path/to/backups/* /path/to/current/current-link
# only with --remote-keep
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: /bin/btrfs subvolume delete*
```

Sending machine, file `/etc/sudoers.d/90_snapbtrsnd`:

```sh
# --snap
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: /bin/btrfs subvolume snapshot -r *
# --snap, --target-freespace
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: /bin/btrfs filesystem sync *
# --target-backups, --target-freespace, --sync-keep
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: /bin/btrfs subvolume delete *
# --remote-host, --sync-target
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: /bin/btrfs send *
# --sync-target
snapbtr ALL=(root:nobody) NOPASSWD:NOEXEC: /bin/btrfs receive *
```

On some Linux flavors the btrfs tools are in `/sbin/btrfs` or `/usr/bin/btrfs` instead of `/bin/btrfs`; the
sudoers files have to reflect that. Use `which btrfs` to find the full path.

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