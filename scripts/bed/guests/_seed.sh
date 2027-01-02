# shellcheck shell=bash
# What the guest scripts that download files (busybox.sh, chaos.sh, kmodcov.sh) share; sourced after
# _lib.sh, never run. It is a file of its own so that the Zephyr firmware's recipe
# (scripts/bed/zephyr_guests.py RECIPE, which hashes _lib.sh) does not change when these functions do.
#
# On a runner the files such a script would download (the BusyBox kernel and dropbear, the reboot
# guest's cloud image) are in one directory that `runner_bed up --guest-files` mounts read-only at one
# path, `guest_files_dir` of scripts/bed/hosts.json (read here as text, as guest_names_host does:
# python3 may not be installed yet). With the directory a script takes every such file from it, held
# to its pin or to the sum in the directory's manifest, and a file that is not there is a failure that
# names it: nothing is downloaded in its place and `apt-get update` is not run. Without the directory
# (a VM of the local bed) nothing changes: the same downloads, the same bytes. The directory is the
# output of scripts/bed/guest_files.py, which also says what it holds.
#
# `fetch DIR` is a verb of these scripts alone: guest_fetch_verb answers it before bed_dispatch.

GUEST_SEED=
GUEST_SEED_FOUND=
GUEST_SEED_MANIFEST=manifest.sha256

# guest_seed_resolve: set GUEST_SEED to the directory, empty when this host has none. A container of
# the runner's bed has the run file runner_bed writes, and runner_bed starts no such container that
# runs these scripts without mounting the directory: there the directory is required, never optional.
# Called by the script's own shell, never in a command substitution, so that a failure ends the run.
guest_seed_resolve() {
    local text re='"guest_files_dir"[[:space:]]*:[[:space:]]*"([^"]+)"'
    text=$(<"$BED_ROOT/scripts/bed/hosts.json")
    [[ $text =~ $re ]] || bed_fail "$BED_ROOT/scripts/bed/hosts.json has no guest_files_dir"
    GUEST_SEED=
    if [ -d "$BED_SYSROOT${BASH_REMATCH[1]}" ]; then
        GUEST_SEED=$BED_SYSROOT${BASH_REMATCH[1]}
    elif [ -e "$BED_SYSROOT/etc/otto-bed/run" ]; then
        bed_fail "the guest-files directory $BED_SYSROOT${BASH_REMATCH[1]} is not mounted: nothing is downloaded in its place"
    fi
}

# guest_seed_find PATTERN: set GUEST_SEED_FOUND to the name of the one file of the directory that the
# glob PATTERN matches; none, or more than one, is a failure that names the pattern.
guest_seed_find() {
    local path found=()
    for path in "$GUEST_SEED"/$1; do
        [ -f "$path" ] && found+=("${path##*/}")
    done
    [ "${#found[@]}" -eq 1 ] ||
        bed_fail "the guest-files directory $GUEST_SEED holds ${#found[@]} files that match $1, not one: nothing is downloaded in its place"
    # shellcheck disable=SC2034 # read by the script that sourced this file
    GUEST_SEED_FOUND=${found[0]}
}

# guest_seed_take NAME DEST: copy NAME of the directory to DEST, held to the sum the directory's
# manifest records for it (a file with no sum there is refused). A copy that is not that file is
# removed. A pin the file also has is held by the caller, after the copy, as it is for a download.
guest_seed_take() {
    local name=$1 dest=$2 want='' sum file got
    [ -f "$GUEST_SEED/$name" ] ||
        bed_fail "the guest-files directory $GUEST_SEED has no $name: nothing is downloaded in its place"
    [ -f "$GUEST_SEED/$GUEST_SEED_MANIFEST" ] ||
        bed_fail "the guest-files directory $GUEST_SEED has no $GUEST_SEED_MANIFEST"
    while read -r sum file; do
        if [ "$file" = "$name" ]; then
            want=$sum
        fi
    done <"$GUEST_SEED/$GUEST_SEED_MANIFEST"
    [ -n "$want" ] || bed_fail "$GUEST_SEED/$GUEST_SEED_MANIFEST has no sum for $name"
    cp "$GUEST_SEED/$name" "$dest"
    got=$(sha256sum "$dest")
    got=${got%% *}
    if [ "$got" != "$want" ]; then
        rm -f "$dest"
        bed_fail "$name in the guest-files directory is not the file its manifest records (sha256 $got, not $want); the copy is removed"
    fi
}

# guest_fetch_verb "$@": when the script was run as `fetch DIR`, download the script's files into DIR
# (the script's role_fetch) and end the run; any other verb goes on to bed_dispatch. It checks no
# user: bed_dispatch's root check is the library's one and is not reached here, and apt says what
# it needs when it is not root.
guest_fetch_verb() {
    [ "${1:-}" = fetch ] || return 0
    [ -n "${2:-}" ] || bed_fail "usage: $(basename "$0") fetch DIR"
    role_fetch "$2"
    exit 0
}
