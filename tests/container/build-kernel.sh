#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause
#
# Build a Linux kernel with btrfs support for Apple's `container` tool
# (https://github.com/apple/container), whose default kernel has no btrfs.
#
# Takes the configuration and version of the default kernel, enables btrfs and
# builds the kernel inside a container. The result is written to
# build/container/vmlinux-btrfs and used by tests/container/run-tests.sh.
#
# The build runs in the container's own file system: the kernel sources
# contain file names that differ only in case, which a bind mount from macOS
# cannot hold.

set -euo pipefail

cd "$(dirname "$0")/../.."
OUT="build/container"
IMAGE="${IMAGE:-debian:stable-slim}"
CPUS="${CPUS:-8}"
MEMORY="${MEMORY:-8G}"

mkdir -p "$OUT"

echo "Reading configuration of the default container kernel"
container run --rm "$IMAGE" sh -c 'zcat /proc/config.gz' >"$OUT/config.default"
VERSION="$(container run --rm "$IMAGE" uname -r)"
VERSION="${VERSION%%-*}"
MAJOR="${VERSION%%.*}"
echo "Default kernel version: $VERSION"

# the script in single quotes is expanded inside the container (VERSION, MAJOR via -e)
# shellcheck disable=SC2016
container run --rm -c "$CPUS" -m "$MEMORY" \
  -v "$PWD/$OUT:/out" \
  -e VERSION="$VERSION" -e MAJOR="$MAJOR" \
  "$IMAGE" bash -euo pipefail -c '
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends \
      bc bison build-essential ca-certificates curl flex libelf-dev libssl-dev xz-utils >/dev/null

    cd /tmp
    curl -fsSL "https://cdn.kernel.org/pub/linux/kernel/v${MAJOR}.x/linux-${VERSION}.tar.xz" | tar -xJ
    cd "linux-${VERSION}"

    cp /out/config.default .config
    scripts/config --enable BTRFS_FS --enable BTRFS_FS_POSIX_ACL
    make olddefconfig >/dev/null
    grep -E "^CONFIG_BTRFS_FS=y" .config

    make -j"$(nproc)" Image >/dev/null
    cp arch/arm64/boot/Image /out/vmlinux-btrfs
  '

echo "Kernel written to $OUT/vmlinux-btrfs"
