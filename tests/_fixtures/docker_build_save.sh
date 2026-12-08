#!/usr/bin/env bash
# Build an image under a fixed tag and `docker save` it, as one step on the
# dev box's docker daemon, and record the image's id beside the tarball.
#
#   docker_build_save.sh TAG TARBALL [docker build arguments...]
#
# Writes TARBALL and TARBALL.id, the id the daemon gave the image it saved:
# what a target whose daemon uses the same image store reports once it loads
# the tarball. A fixture compares against TARBALL.id, never the daemon's tag,
# which another checkout may have moved since (#1813).
#
# The e2e fixtures tag their images with fixed names (otto-cov-demo:e2e,
# otto-cov-ctr-runtime:e2e), and every checkout on the dev box shares its one
# daemon: two beds gating at once both build and save the same tag (#1813). A
# build in one checkout between another's build and its save would retag the
# image, and that checkout would save the other's build into its own tarball,
# whose binary no longer matches its .gcno. The lock makes build-then-save
# atomic across checkouts.
#
# The lock is host-wide, so never under /tmp, which a bed may have private: it
# is under the user's cache directory, which every bed of the dev box shares.
set -euo pipefail
if [ $# -lt 2 ]; then
    echo "usage: $0 TAG TARBALL [docker build arguments...]" >&2
    exit 2
fi
tag=$1
tarball=$2
shift 2

lock_dir="${XDG_CACHE_HOME:-$HOME/.cache}/otto"
mkdir -p "$lock_dir"
exec 9>"$lock_dir/docker-build-save.lock"
flock 9
docker build -q -t "$tag" "$@" >/dev/null
docker save -o "$tarball" "$tag"
docker image inspect --format '{{.Id}}' "$tag" >"$tarball.id"
