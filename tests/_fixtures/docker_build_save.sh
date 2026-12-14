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
# The lock has to be the one every client of this daemon takes, so it sits at a
# fixed path, not under the user's cache directory: two checkouts with
# different XDG_CACHE_HOME (or different accounts) would otherwise take
# separate locks and race the tag again. It is under /var/tmp, not /tmp, which
# a bed may have private. It is created world-writable and opened read-only,
# since flock needs no write access, so a second account can take a lock the
# first one created. OTTO_DOCKER_LOCK_DIR moves it, for a test of the lock.
# A remote daemon (DOCKER_HOST) shared between machines is out of reach of any
# local lock.
set -euo pipefail
if [ $# -lt 2 ]; then
    echo "usage: $0 TAG TARBALL [docker build arguments...]" >&2
    exit 2
fi
tag=$1
tarball=$2
shift 2

lock="${OTTO_DOCKER_LOCK_DIR:-/var/tmp}/otto-docker-build-save.lock"
if [ ! -e "$lock" ]; then
    (umask 0 && : >>"$lock") 2>/dev/null || true
fi
exec 9<"$lock"
flock 9
docker build -q -t "$tag" "$@" >/dev/null
docker save -o "$tarball" "$tag"
docker image inspect --format '{{.Id}}' "$tag" >"$tarball.id"
