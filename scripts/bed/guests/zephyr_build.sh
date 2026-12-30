#!/bin/bash
# The Zephyr guests' firmware: what builds it, and what it is built from. Not a role of a host (it
# starts and installs no guest, and the VM and the firmware job both run it), so it has its own
# verbs rather than _lib.sh's install and start:
#
#   packages              root: the packages a build needs
#   build [GROUP...] [--out DIR] [--adopt]
#                         as the user who owns the workspaces and the SDKs (west and the SDK are
#                         not root's): for each Zephyr version the groups use, set up its venv,
#                         workspace (reset to the pinned release tag, the full `west update`, the
#                         patches of tests/firmware/zephyr/patches/ applied) and SDK, then build
#                         each guest and leave DIR/<unit>.elf. Groups are x86 and arm; none is both.
#                         DIR is read relative to where the command is run.
#   verify [GROUP...] [--out DIR]
#                         whether DIR holds a complete build of each group, of this checkout's
#                         inputs: the one definition of "complete" that an installer asks.
#
# The directory of `build` also holds, for a group that has a `qemu_sdk` in the table (x86), the
# `hosttools` tarball of that SDK, downloaded once by `build` and held to the table's checksum;
# `verify` holds it to that checksum too and refuses a directory without it. The image of a runner
# installs the SDK's qemu from this file (`qemu DIR`; the lab VM has the file too and does not read
# it), so that no lane downloads the qemu. Not everything is covered: `build` and `workspaces` still
# install a full SDK, and the `setup.sh -h` of that install downloads its host tools again by
# itself, unchecked.
#   hosttools GROUP DIR   only the `hosttools` tarball of the group's qemu SDK, in DIR (made if it is
#                         not there), downloaded as `build` does it (the same function) and held to
#                         the table's checksum; a DIR that holds it whole downloads nothing. DIR
#                         holds that file and nothing else afterwards, a refusal included. Nothing
#                         else of a build is touched, and no home is needed. A group with no qemu SDK
#                         leaves DIR empty. For the image build of a runner that has no firmware
#                         job's directory (`scripts/bed/ready_images.py`).
#   inputs [GROUP...]     the manifest of everything the groups' firmware is built from.
#   workspaces GROUP...   what `build` sets up and nothing it builds: for each Zephyr version the
#                         groups use, the venv, the workspace (reset, updated, patched) and the SDK
#                         with the groups' toolchain. They are made under the table's install root,
#                         not $HOME, since that is where the tests and the lab file look for them
#                         (a machine that is not a bed host, a GitHub runner, must make that
#                         directory first, writable by the user). A group is named, never all of
#                         them, and no option is taken. Held to the same ownership rules as
#                         `build`, without --adopt.
#   qemu DIR              install only the qemu the x86 guests run, from the `hosttools` tarball that
#                         `build` left in DIR (the firmware directory) for the SDK that
#                         `groups.x86.qemu_sdk` pins. It downloads nothing: the tarball is held to
#                         the table's checksum before it is unpacked (and relocated by the installer
#                         it carries) at the install root's SDK path, where zephyr.sh looks for the
#                         qemu. The install root is the table's, not $HOME. It installs into a
#                         directory that does not exist, and refuses any that does, empty or not,
#                         naming it: a whole SDK, a person's directory or what a failed installer
#                         left. `build` without --adopt refuses a directory that holds only the qemu
#                         by its ordinary preflight, as not its own.
#
# The guests, versions, SDKs and every list of files are in scripts/bed/zephyr_guests.json and are
# read through scripts/bed/zephyr_guests.py; this script restates none of them.
#
# A group is complete in DIR when DIR/<group>.manifest is there, and nothing writes that file but the
# last step of a build that finished every guest of the group. What holds, exactly: every elf in DIR
# is whole (it is built in a scratch directory of DIR and moved in), and a group is certified only
# when it is complete (the build removes the group's manifest and checksums first, so that verify
# refuses from then on, builds every guest, moves the elf files in one by one, and writes the
# checksums and then the manifest). So a build that fails before the moves leaves the old elf files
# as they were; a cut during the moves leaves each elf the old one or the new one, a mix, with verify
# refusing; a cut between the checksums and the manifest leaves the checksums without a manifest,
# refused; a cut between two groups leaves the first complete and the second refused. It never
# leaves an old claim beside a new file. The manifest recorded is the one read before the build
# began, so an input edited while the build ran is not recorded as one the elf came from.
#
# `build --adopt` is for a bed host's own provisioner: on any other machine it stops, before it
# touches anything, because it takes over directories that a developer's machine has too.
#
# Workspaces, venvs, SDKs and build directories are under the home of the user who runs it (the
# `workspaces` verb: under the table's install root); the checkout's own files are read under
# BED_ROOT, wherever it is mounted.
#
# What this script resets, cleans, deletes or adds to is only what it made: a workspace, an SDK and
# a venv carry a mark file inside them that it writes when it makes them (so the mark goes with the
# directory), and a build directory has one beside it (a pristine build empties the directory, so
# it cannot be inside; a mark whose directory is gone is removed at the next run, which narrows
# the case of a person making a build directory of that name later). A directory of the names it
# uses that has no mark is refused, named, before anything changes, unless it is empty (an empty
# directory is nobody's: a run cut off between making it and marking it left one). `build
# --adopt` takes such directories over, and is what a VM's own provisioners pass for the
# directories of the provisioners they replaced; nothing else should. A directory is removed by
# renaming it to a name of this script's own first (swept by the next run), so that a cut never
# leaves a half-deleted directory without its mark. One run at a time per home: two at once would
# sweep each other's scratch and trash directories.
set -euo pipefail
# shellcheck source=../provision/_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/../provision/_lib.sh"

