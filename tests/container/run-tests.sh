#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause
#
# Run the tests on macOS with Apple's `container` tool, using the
# btrfs-enabled kernel built by tests/container/build-kernel.sh:
#
#   tests/container/run-tests.sh [local|remote|all]   (default: all)
#
# local:  the unit tests and tests/testsnap.sh
# remote: tests/testremote.sh with sudo and with sudo-rs, each with and
#         without the forced command, every run in a fresh container
#
# The repository is copied into the container, so the test file system image
# and the installed package stay inside it.

set -euo pipefail

cd "$(dirname "$0")/../.."
KERNEL="build/container/vmlinux-btrfs"
IMAGE="${IMAGE:-debian:stable-slim}"
WHAT="${1:-all}"

if [[ ! -f "$KERNEL" ]]; then
  echo "Missing $KERNEL, build it first with: tests/container/build-kernel.sh"
  exit 1
fi

# run_container PACKAGES COMMANDS: install the packages and snapbtrex (as
# root, like on a real host), then run the commands in /work
run_container() {
  container run --rm -k "$KERNEL" --cap-add ALL \
    -v "$PWD:/src:ro" \
    "$IMAGE" bash -euo pipefail -c "
      export DEBIAN_FRONTEND=noninteractive
      apt-get update -qq
      apt-get install -y -qq --no-install-recommends \
        btrfs-progs python3 python3-pip $1 >/dev/null

      cp -r /src /work
      cd /work
      rm -rf build ./*.egg-info
      python3 -m pip install -q --break-system-packages --root-user-action=ignore .
      $2
    "
}

if [[ $WHAT == local || $WHAT == all ]]; then
  run_container "" "
    python3 -m unittest discover -s tests -t . -v
    ./tests/testsnap.sh
  "
fi

if [[ $WHAT == remote || $WHAT == all ]]; then
  for sudo in sudo sudo-rs; do
    for mode in plain serve; do
      echo "### remote test: $sudo, $mode"
      # sudo-rs replaces sudo, as on Ubuntu 25.10 and newer
      replace=""
      [[ $sudo == sudo-rs ]] && replace="ln -sf /usr/bin/sudo-rs /usr/bin/sudo"
      run_container "sudo sudo-rs openssh-server openssh-client" "
        $replace
        SNAPBTREX_TEST_DISPOSABLE=1 ./tests/testremote.sh $mode
      "
    done
  done
fi
