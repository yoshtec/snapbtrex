#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause
#
# End to end test of the transfers via ssh, with the sending and the
# receiving side on this machine. It creates the users snapbtr (sending) and
# snaprcv (receiving), a btrfs file system on a loop device, sudoers rules,
# ssh keys, root's authorized_keys entry and /etc/snapbtrex.toml, so it is
# only meant for disposable machines (a container or a CI runner):
#
#   sudo SNAPBTREX_TEST_DISPOSABLE=1 tests/testremote.sh [serve]
#
# serve: snaprcv's key may only run 'snapbtrex serve' (forced command).
# Needs btrfs-progs, sudo (or sudo-rs as sudo), an ssh server and client,
# and snapbtrex installed by root.

set -uo pipefail

MODE=${1:-plain}
RESULT=0

test_error() {
  RESULT=$((RESULT + 1))
  echo -e "\e[1m\e[41mERROR: \e[0m $3, Result: $1, Expected: $2"
}

test_ok() {
  echo -e "\e[1m\e[42mPASSED: \e[0m $3, Result: $1, Expected: $2"
}

test_equal() {
  if [ "$1" = "$2" ]; then
    test_ok "$1" "$2" "$3"
  else
    test_error "$1" "$2" "$3"
  fi
}

# expect a failure of the command: test_refused DESCRIPTION COMMAND...
test_refused() {
  local what=$1 out code
  shift
  out=$("$@" 2>&1 </dev/null)
  code=$?
  if [ "$code" -ne 0 ]; then
    test_ok "$code" "not 0" "refused: $what ($(echo "$out" | tail -1))"
  else
    test_error "$code" "not 0" "refused: $what ($out)"
  fi
}

count() {
  find "$1" -mindepth 1 -maxdepth 1 -type d -name '[0-9]*-[0-9]*' | wc -l
}

if [[ ${SNAPBTREX_TEST_DISPOSABLE:-} != 1 || $(id -u) -ne 0 ]]; then
  echo "run as root on a disposable machine with SNAPBTREX_TEST_DISPOSABLE=1"
  exit 1
fi

SNAPBTREX=$(command -v snapbtrex)
IMG=/var/tmp/snapbtrex-remote-test.img
MNT=/mnt/snapbtrex-remote-test
KEY=/root/.ssh/snapbtrex_test_ed25519
KNOWN=/etc/snapbtrex-test/known_hosts
SSH=(ssh -o BatchMode=yes -o IdentitiesOnly=yes -i "$KEY" -o "UserKnownHostsFile=$KNOWN")

echo "== mode $MODE, $(sudo -V 2>&1 | head -1), snapbtrex $SNAPBTREX"

# btrfs: the sending subvolume, its snapshots, and all targets
truncate -s 1G "$IMG"
mkfs.btrfs -q -f "$IMG"
mkdir -p "$MNT"
mount -o loop "$IMG" "$MNT"
btrfs subvolume create "$MNT/@data" >/dev/null
mkdir -p "$MNT/.snaps" "$MNT/.backup/home" "$MNT/.backup/home2" "$MNT/.archive"
head -c 4M </dev/urandom >"$MNT/@data/file"

cat >/etc/snapbtrex.toml <<EOF
[snapshot.data]
subvolume = "$MNT/@data"
dir = "$MNT/.snaps"
target_backups = 3
keep_backups = 3

[[snapshot.data.remote]]
host = "localhost"
user = "snaprcv"
name = "home"
rate_limit = "50m"
identity_file = "$KEY"
ssh_options = ["UserKnownHostsFile=$KNOWN"]

[[snapshot.data.remote]]
host = "localhost"
user = "root"
name = "home2"
identity_file = "$KEY"
ssh_options = ["UserKnownHostsFile=$KNOWN"]

[[snapshot.data.local]]
dir = "$MNT/.archive"
keep = 2

[receive.home]
dir = "$MNT/.backup/home"
keep = 2
link = "$MNT/.backup/home-current"

[receive.home2]
dir = "$MNT/.backup/home2"
EOF
chmod 644 /etc/snapbtrex.toml

id snapbtr >/dev/null 2>&1 || useradd -m -s /bin/bash snapbtr
id snaprcv >/dev/null 2>&1 || useradd -m -s /bin/bash snaprcv