GUESTS=$BED_ROOT/scripts/bed/zephyr_guests.py
SDK_URL=https://github.com/zephyrproject-rtos/sdk-ng/releases/download
ZEPHYR_URL=https://github.com/zephyrproject-rtos/zephyr.git
COPY_HINT="copy the whole list in docs/contributing.md, 'Files required at provision time'"
MARK=.otto-zephyr-build
SETUP_MARK=.otto-zephyr-setup
INCOMPLETE_MARK=.otto-zephyr-incomplete
# In a workspace from before its first git or west command until its builds are done: a run that
# finds it knows that its own earlier run was cut off there (git leaves `index.lock` behind a kill).
CHANGING_MARK=.otto-zephyr-changing
LOCK_FILE=.zephyr-build.lock
# The scratch names of this script, which nobody else would use: it removes these and no others.
WORK_NAME=.otto-zephyr-building
TRASH_PREFIX=.otto-zephyr-trash
SDK_STAGE_PREFIX=.otto-zephyr-sdk
WORK=
# Where an SDK's marks are: in its cmake/ directory, and never at its top level or in gnu/. The
# SDK's own CMake (cmake/zephyr/generic.cmake in 0.16, cmake/zephyr/gnu/generic.cmake in 1.0) does
# file(GLOB ... ${TOOLCHAIN_HOME}/*-*zephyr-*) over those two places and takes the first match for
# a toolchain, so a mark named .otto-zephyr-build there is "a toolchain" and the build fails to
# find a compiler. cmake/ is not globbed, and both SDK releases have it. (A workspace's or a venv's
# marks sit at the top of a directory that nothing globs: west reads the manifest's projects,
# zephyr_module.py and Zephyr's CMake name their modules, and python reads site-packages.)
ZEPHYR_SDK_MARK_DIR=cmake
# west and the build run with only these names from the caller's environment (`env -i`): Zephyr's
# CMake and west read dozens of variables that change what is built (EXTRA_CONF_FILE,
# ZEPHYR_MODULES, DTS_ROOT, CFLAGS, ...) and the list grows with each release, so a list of the
# names to drop would go out of date and a list of the few to keep cannot. These are the ones a
# machine needs to work at all: the search path, the home (git's and pip's configuration), the
# locale, the user and the temporary directory, the proxy and certificate settings of a network
# that needs them, ccache's directory, and what this script sets for the build itself.
ZEPHYR_KEEP=(PATH HOME USER LOGNAME SHELL TERM TMPDIR LANG LANGUAGE LC_ALL LC_CTYPE LC_MESSAGES
    XDG_CONFIG_HOME XDG_CACHE_HOME XDG_DATA_HOME http_proxy https_proxy no_proxy all_proxy
    HTTP_PROXY HTTPS_PROXY NO_PROXY ALL_PROXY SSL_CERT_FILE SSL_CERT_DIR REQUESTS_CA_BUNDLE
    CURL_CA_BUNDLE GIT_SSL_CAINFO GIT_SSH_COMMAND SSH_AUTH_SOCK CCACHE_DIR VIRTUAL_ENV
    ZEPHYR_BASE ZEPHYR_SDK_INSTALL_DIR)
OUT=
ADOPT=0
GROUP_ARGS=()
FOREIGN=()

# zephyr_table ARG...: ask the reader of the table; its own message says what is wrong.
zephyr_table() {
    python3 -B "$GUESTS" "$@"
}

zephyr_usage() {
    echo "usage: $(basename "$0") packages | build [GROUP...] [--out DIR] [--adopt] | verify [GROUP...] [--out DIR] | inputs [GROUP...] | workspaces GROUP... | hosttools GROUP DIR | qemu DIR" >&2
    exit 2
}

# zephyr_guest_lib: the library the guest scripts share, sourced by zephyr_args, the one place, for
# the verbs that read their arguments. `inputs` does not source it, but it is in the recipe, so its
# text is hashed there.
zephyr_guest_lib() {
    # shellcheck source=_lib.sh
    . "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"
}

# zephyr_groups: GROUP_ARGS, as named, is checked by the reader (it refuses a name that is no group)
# and becomes every group when none is named.
zephyr_groups() {
    local names
    zephyr_table guests ${GROUP_ARGS[@]+"${GROUP_ARGS[@]}"} >/dev/null || exit $?
    if [ "${#GROUP_ARGS[@]}" -eq 0 ]; then
        # Asked for apart from the mapfile: a process substitution would drop the reader's status.
        names=$(zephyr_table groups) || exit $?
        [ -n "$names" ] || bed_fail "the table names no group"
        mapfile -t GROUP_ARGS <<<"$names"
    fi
}

# zephyr_args ARG...: fill OUT (the default is the table's firmware_dir below the home; a given one
# is made absolute here, because each guest is built in the directory of its workspace), ADOPT and
# GROUP_ARGS (every group when none is named). The reader refuses a name that is no group.
zephyr_args() {
    local names given=
    OUT=
    ADOPT=0
    GROUP_ARGS=()
    while [ "$#" -gt 0 ]; do
        case $1 in
        --out)
            [ "$#" -ge 2 ] || zephyr_usage
            [ -n "$2" ] || bed_fail "--out is empty"
            given=$2
            shift 2
            ;;
        --adopt)
            ADOPT=1
            shift
            ;;
        -*) zephyr_usage ;;
        *)
            GROUP_ARGS+=("$1")
            shift
            ;;
        esac
    done
    zephyr_groups
    # The one place that decides the directory, for this script and for the guest script that boots
    # from it: the given one, else the table's firmware_dir below the home, made absolute.
    zephyr_guest_lib
    names=$(zephyr_table get firmware_dir) || exit $?
    OUT=$(guest_firmware_dir "--out" "$given" "$HOME" "$names") || exit $?
}

# zephyr_units GROUP ROWS: the units of the group, one per line, in the table's order.
zephyr_units() {
    local unit row_group
    while IFS=$'\t' read -r unit _ _ _ _ row_group; do
        [ "$row_group" != "$1" ] || echo "$unit"
    done <<<"$2"
}

