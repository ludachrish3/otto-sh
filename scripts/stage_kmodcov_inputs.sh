#!/usr/bin/env bash
# Give scripts/provision_kmodcov_kernels.sh the files it builds from, out of one directory of files
# already downloaded, and have it build with downloads off.
#
#   scripts/stage_kmodcov_inputs.sh columns DIR COLUMN...
#   scripts/stage_kmodcov_inputs.sh kernel DIR KERNEL
#
# `columns` prepares the compilers that old kernels are BUILT with: DIR is a whole inputs release,
# verified (scripts/verify_kmodcov_inputs.py), and each COLUMN's image is built from it.
# `kernel` prepares what one old kernel's MODULES are built with: DIR is that kernel's directory
# (`python -m scripts.bed.guest_files fill --kernel KERNEL`), and the build tree of each of its
# guests, clang and the image of their column are set up from it. Every file is held to its pin again
# as it is taken, by the script or the helper that uses it, and DIR is only read.
#
# The result is under $OTTO_KMODCOV_KERNELS_DIR, which has to be set: the default of the provisioning
# script is a directory of the development machine. Nothing is pulled but what the 2.6.32 column's
# own docker build pulls: its Ubuntu base and apt packages.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
PROVISION=$HERE/provision_kmodcov_kernels.sh
HELPER=$HERE/../tests/_fixtures/kmodcov_guests.py
OLD_COLUMN=2.6.32

usage() { echo "usage: $0 columns DIR COLUMN... | kernel DIR KERNEL" >&2; exit 2; }

[ $# -ge 3 ] || usage
mode=$1 in=$2
shift 2
: "${OTTO_KMODCOV_KERNELS_DIR:?set it to the directory the trees and toolchains go under}"
export OTTO_KMODCOV_NO_PULL=1
# The provisioning script knows which directory it cannot use: asked before anything is copied there.
"$PROVISION" --list >/dev/null

load_images() { # <docker archive>...
  local image
  for image in "$@"; do xz -dc "$image" | docker load; done
}

copy_debs() { # <column>: its debs, by the manifest of the whole release, to where the provisioning
              # script looks first, under their upstream names: the gcc 4.7 debs it pins for 2.6.32,
              # a toolchain file's for the others
  local column=$1 pinned_in dl rows row name url
  if [ "$column" = "$OLD_COLUMN" ]; then
    pinned_in=scripts/provision_kmodcov_kernels.sh
  else
    pinned_in="scripts/kmodcov_guests/toolchains/$column.debs"
  fi
  dl="$OTTO_KMODCOV_KERNELS_DIR/$column/_downloads"
  mkdir -p "$dl"
  # Every deb comes from the verified inputs: provisioning runs with downloads off, so a column
  # with no row here, or a row naming a file that is not there, fails now.
  mapfile -t rows < <(awk -F'\t' -v where="$pinned_in" '$4 == where {print $1 "\t" $3}' "$in/MANIFEST.tsv")
  [ "${#rows[@]}" -gt 0 ] \
    || { echo "$column: no MANIFEST.tsv row is pinned in $pinned_in: its debs are not in $in" >&2; exit 1; }
  for row in "${rows[@]}"; do
    name=${row%%$'\t'*}
    url=${row#*$'\t'}
    [ -f "$in/$name" ] \
      || { echo "$column: MANIFEST.tsv names $name, which is not among the verified inputs" >&2; exit 1; }
    cp "$in/$name" "$dl/${url##*/}"
  done
}

stage_columns() { # <column>...
  local column
  load_images "$in"/*.docker.tar.xz
  for column in "$@"; do
    copy_debs "$column"
    if [ "$column" = "$OLD_COLUMN" ]; then # asked for by itself, it prepares its own kernel's tree too
      cp "$in/linux-2.6.32.71.tar.xz" "$OTTO_KMODCOV_KERNELS_DIR/$column/_downloads/"
    fi
  done
  # A base image absent after the loads above is refused, never pulled.
  for column in "$@"; do "$PROVISION" "$column"; done
}

stage_kernel() { # <kernel>
  local named trees needed kind what column file path dl archives=()
  export OTTO_KMODCOV_GUEST_CACHE=$in
  named=$(python3 -I "$HELPER" kernel-trees "$1")
  mapfile -t trees <<<"$named"
  needed=$("$PROVISION" --inputs "${trees[@]}")
  while read -r kind what column file; do
    case "$kind $what" in
      sha256\ *) # a deb of a column, to where the provisioning script looks first
        path=$(python3 -I "$HELPER" input-of-sha256 "$what")
        dl="$OTTO_KMODCOV_KERNELS_DIR/$column/_downloads"
        mkdir -p "$dl"
        cp "$path" "$dl/$file"
        ;;
      input\ *.docker.tar.xz) # a base, held to its pin here: no later step does it
        path=$(python3 -I "$HELPER" input "$what")
        archives+=("$path")
        ;;
    esac
  done <<<"$needed"
  # Last, when every file above is the pinned one.
  load_images ${archives[@]+"${archives[@]}"}
  "$PROVISION" "${trees[@]}"
}

case $mode in
columns) stage_columns "$@" ;;
kernel)
  [ $# -eq 1 ] || usage
  stage_kernel "$1"
  ;;
*) usage ;;
esac