# the only sudoers rules needed, for sudo and sudo-rs alike
cat >/etc/sudoers.d/snapbtrex <<EOF
snapbtr ALL=(root) NOPASSWD: $SNAPBTREX
snaprcv ALL=(root) NOPASSWD: $SNAPBTREX
EOF
chmod 440 /etc/sudoers.d/snapbtrex

# snapbtrex runs as root, so the key is root's
install -d -m 700 /root/.ssh
[ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N "" -f "$KEY"
OPTIONS=""
[ "$MODE" = serve ] && OPTIONS="restrict,command=\"$SNAPBTREX serve\" "
install -d -o snaprcv -m 700 /home/snaprcv/.ssh
echo "$OPTIONS$(cat "$KEY.pub")" >/home/snaprcv/.ssh/authorized_keys
chown snaprcv /home/snaprcv/.ssh/authorized_keys
chmod 600 /home/snaprcv/.ssh/authorized_keys
# root's login is always limited to snapbtrex
echo "restrict,command=\"$SNAPBTREX serve\" $(cat "$KEY.pub")" >>/root/.ssh/authorized_keys
chmod 600 /root/.ssh/authorized_keys

# start sshd unless one is listening already
install -d -m 755 "$(dirname "$KNOWN")"
if ! ssh-keyscan -T 3 localhost >"$KNOWN" 2>/dev/null || [ ! -s "$KNOWN" ]; then
  ssh-keygen -A >/dev/null
  mkdir -p /run/sshd
  /usr/sbin/sshd
  sleep 1
  ssh-keyscan -T 3 localhost >"$KNOWN" 2>/dev/null
fi

echo "== check"
snapbtrex check
test_equal "$?" 0 "snapbtrex check"

echo "== three runs as snapbtr via sudo"
for i in 1 2 3; do
  su snapbtr -s /bin/bash -c "sudo -n snapbtrex run --verbose" >/tmp/snapbtrex-run.log 2>&1
  code=$?
  grep -E "transferred|ERROR|WARNING" /tmp/snapbtrex-run.log
  [ "$code" -eq 0 ] || cat /tmp/snapbtrex-run.log
  test_equal "$code" 0 "run $i"
  sleep 1
done

NEWEST=$(find "$MNT/.snaps" -mindepth 1 -maxdepth 1 -printf '%f\n' | sort | tail -1)
test_equal "$(count "$MNT/.snaps")" 3 "snapshots kept on the sending side"
test_equal "$(count "$MNT/.backup/home")" 2 "[receive.home] keeps 2"
test_equal "$(count "$MNT/.backup/home2")" 3 "[receive.home2] keeps all"
test_equal "$(count "$MNT/.archive")" 2 "local target keeps 2"
test_equal "$(readlink "$MNT/.backup/home-current")" "$MNT/.backup/home/$NEWEST" \
  "link to the newest received snapshot"
cmp "$MNT/@data/file" "$MNT/.backup/home-current/file"
test_equal "$?" 0 "received content"

echo "== refused"
cat >/home/snapbtr/evil.toml <<EOF
[snapshot.evil]
subvolume = "/"
dir = "/home/snapbtr"
EOF
chown snapbtr /home/snapbtr/evil.toml
test_refused "config of the user" \
  su snapbtr -s /bin/bash -c "sudo -n snapbtrex --config /home/snapbtr/evil.toml run"
test_refused "btrfs via sudo" su snapbtr -s /bin/bash -c "sudo -n btrfs subvolume list /"
test_refused "unknown receive name" "${SSH[@]}" snaprcv@localhost "sudo -n snapbtrex receive nope"
test_refused "path as name" "${SSH[@]}" snaprcv@localhost "sudo -n snapbtrex list ../etc"
test_refused "shell as root" "${SSH[@]}" root@localhost id
test_refused "run as root via ssh" "${SSH[@]}" root@localhost "snapbtrex run"
if [ "$MODE" = serve ]; then
  test_refused "shell with forced command" "${SSH[@]}" snaprcv@localhost id
  test_refused "run with forced command" "${SSH[@]}" snaprcv@localhost "sudo -n snapbtrex run"
fi
test_equal "$(count "$MNT/.backup/home")" 2 "nothing changed by refused commands"

umount "$MNT"
rm -f "$IMG"
exit $RESULT