# zephyr_packages: what the build needs, from fresh lists, the missing ones only.
zephyr_packages() {
    [ "$(id -u)" -eq 0 ] || bed_fail "packages: run as root"
    bed_apt_install qemu-system-x86 qemu-system-arm socat libpcap-dev git cmake ninja-build gperf \
        ccache dfu-util device-tree-compiler wget xz-utils file libsdl2-dev libmagic1 python3-dev \
        python3-pip python3-venv python3-setuptools python3-tk python3-wheel
}

# zephyr_sdk_host: the architecture name the SDK's tarballs carry.
zephyr_sdk_host() {
    case "$(uname -m)" in
    x86_64) echo linux-x86_64 ;;
    aarch64) echo linux-aarch64 ;;
    *) bed_fail "unsupported host arch $(uname -m) for the Zephyr SDK" ;;
    esac
}

# The ownership rule, once, for every directory the script resets, cleans, deletes or adds to.
#
# zephyr_mine DIR [MARKFILE]: whether DIR is this script's to change: it carries the mark, or it is
# absent or empty (nobody's). A link is looked through (find -H): a link to a person's full
# directory is theirs, and a link to nowhere is never written through, so it is not nobody's either.
zephyr_mine() {
    local dir=$1 mark=${2:-$1/$MARK} entry
    if [ -L "$dir" ] && [ ! -e "$dir" ]; then
        return 1
    fi
    if [ ! -e "$dir" ] || [ -e "$mark" ]; then
        return 0
    fi
    if [ -d "$dir" ]; then
        entry=$(find -H "$dir" -mindepth 1 -maxdepth 1 -print -quit)
        [ -n "$entry" ] || return 0
    fi
    return 1
}

# zephyr_claim DIR [MARKFILE]: make DIR this script's: it exists and carries the mark.
zephyr_claim() {
    local dir=$1 mark=${2:-$1/$MARK}
    mkdir -p "$dir" "$(dirname "$mark")"
    : >"$mark"
}

# zephyr_sdk_mark DIR NAME: where the mark NAME of the SDK at DIR is.
zephyr_sdk_mark() {
    echo "$1/$ZEPHYR_SDK_MARK_DIR/$2"
}

# zephyr_set_mark FILE CONTENT: write a mark whose content decides what is removed under a temporary
# name and move it into place, so that a full disk or a cut never leaves it empty.
zephyr_set_mark() {
    printf '%s\n' "$2" >"$1.tmp"
    mv "$1.tmp" "$1"
}

# zephyr_unlock WORKSPACE: after a run of this script was cut off in WORKSPACE (it carries the mark
# and the changing mark), remove the lock files that git left inside any `.git` directory of it,
# the Zephyr tree's and every module's wherever west put it: they are stale, and every later git
# command would stop at them. Without the changing mark a lock is somebody's live git, and git's
# own refusal stands. Files of that name outside a `.git` directory are not touched.
zephyr_unlock() {
    local workspace=$1 gitdirs gitdir locks lock
    if [ ! -e "$workspace/$MARK" ] || [ ! -e "$workspace/$CHANGING_MARK" ]; then
        return 0
    fi
    gitdirs=$(find -H "$workspace" -type d -name .git -prune -print)
    while IFS= read -r gitdir; do
        [ -n "$gitdir" ] || continue
        locks=$(find "$gitdir" -type f -name '*.lock')
        while IFS= read -r lock; do
            [ -n "$lock" ] || continue
            echo "=== removing $lock, left by a run that was cut off ==="
            rm -f "${lock:?}"
        done <<<"$locks"
    done <<<"$gitdirs"
}

# zephyr_remove PATH: remove what is this script's, by renaming it first to a name of its own, so
# that a cut never leaves a half-deleted directory whose mark is already gone.
zephyr_remove() {
    local trash
    [ -e "$1" ] || return 0
    trash=$(mktemp -d "$HOME/$TRASH_PREFIX.XXXXXX")
    mv "$1" "$trash/gone"
    rm -rf "${trash:?}"
}

# zephyr_west ARG...: west with the environment of ZEPHYR_KEEP and nothing else, and none of west's
# own global or system configuration (~/.westconfig, /etc/westconfig: `build.cmake-args` there would
# change the build and is in no manifest); /dev/null is an empty configuration to west. The
# workspace's own configuration (.west/config, made by `west init`) stays.
zephyr_west() {
    local name keep=()
    for name in "${ZEPHYR_KEEP[@]}"; do
        if [ -n "${!name+x}" ]; then
            keep+=("$name=${!name}")
        fi
    done
    env -i ${keep[@]+"${keep[@]}"} WEST_CONFIG_GLOBAL=/dev/null WEST_CONFIG_SYSTEM=/dev/null west "$@"
}

# zephyr_sdk_check SDK KIND FILE: whether FILE is the table's KIND (minimal, hosttools) tarball of the
# SDK for this host, by checksum. Says what is wrong and returns 1 when it is not; removes nothing.
# The one check of every SDK tarball: a download, a firmware directory and the qemu install ask it.
# It runs in conditions, where `set -e` is off, so each step's status is looked at here; a pin that
# is empty or is not a sha256 is refused, never compared.
zephyr_sdk_check() {
    local sdk=$1 kind=$2 file=$3 host want got
    host=$(zephyr_sdk_host) || return 1
    want=$(zephyr_table sdk-sum "$sdk" "$host" "$kind") || return 1
    if ! [[ $want =~ ^[0-9a-f]{64}$ ]]; then
        echo "$(basename "$0"): the table's $kind checksum for Zephyr SDK $sdk on $host is '$want', not a sha256" >&2
        return 1
    fi
    got=$(sha256sum "$file") || return 1
    got=${got%% *}
    if [ "$got" != "$want" ]; then
        echo "$(basename "$0"): the Zephyr SDK $sdk $kind tarball $file has the wrong checksum: $got, the table pins $want" >&2
        return 1
    fi
}

