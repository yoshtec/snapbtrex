#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause
#
# Run the unit tests and tests/testsnap.sh on macOS with Apple's `container`
# tool, using the btrfs-enabled kernel built by tests/container/build-kernel.sh.
#
# The repository is copied into the container, so the test file system image
# and the installed package stay inside it.

set -euo pipefail

cd "$(dirname "$0")/../.."
KERNEL="build/container/vmlinux-btrfs"
IMAGE="${IMAGE:-debian:stable-slim}"

if [[ ! -f "$KERNEL" ]]; then
  echo "Missing $KERNEL, build it first with: tests/container/build-kernel.sh"
  exit 1
fi

container run --rm -k "$KERNEL" --cap-add ALL \
  -v "$PWD:/src:ro" \
  "$IMAGE" bash -euo pipefail -c '
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends \
      btrfs-progs pv python3 python3-pip sudo >/dev/null

    cp -r /src /work
    cd /work
    rm -rf build ./*.egg-info
    python3 -m pip install -q --break-system-packages --root-user-action=ignore .

    python3 -m unittest discover -s tests -t . -v
    ./tests/testsnap.sh
  '
