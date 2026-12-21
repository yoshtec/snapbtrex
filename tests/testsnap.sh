#!/usr/bin/env bash
#set -x #Echo commands for debugging
# SPDX-License-Identifier: BSD-2-Clause

LIMG="local.test.img"
LMNT="$PWD/btrfs.test.local"
SUBVOLUME="$LMNT/subvolume"
SNAPSHOT="$LMNT/.snapshot"
SYNC="$LMNT/.sync"

# as root, snapbtrex only reads a config that only root can change
CONFIG_DIR=$(mktemp -d)
CONFIG="$CONFIG_DIR/snapbtrex.toml"

RESULT=0

header() {
  echo -e "\e[1m\e[44mHEADER: $1 \e[0m"
}

test_error() {
  # Increase Error count
  RESULT=$((RESULT + 1))
  # see here: https://misc.flogisoft.com/bash/tip_colors_and_formatting
  echo -e "\e[1m\e[41mERROR: \e[0m $3, Result: $1, Expected: $2"
}

test_ok() {
  echo -e "\e[1m\e[42mPASSED: \e[0m $3, Result: $1, Expected: $2"
}

test_equal() {
  if [ "$1" -eq "$2" ]
  then
    test_ok "$1" "$2" "$3"
  else
    test_error "$1" "$2" "$3"
  fi
}

setup_btrfs() {
  truncate -s 140M $LIMG

  mkfs.btrfs $LIMG

  mkdir "$LMNT"

  mount -o loop $LIMG "$LMNT"

  btrfs subvolume create "$SUBVOLUME"
  mkdir "$SNAPSHOT"
  mkdir "$SYNC"

  touch "$SUBVOLUME/file.file"
  head -c 1M </dev/urandom >"$SUBVOLUME/randomfile.file"

}

cleanup_btrfs (){
  umount "$LMNT"
  rmdir "$LMNT"
  rm -f $LIMG "$LMNT-current"
}

# the config for the next runs, with [snapshot.test] and the given lines
config() {
  {
    echo "[snapshot.test]"
    echo "subvolume = \"$SUBVOLUME\""
    echo "dir = \"$SNAPSHOT\""
    printf '%s\n' "$@"
  } >"$CONFIG"
  echo "config:"
  cat "$CONFIG"
}

count() {
  find "$1" -mindepth 1 -maxdepth 1 -type d -name '[0-9]*-[0-9]*' | wc -l
}


test_local_sync(){
  config "target_backups = 10" \
    "[[snapshot.test.local]]" "dir = \"$SYNC\"" "keep = 5" "link = \"$LMNT-current\""
  snapbtrex --config "$CONFIG" check
  test_equal "$?" 0 "check"

  snapbtrex --config "$CONFIG" run --dry-run --verbose
  test_equal "$?" 0 "dry run"
  test_equal "$(count "$SNAPSHOT")" 0 "dry run takes no snapshot"

  for i in {1..20}
  do
    snapbtrex --config "$CONFIG" run --verbose
    test_equal "$?" 0 "Run: $i"
    sleep 1
  done

  test_equal "$(count "$SNAPSHOT")" 10 "Keep Snapshot"
  test_equal "$(count "$SYNC")" 5 "Sync keep"

  NEWEST="$SYNC/$(find "$SNAPSHOT" -mindepth 1 -maxdepth 1 -printf '%f\n' | sort | tail -1)"
  if [ "$(readlink "$LMNT-current")" = "$NEWEST" ]
  then
    test_ok "$(readlink "$LMNT-current")" "$NEWEST" "link to the newest synced snapshot"
  else
    test_error "$(readlink "$LMNT-current")" "$NEWEST" "link to the newest synced snapshot"
  fi
  cmp "$SUBVOLUME/randomfile.file" "$LMNT-current/randomfile.file"
  test_equal "$?" 0 "synced content"
}

test_local_latest(){
  config "target_backups = 10" "keep_only_latest = true"
  for i in {1..5}
  do
    snapbtrex --config "$CONFIG" run --verbose
    test_equal "$?" 0 "Run: $i"
    sleep 1
  done

  FIRST=$(find "$SNAPSHOT"/* -maxdepth 0 -type d | sort)
  echo "First snapshots:"
  echo "$FIRST"


  for i in {1..10}
  do
    snapbtrex --config "$CONFIG" run --verbose
    test_equal "$?" 0 "Run: $i"
    sleep 1
  done

  test_equal "$(count "$SNAPSHOT")" 10 "Keep Snapshot"

  # should be 10 dirs in .snapshot
  LAST=$(find "$SNAPSHOT"/* -maxdepth 0 -type d | sort)
  echo "Last snapshots:"
  echo "$LAST"

  count=$(echo "${FIRST[@]}" "${LAST[@]}" | sed 's/ /\n/g' | sort | uniq -d | wc -l)
  test_equal "$count" 0 "keep latest"
}

test_local_size(){
  config 'target_freespace = "15M"' "keep_backups = 1"
  for i in {1..15}
  do
    head -c "${i}M" </dev/urandom >"$SUBVOLUME/randomfile.file"
    test_equal "$?" 0 "Run: $i adding bigger file"
    snapbtrex --config "$CONFIG" run --verbose
    test_equal "$?" 0 "Run: $i Snapshot"
    show_size "$LMNT/"
    sleep 1
  done
}

test_untrusted_config(){
  # a config others can change is refused as root
  config "target_backups = 10"
  chmod o+w "$CONFIG"
  snapbtrex --config "$CONFIG" run
  test_equal "$?" 1 "refuses a world-writable config"
  test_equal "$(count "$SNAPSHOT")" 0 "no snapshot with an untrusted config"
  chmod o-w "$CONFIG"
}

show_size() {
    df -h "$1"
    btrfs filesystem df "$1"
    python3 -c "import os; x=os.statvfs('$1'); print(x); print('size =' ,x.f_bsize*x.f_blocks, round(x.f_bsize*x.f_blocks/(1024**2),2) ); print('free =', x.f_bsize*x.f_bfree, round(x.f_bsize*x.f_bfree/(1024**2),2) , x.f_bfree/x.f_blocks); print('avail=', x.f_bsize*x.f_bavail, round(x.f_bsize*x.f_bavail/(1024**2),2), x.f_bavail/x.f_blocks);"
}

####
# Main
####

# exit with error if not run as root
if [[ $(id -u) -ne 0 ]] ; then
  test_error "$(id -u)" 0 "running as root"
  echo "testing needs privileged access to btrfs filesystem actions. please run as root"
  exit $RESULT
fi

# in case the last didn't clean all
cleanup_btrfs

header "Test local Sync"
setup_btrfs
test_local_sync
cleanup_btrfs

header "Test latest"
setup_btrfs
test_local_latest
cleanup_btrfs

header "Test Size"
setup_btrfs
test_local_size
cleanup_btrfs

header "Test untrusted config"
setup_btrfs
test_untrusted_config
cleanup_btrfs

rm -rf "$CONFIG_DIR"
exit $RESULT