# zephyr_sdk_download SDK KIND TARBALL PART: download TARBALL of the SDK to PART and hold it to the
# table's KIND checksum; a download that fails or does not match is removed and refused, once:
# wget is told not to try again, and nothing here does. A refusal says how the last request ended
# (the status line when the server answered, wget's own line when no answer came) and the URL,
# never wget's progress. The one download of every SDK tarball.
zephyr_sdk_download() {
    local sdk=$1 kind=$2 tarball=$3 part=$4 url said status last
    url=$SDK_URL/v$sdk/$tarball
    if ! said=$(wget --tries=1 --no-verbose --server-response -O "$part" "$url" 2>&1); then
        rm -f "${part:?}"
        last=$(tail -n 1 <<<"$said")
        status=$last
        # An answer of the server is its last status line; a request that got none (a refused
        # connection after a redirect) is told by wget's last line, never by the redirect before it.
        if [[ $last == *"ERROR "[0-9]* ]]; then
            status=$(grep -o 'HTTP/[0-9.]* [0-9][0-9]*.*' <<<"$said" | tail -n 1 || true)
            [ -n "$status" ] || status=$last
        fi
        bed_fail "the Zephyr SDK $sdk cannot be downloaded: $url answered: ${status:-nothing}"
    fi
    zephyr_sdk_check "$sdk" "$kind" "$part" || {
        rm -f "${part:?}"
        exit 1
    }
}

# zephyr_qemu_sdk GROUP: the SDK whose qemu the group's guests run, empty for a group with none.
zephyr_qemu_sdk() {
    zephyr_table qemu-sdk "$1"
}

# zephyr_hosttools_file DIR SDK: where DIR holds the hosttools tarball of SDK for this host: the one
# place that names it, for `build`, `verify` and `qemu`.
zephyr_hosttools_file() {
    local host
    host=$(zephyr_sdk_host) || return 1
    echo "$1/hosttools-$2_$host.tar.xz"
}

# zephyr_hosttools GROUP: leave the hosttools tarball of the group's qemu SDK in OUT, if the group
# has one, unless OUT holds it already, whole. Downloaded in the scratch directory and moved in.
zephyr_hosttools() {
    local sdk file
    sdk=$(zephyr_qemu_sdk "$1")
    [ -n "$sdk" ] || return 0
    file=$(zephyr_hosttools_file "$OUT" "$sdk") || exit 1
    if [ -f "$file" ] && zephyr_sdk_check "$sdk" hosttools "$file" 2>/dev/null; then
        return 0
    fi
    rm -f "${file:?}"
    echo "=== downloading the host tools of Zephyr SDK $sdk ==="
    zephyr_sdk_download "$sdk" hosttools "hosttools_$(zephyr_sdk_host).tar.xz" "$WORK/hosttools.part"
    mv "$WORK/hosttools.part" "$file"
}

# zephyr_sdk_unpack SDK TOOLCHAIN: download the minimal tarball, hold it to the table's checksum, and
# move the unpacked tree into place only once whole, so a cut-off run never leaves a directory that
# the next run takes for an installed SDK. The tree carries its marks when it is moved: that this
# script made it, and that `setup.sh` (which runs in place, after the move) has not yet finished.
zephyr_sdk_unpack() {
    local sdk=$1 toolchain=$2 tarball part scratch
    tarball=zephyr-sdk-${sdk}_$(zephyr_sdk_host)_minimal.tar.xz
    part=$HOME/$tarball.part
    echo "=== installing Zephyr SDK $sdk ==="
    zephyr_sdk_download "$sdk" minimal "$tarball" "$part"
    # What an earlier run cut off between unpacking and moving left here.
    rm -rf "${HOME:?}/$SDK_STAGE_PREFIX".*
    scratch=$(mktemp -d "$HOME/$SDK_STAGE_PREFIX.XXXXXX")
    tar xf "$part" -C "$scratch"
    rm -f "${part:?}"
    zephyr_claim "$scratch/zephyr-sdk-$sdk" "$(zephyr_sdk_mark "$scratch/zephyr-sdk-$sdk" "$MARK")"
    zephyr_set_mark "$(zephyr_sdk_mark "$scratch/zephyr-sdk-$sdk" "$SETUP_MARK")" "first $toolchain"
    mv "$scratch/zephyr-sdk-$sdk" "$HOME/zephyr-sdk-$sdk"
    rmdir "$scratch"
}

