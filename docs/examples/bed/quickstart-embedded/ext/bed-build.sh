#!/usr/bin/env bash
#
# Build the extension with the bed's toolchain: the bed's counterpart of the
# environment the track page tells a reader to set up.
#   bed-build.sh <embedded-gcov checkout with the patch applied> <otto checkout>
set -euo pipefail

# The capture runner passes the otto it runs.
: "${OTTO:?set OTTO to the otto console script to build with}"
export OTTO
HERE="$(dirname "$(readlink -f "$0")")"
export EMBEDDED_GCOV_DIR="${1:?usage: bed-build.sh <embedded-gcov checkout> <otto checkout>}"
CHECKOUT="${2:?usage: bed-build.sh <embedded-gcov checkout> <otto checkout>}"

# Where the bed keeps its workspaces, and the SDK of this Zephyr version.
bed() { python3 -B "$CHECKOUT/scripts/bed/zephyr_guests.py" get "$1"; }
root="$(bed install_root)"
sdk="$(bed versions.v3_7.sdk)"
export ZEPHYR_WORKSPACE="$root/zephyrproject-v3_7"
export ZEPHYR_SDK_INSTALL_DIR="$root/zephyr-sdk-$sdk"
export ZEPHYR_VENV="$root/zephyr-venv-v3_7"

exec "$HERE/build.sh"