# zephyr_qemu DIR: the `qemu` verb (see the header). The tarball relocates itself with the installer
# it carries, which names the final directory, so it is unpacked in place.
zephyr_qemu() {
    local sdk root dir qemu tarball installer
    zephyr_guest_lib
    sdk=$(zephyr_qemu_sdk x86) || exit $?
    [ -n "$sdk" ] || bed_fail "the table names no qemu SDK for the x86 guests"
    root=$(zephyr_table get install_root) || exit $?
    dir=$root/zephyr-sdk-$sdk
    qemu=$(guest_sdk_qemu "$root" "$sdk")
    [ ! -e "$dir" ] || bed_fail "$dir exists: the qemu verb installs into a directory that does not, and leaves this one as it is"
    tarball=$(zephyr_hosttools_file "$1" "$sdk") || exit 1
    [ -f "$tarball" ] || bed_fail "$tarball is missing: the firmware job's directory holds the host tools of Zephyr SDK $sdk"
    zephyr_sdk_check "$sdk" hosttools "$tarball" || exit 1
    mkdir -p "$root"
    echo "=== installing the qemu of Zephyr SDK $sdk ==="
    mkdir "$dir"
    tar xf "$tarball" -C "$dir"
    for installer in "$dir"/*hosttools*standalone*.sh; do
        [ -e "$installer" ] || continue
        bash "$installer" -y -d "$dir"
    done
    [ -x "$qemu" ] || bed_fail "the host tools of Zephyr SDK $sdk have no $qemu"
    if [ "$(id -u)" -eq 0 ]; then
        chown -R --reference="$root" "$dir"
    fi
}

# zephyr_sdk_has DIR TOOLCHAIN: whether the SDK at DIR has the toolchain. The SDK lays it out flat
# (0.16) or under gnu/ (1.0), so it is looked for at either depth.
zephyr_sdk_has() {
    local found
    [ -d "$1" ] || return 1
    found=$(find -H "$1" -maxdepth 2 -type d -name "$2")
    [ -n "$found" ]
}

# zephyr_sdk_recover SDK: undo a set-up that a run left unfinished (its mark is still there):
# `setup.sh` skips a toolchain directory that exists, so a compiler cut off in its tar, or an SDK
# that never got its host tools, would otherwise be taken for installed for ever. A first set-up is
# removed whole; a toolchain that was being added is removed alone. An SDK with no such mark is
# never touched.
zephyr_sdk_recover() {
    local dir=$HOME/zephyr-sdk-$1 mode='' toolchain='' found path setup_mark
    setup_mark=$(zephyr_sdk_mark "$dir" "$SETUP_MARK")
    [ -f "$setup_mark" ] || return 0
    # The mark is written whole and moved into place (zephyr_set_mark), so one that is empty or
    # cannot be read is one nobody can explain: it names no toolchain, and the SDK is made again whole.
    read -r mode toolchain <"$setup_mark" || true
    echo "=== the set-up of Zephyr SDK $1 did not finish; doing it again ==="
    if [ "$mode" = add ] && [ -n "$toolchain" ]; then
        found=$(find -H "$dir" -maxdepth 2 -type d -name "$toolchain")
        while IFS= read -r path; do
            [ -z "$path" ] || zephyr_remove "$path"
        done <<<"$found"
        rm -f "${setup_mark:?}"
    else
        zephyr_remove "$dir"
    fi
}

# zephyr_sdk_install SDK TOOLCHAIN: the SDK with the toolchain, each only if missing.
zephyr_sdk_install() {
    local sdk=$1 toolchain=$2 dir=$HOME/zephyr-sdk-$1 setup_mark
    setup_mark=$(zephyr_sdk_mark "$dir" "$SETUP_MARK")
    zephyr_sdk_recover "$sdk"
    # An empty directory is nobody's (a cut between making it and unpacking): rmdir takes only that.
    rmdir "$dir" 2>/dev/null || true
    if zephyr_sdk_has "$dir" "$toolchain"; then
        echo "Zephyr SDK $sdk $toolchain already present."
    elif [ ! -d "$dir" ]; then
        zephyr_sdk_unpack "$sdk" "$toolchain"
        (cd "$dir" && ./setup.sh -t "$toolchain" -h -c)
        rm -f "${setup_mark:?}"
    else
        echo "=== adding $toolchain to the existing Zephyr SDK $sdk ==="
        zephyr_claim "$dir" "$(zephyr_sdk_mark "$dir" "$MARK")"
        zephyr_set_mark "$setup_mark" "add $toolchain"
        (cd "$dir" && ./setup.sh -t "$toolchain" -c)
        rm -f "${setup_mark:?}"
    fi
}

# zephyr_foreign DIR: note a directory that this script did not make (once).
zephyr_foreign() {
    local seen
    for seen in ${FOREIGN[@]+"${FOREIGN[@]}"}; do
        [ "$seen" != "$1" ] || return 0
    done
    FOREIGN+=("$1")
}

# zephyr_preflight ROWS: before anything is made, changed or deleted, refuse a workspace, a venv, an
# SDK that needs a toolchain added, or a build directory that is not this script's, naming each.
# --adopt is the one way past: the directories are then its own, and marked as such as it goes.
zephyr_preflight() {
    local rows=$1 version tag sdk unit ver board sample build_dir group toolchain versions
    FOREIGN=()
    if [ "$ADOPT" -eq 0 ]; then
        versions=$(zephyr_table versions)
        while IFS=$'\t' read -r version tag sdk; do
            zephyr_uses "$version" "$rows" || continue
            zephyr_mine "$HOME/zephyrproject-$version" || zephyr_foreign "$HOME/zephyrproject-$version"
            zephyr_mine "$HOME/zephyr-venv-$version" || zephyr_foreign "$HOME/zephyr-venv-$version"
            while IFS=$'\t' read -r unit ver board sample build_dir group; do
                [ "$ver" = "$version" ] || continue
                toolchain=$(zephyr_table get "groups.$group.toolchain")
                if ! zephyr_mine "$HOME/zephyr-sdk-$sdk" "$(zephyr_sdk_mark "$HOME/zephyr-sdk-$sdk" "$MARK")" &&
                    ! zephyr_sdk_has "$HOME/zephyr-sdk-$sdk" "$toolchain"; then
                    zephyr_foreign "$HOME/zephyr-sdk-$sdk"
                fi
                zephyr_mine "$HOME/$build_dir" "$HOME/$build_dir.otto-zephyr" ||
                    zephyr_foreign "$HOME/$build_dir"
            done <<<"$rows"
        done <<<"$versions"
        if [ "${#FOREIGN[@]}" -gt 0 ]; then
            printf '%s: not made by this script, so not reset, cleaned, deleted or added to: %s\n' \
                "$(basename "$0")" "${FOREIGN[*]}" >&2
            bed_fail "build --adopt takes such directories over (a VM's own provisioners pass it)"
        fi
    fi
    # A build directory's mark outlives the directory if a person deletes it: drop it, so that a
    # build of that name made later is not taken for this script's.
    while IFS=$'\t' read -r unit ver board sample build_dir group; do
        [ -e "$HOME/$build_dir" ] || rm -f "${HOME:?}/$build_dir.otto-zephyr"
    done <<<"$rows"
}

# zephyr_workspace VERSION TAG: the venv and the workspace at the release tag, with the tree reset
# to it. A workspace at another ref (cloned from a branch, or from an older pin) is cloned again,
# and one whose clone died before `west init` is made good; a healthy one keeps its modules. The
# caller has seen to it (zephyr_preflight) that the workspace is this script's or does not exist;
# it is marked before anything is cloned into it, so that a clone cut off stays its own.
zephyr_workspace() {
    local version=$1 tag=$2 workspace=$HOME/zephyrproject-$1 venv=$HOME/zephyr-venv-$1 attempt
    # A venv whose creation was cut off is made again, not activated half made. Its marks are
    # inside it: they go with it, and a venv a person made later carries neither.
    if [ -e "$venv/$INCOMPLETE_MARK" ]; then
        zephyr_remove "$venv"
    fi
    zephyr_claim "$venv"
    if [ ! -f "$venv/bin/activate" ]; then
        : >"$venv/$INCOMPLETE_MARK"
        python3 -m venv "$venv"
        rm -f "${venv:?}/$INCOMPLETE_MARK"
    fi
    set +u
    # shellcheck disable=SC1091
    source "$venv/bin/activate"
    set -u
    pip install --quiet --upgrade pip
    # setuptools for its distutils shim: Python 3.12 dropped distutils and 2.7's build scripts
    # still import it.
    pip install --quiet setuptools west
    zephyr_unlock "$workspace"
    if [ -f "$workspace/.west/config" ] &&
        [ "$(git -C "$workspace/zephyr" describe --tags --exact-match 2>/dev/null)" != "$tag" ]; then
        echo "=== $workspace is not at $tag; cloning again ==="
        zephyr_remove "$workspace"
    fi
    zephyr_claim "$workspace"
    zephyr_claim "$workspace" "$workspace/$CHANGING_MARK"
    if [ ! -f "$workspace/.west/config" ]; then
        # west makes `.west` first and its config after: only `.west/config` says that `west init`
        # succeeded. Wipe what a clone or an init cut off left (an init refuses a `.west` there).
        rm -rf "${workspace:?}/zephyr" "${workspace:?}/.west"
        git clone --depth 1 --branch "$tag" "$ZEPHYR_URL" "$workspace/zephyr"
        zephyr_west init -l "$workspace/zephyr"
    fi
    cd "$workspace"
    # Back to the tag, so that a patch deleted since the last build is gone from the tree (a file it
    # made under an ignored name too: -x) and the ones on disk are applied to what the release
    # shipped.
    git -C zephyr reset --hard --quiet "refs/tags/$tag"
    git -C zephyr clean -fdxq
    # west update fetches ~90 modules from github.com, and a transient reset on one of them would
    # abort a run; it is idempotent, so only the module that failed is fetched again.
    for attempt in 1 2 3; do
        if zephyr_west update --narrow -o=--depth=1; then
            break
        elif [ "$attempt" -eq 3 ]; then
            bed_fail "west update still failing after 3 attempts"
        else
            echo "west update failed (attempt $attempt/3); retrying in 5s..." >&2
            sleep 5
        fi
    done
    # An extension command of the 2.x CMake-package era; a release without it resolves Zephyr
    # through the ZEPHYR_BASE that this script sets for the build.
    if grep -q 'zephyr-export' zephyr/scripts/west-commands.yml 2>/dev/null; then
        zephyr_west zephyr-export
    fi
    pip install --quiet -r zephyr/scripts/requirements.txt
}

# zephyr_patch VERSION: apply the version's patches, in the reader's order.
zephyr_patch() {
    local patch patches
    patches=$(zephyr_table patches "$1")
    while IFS= read -r patch; do
        [ -n "$patch" ] || continue
        echo "=== applying patch: $(basename "$patch") ==="
        git -C zephyr apply "$patch"
    done <<<"$patches"
}

# zephyr_cmake_names: fill CONF_VAR, DTC_VAR and MOD_VAR with the names this workspace's CMake
# honours. Zephyr 3.4 renamed the overlay variables and the extra-modules variable differs between
# 2.7 and 3.x+, and CMake silently ignores one it does not know: the build then succeeds with none
# of otto's overlays, or with the module unregistered.
zephyr_cmake_names() {
    CONF_VAR=OVERLAY_CONFIG
    DTC_VAR=DTC_OVERLAY_FILE
    MOD_VAR=ZEPHYR_EXTRA_MODULES
    if grep -rq "EXTRA_CONF_FILE" zephyr/cmake; then
        CONF_VAR=EXTRA_CONF_FILE
        DTC_VAR=EXTRA_DTC_OVERLAY_FILE
    fi
    if grep -rq "EXTRA_ZEPHYR_MODULES" zephyr/cmake; then
        MOD_VAR=EXTRA_ZEPHYR_MODULES
    fi
}

# zephyr_build_guest UNIT BOARD SAMPLE BUILD_DIR GROUP: one pristine build (`-p always`: the cmake
# arguments name the overlay files, not their bytes, so an incremental build would keep a stale
# image after an overlay edit), then the elf moved into OUT once whole.
zephyr_build_guest() {
    local unit=$1 board=$2 sample=$3 build_dir=$HOME/$4 group=$5
    local kind path overlays modules conf='' dt='' module='' args
    overlays=$(zephyr_table overlays "$unit")
    while IFS=$'\t' read -r kind path; do
        case $kind in
        conf) conf+=${conf:+;}$path ;;
        dt) dt+=${dt:+;}$path ;;
        esac
    done <<<"$overlays"
    modules=$(zephyr_table get "groups.$group.modules")
    while IFS= read -r path; do
        module+=${module:+;}$BED_ROOT/$path
    done <<<"$modules"
    args=("-D$CONF_VAR=$conf" "-D$MOD_VAR=$module")
    if [ -n "$dt" ]; then
        args+=("-D$DTC_VAR=$dt")
    fi
    echo "=== building zephyr config: $unit ($board) ==="
    zephyr_claim "$build_dir" "$build_dir.otto-zephyr"
    zephyr_west build -p always -b "$board" "zephyr/$sample" -d "$build_dir" -- "${args[@]}" 9>&-
    [ -f "$build_dir/zephyr/zephyr.elf" ] || bed_fail "the build of $unit made no $build_dir/zephyr/zephyr.elf"
    cp "$build_dir/zephyr/zephyr.elf" "$WORK/$unit.elf"
}

# zephyr_build_version VERSION TAG SDK ROWS [MODE]: everything one Zephyr version's guests need, in a
# subshell so that its directory, ZEPHYR_BASE and venv reach no other version (`west init` refuses
# to run inside a workspace, and honours ZEPHYR_BASE). ROWS are the selected guests' table rows.
# MODE is build (the default) or setup, which stops once the workspace and the SDK are made.
zephyr_build_version() {
    local version=$1 tag=$2 sdk=$3 rows=$4 mode=${5:-build}
    local unit ver board sample build_dir group toolchain seen=' '
    cd "$HOME"
    unset ZEPHYR_BASE ZEPHYR_SDK_INSTALL_DIR
    echo "### Zephyr $version ($tag, SDK $sdk)"
    zephyr_workspace "$version" "$tag"
    zephyr_patch "$version"
    while IFS=$'\t' read -r unit ver board sample build_dir group; do
        [ "$ver" = "$version" ] || continue
        case $seen in *" $group "*) continue ;; esac
        seen+="$group "
        toolchain=$(zephyr_table get "groups.$group.toolchain")
        zephyr_sdk_install "$sdk" "$toolchain"
    done <<<"$rows"
    # What zephyr-env.sh sets for a build, and not the rest of it: it sources the user's
    # ~/.zephyrrc, which is a caller's environment by another road.
    export ZEPHYR_BASE=$PWD/zephyr
    export PATH=$ZEPHYR_BASE/scripts:$PATH
    # The SDK this version declares, not the highest one installed: Zephyr's own detection takes
    # the newest, which would build 2.7 and 3.7 with 1.0's far newer gcc once both are installed.
    export ZEPHYR_SDK_INSTALL_DIR=$HOME/zephyr-sdk-$sdk
    if [ "$mode" = build ]; then
        zephyr_cmake_names
        while IFS=$'\t' read -r unit ver board sample build_dir group; do
            [ "$ver" = "$version" ] || continue
            zephyr_build_guest "$unit" "$board" "$sample" "$build_dir" "$group"
        done <<<"$rows"
    fi
    # Every git and west command of this workspace has run: a failure above leaves the mark.
    rm -f "${HOME:?}/zephyrproject-$version/$CHANGING_MARK"
    set +u
    deactivate
    set -u
}

# zephyr_uses VERSION ROWS: whether any selected guest is of the version.
zephyr_uses() {
    local version=$1 row_version
    while IFS=$'\t' read -r _ row_version _; do
        if [ "$row_version" = "$version" ]; then
            return 0
        fi
    done <<<"$2"
    return 1
}

# zephyr_each_version VERSIONS ROWS [MODE]: zephyr_build_version for each version a selected guest
# is of, from the table's VERSIONS lines, each in its own subshell.
zephyr_each_version() {
    local versions=$1 rows=$2 version tag sdk
    shift 2
    while IFS=$'\t' read -r version tag sdk; do
        if zephyr_uses "$version" "$rows"; then
            (zephyr_build_version "$version" "$tag" "$sdk" "$rows" "$@")
        fi
    done <<<"$versions"
}

# zephyr_begin: what every verb that changes a home starts with, after zephyr_args: one run at a
# time in a home, held by a lock on a file there for the whole run: a second run, or a git or west
# that outlived a killed run (it inherits the descriptor), stops this one before anything is
# changed. The kernel drops the lock with the last process that holds it, so nothing is left behind
# to block the next run. The compile step is run without the descriptor (zephyr_build_guest), so
# that nothing long-lived it starts can hold the lock. Then every input is read before any download
# or build: a missing file ends the run here, naming it. Fills ROWS (the selected guests' table
# rows) and VERSIONS, refuses what is not this script's (zephyr_preflight) and sweeps what a run cut
# off in zephyr_remove left.
zephyr_begin() {
    local group
    exec 9>"$HOME/$LOCK_FILE"
    flock -n 9 || bed_fail "another build in $HOME is running, or a git or west it started is still alive: $HOME/$LOCK_FILE is held (see: fuser $HOME/$LOCK_FILE)"
    for group in "${GROUP_ARGS[@]}"; do
        if ! zephyr_table inputs "$group" >/dev/null; then
            bed_fail "an input of the $group firmware is missing; $COPY_HINT"
        fi
    done
    ROWS=$(zephyr_table guests "${GROUP_ARGS[@]}")
    VERSIONS=$(zephyr_table versions)
    zephyr_preflight "$ROWS"
    rm -rf "${HOME:?}/$TRASH_PREFIX".*
}

zephyr_build() {
    local work group unit rows version tag sdk versions unit_list
    zephyr_args "$@"
    if [ "$ADOPT" -eq 1 ]; then
        # --adopt is the one option that lets this script take over what is already in a home: only
        # a bed host's own provisioner may, never a developer's machine (the dev VM keeps
        # workspaces under the same names), so ask first, before anything is touched.
        guest_need_bed_host
    fi
    zephyr_begin
    rows=$ROWS
    versions=$VERSIONS
    mkdir -p "$OUT"
    work=$OUT/$WORK_NAME
    rm -rf "${work:?}"
    mkdir "$work"
    WORK=$work
    # The groups' manifest and checksums are withdrawn first, so that verify refuses from here on;
    # the elf files of an earlier build stay where they are, bootable, until every unit of the
    # group has been built again, and are then replaced one by one.
    for group in "${GROUP_ARGS[@]}"; do
        zephyr_table inputs "$group" >"$work/$group.manifest"
        rm -f "${OUT:?}/$group.manifest" "${OUT:?}/$group.sha256"
    done
    # Before the long part: a refused download ends the run before the first build.
    for group in "${GROUP_ARGS[@]}"; do
        zephyr_hosttools "$group"
    done
    zephyr_each_version "$versions" "$rows"
    for group in "${GROUP_ARGS[@]}"; do
        local units=()
        unit_list=$(zephyr_units "$group" "$rows")
        while IFS= read -r unit; do
            [ -n "$unit" ] || continue
            [ -f "$work/$unit.elf" ] || bed_fail "the build of $unit left no $work/$unit.elf"
            units+=("$unit.elf")
        done <<<"$unit_list"
        for unit in "${units[@]}"; do
            mv "$work/$unit" "$OUT/$unit"
        done
        (cd "$OUT" && sha256sum "${units[@]}") >"$work/$group.sha256"
        mv "$work/$group.sha256" "$OUT/$group.sha256"
        mv "$work/$group.manifest" "$OUT/$group.manifest"
    done
    rmdir "$work"
}

# zephyr_verify: DIR holds, for each group, a manifest that is this checkout's, an elf for every
# guest of the group, and the checksum each elf was recorded with.
zephyr_verify() {
    local group want have unit recorded actual listed rows unit_list sdk file
    zephyr_args "$@"
    [ "$ADOPT" -eq 0 ] || zephyr_usage
    rows=$(zephyr_table guests "${GROUP_ARGS[@]}")
    for group in "${GROUP_ARGS[@]}"; do
        [ -f "$OUT/$group.manifest" ] ||
            bed_fail "$OUT/$group.manifest is missing: the $group firmware was not built here, or its build was cut off"
        [ -f "$OUT/$group.sha256" ] || bed_fail "$OUT/$group.sha256 is missing: the $group build was cut off"
        want=$(zephyr_table inputs "$group") ||
            bed_fail "an input of the $group firmware is missing; $COPY_HINT"
        have=$(<"$OUT/$group.manifest")
        [ "$want" = "$have" ] ||
            bed_fail "the $group firmware in $OUT was built from other inputs than this checkout's (compare $OUT/$group.manifest with: $(basename "$0") inputs $group)"
        listed=0
        unit_list=$(zephyr_units "$group" "$rows")
        while IFS= read -r unit; do
            [ -n "$unit" ] || continue
            listed=$((listed + 1))
            [ -f "$OUT/$unit.elf" ] || bed_fail "$OUT/$unit.elf is missing"
            recorded=$(awk -v name="$unit.elf" '$2 == name { print $1 }' "$OUT/$group.sha256")
            [ -n "$recorded" ] || bed_fail "$OUT/$group.sha256 does not list $unit.elf"
            actual=$(sha256sum "$OUT/$unit.elf")
            [ "${actual%% *}" = "$recorded" ] || bed_fail "$OUT/$unit.elf is not the firmware recorded in $group.sha256"
        done <<<"$unit_list"
        [ "$(wc -l <"$OUT/$group.sha256")" -eq "$listed" ] ||
            bed_fail "$OUT/$group.sha256 lists more than the $group guests"
        sdk=$(zephyr_qemu_sdk "$group")
        if [ -n "$sdk" ]; then
            file=$(zephyr_hosttools_file "$OUT" "$sdk") || exit 1
            [ -f "$file" ] || bed_fail "$file is missing: the $group build holds the host tools of Zephyr SDK $sdk"
            zephyr_sdk_check "$sdk" hosttools "$file" || exit 1
        fi
    done
}

# zephyr_install_root: the directory the tests and the lab file look for the workspaces in: the
# table's, which must be there and writable (the script makes no home of its own, and a machine
# that has none must make it first).
zephyr_install_root() {
    local root
    root=$(zephyr_table get install_root) || exit $?
    if [ ! -d "$root" ] || [ ! -w "$root" ]; then
        bed_fail "$root (the table's install_root) is not a directory this user can write: make it first"
    fi
    echo "$root"
}

# zephyr_hosttools_verb GROUP DIR: the `hosttools` verb (see the header). `zephyr_hosttools` works in
# OUT and WORK as `build` sets them: here WORK is a scratch directory of OUT, removed in every case.
zephyr_hosttools_verb() {
    [ "$#" -eq 2 ] || zephyr_usage
    case $1 in -*) zephyr_usage ;; esac
    # DIR is always given, so the home is never asked for; a bare runner step may not have one.
    : "${HOME:=/nonexistent}"
    zephyr_args "$1" --out "$2"
    mkdir -p "$OUT"
    WORK=$(mktemp -d "$OUT/$WORK_NAME.XXXXXX")
    trap 'rm -rf "${WORK:?}"' EXIT
    zephyr_hosttools "${GROUP_ARGS[0]}"
}

# zephyr_workspaces GROUP...: the `workspaces` verb (see the header): `build` without the builds, in
# the install root. Only the home changes: the ownership rules, the lock, the venv, the workspace,
# the patches and the SDK are the build's own functions.
zephyr_workspaces() {
    local version tag sdk root
    [ "$#" -ge 1 ] || zephyr_usage
    for tag in "$@"; do
        case $tag in -*) zephyr_usage ;; esac
    done
    root=$(zephyr_install_root) || exit $?
    HOME=$root
    export HOME
    GROUP_ARGS=("$@")
    ADOPT=0
    zephyr_groups
    zephyr_begin
    zephyr_each_version "$VERSIONS" "$ROWS" setup
}

case "${1:-}" in
packages)
    zephyr_packages
    ;;
build)
    shift
    zephyr_build "$@"
    ;;
verify)
    shift
    zephyr_verify "$@"
    ;;
inputs)
    shift
    zephyr_table inputs "$@"
    ;;
workspaces)
    shift
    zephyr_workspaces "$@"
    ;;
hosttools)
    shift
    zephyr_hosttools_verb "$@"
    ;;
qemu)
    [ "$#" -eq 2 ] || zephyr_usage
    zephyr_qemu "$2"
    ;;
*) zephyr_usage ;;
esac
