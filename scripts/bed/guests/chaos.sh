#!/bin/bash
# The reboot guest on test4: one Ubuntu 24.04 cloud image under QEMU, behind its own pair of TAPs,
# that the chaos lane reboots so that no hypervisor VM is ever stranded. `chaos.sh install|start|
# packages`, run as root, and safe to run again; provision/_lib.sh says what the verbs and the rerun
# rules are, and _lib.sh (here) decides when the guest restarts. It runs after zephyr.sh on its host.
#
# Everything the guest IS (its MACs, addresses, TAPs, QEMU command line, firmware, seed, the names
# of its files) is printed by scripts/render_chaos_guest_seed.py, and this script restates none of
# it. The guest is amd64 or arm64 as its host is.
#
#   install  the packages, the journal cap, the cloud image (held to its pin: moved into place only
#            once whole), the seed staged beside the live one, the wrapper and the unit. Nothing
#            that is running is touched.
#   start    reseeds the guest when its seed changed, then restarts it when it needs it. A reseed
#            throws the guest's disk away (its overlay and seed iso), so it is made exactly then
#            and when the overlay was deleted, and nowhere else. A run cut off part way is
#            finished by the next one: the stages are told apart by what is on disk, and a stopped
#            guest is restarted. Every refusal `start` can make is made before it changes anything.
#
# On a runner the image is taken from the guest-files directory instead of downloaded, copied and held
# to the pin as a download is, and a missing one fails the run (_seed.sh says how). `fetch DIR`
# downloads the image into DIR, held to the pin, by the same function `install` downloads with.
#
# The image is the pin or the run refuses (install before it downloads anything, start before it
# changes anything): an overlay with no image, or an image that is not the pin, cannot be told
# from one that is the overlay's own, so neither is replaced or adopted. The way out is the same:
# delete the image and the overlay, and provision again; that makes a new guest.
#
# One rule for the accelerator: the guest runs on TCG, always, unless BED_KVM=1 is set. With
# BED_KVM=1 it runs on KVM or the run fails, naming /dev/kvm, before anything is changed; there is
# no fall back, and nothing about the host decides it. Any other non-empty value is refused. The
# `vagrant` login is made a member of the group that owns /dev/kvm, read from the device: a
# container has no group of that number. A reboot under TCG is slower than the guest's own reboot
# timeout, so a container must set BED_KVM=1 (and must give it to both verbs). `start` refuses a
# wrapper that was written for the other accelerator. The device is checked, and the refusals of
# the run made, before the group is joined; a join that then fails leaves the group made.
set -euo pipefail
# shellcheck source=../provision/_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/../provision/_lib.sh"
# shellcheck source=_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"
# shellcheck source=_seed.sh
. "$(dirname "${BASH_SOURCE[0]}")/_seed.sh"

RENDERER=$BED_ROOT/scripts/render_chaos_guest_seed.py
KVM_DEVICE=/dev/kvm
JOURNAL_CONF=/etc/systemd/journald.conf.d/otto-chaos.conf
JOURNAL_MAX=200M
# Free space, under the guest's home's parent, that an image to download needs. The room for an
# overlay made over an image that is already there is not checked: it grows on the guest's own use.
FETCH_FREE_MB=3072
ACCEL=tcg
ARCH=
ELEMENT=
UNIT=
HOME_DIR=
WRAPPER=
OVERLAY=
ISO=
DISK_GB=
IMAGE_URL=
IMAGE_SHA=
IMAGE_NAME=
NEED_FETCH=
SEED_MOVE=
# The files cloud-localds reads, which are the whole of the seed.
SEED_FILES=(user-data meta-data network-config)

# chaos_render ARG...: the renderer's output; a renderer that fails stops the run.
chaos_render() {
    python3 -B "$RENDERER" "$@" || bed_fail "the renderer failed: $*"
}

# chaos_put PATH MODE ARG...: write the renderer's output to PATH only when it differs. The output
# is held whole first, so a renderer that dies half way never leaves a truncated file; the `x`
# keeps the text's own last newline through the command substitution.
chaos_put() {
    local path=$1 mode=$2 text
    shift 2
    text=$(python3 -B "$RENDERER" "$@" && printf x) || bed_fail "the renderer failed: $*"
    printf '%s' "${text%x}" | bed_put "$path" "$mode"
}

# chaos_facts: fill the names and the image pin from the renderer.
chaos_facts() {
    local facts pin
    ARCH=$(dpkg --print-architecture)
    facts=$(chaos_render --facts)
    IFS=$'\t' read -r ELEMENT UNIT HOME_DIR WRAPPER OVERLAY ISO DISK_GB <<<"$facts"
    if [ -z "$DISK_GB" ]; then
        bed_fail "the renderer's facts have fewer than seven fields: '$facts'"
    fi
    pin=$(chaos_render --image-pin "$ARCH")
    read -r IMAGE_URL IMAGE_SHA IMAGE_NAME <<<"$pin"
    if [ -z "$IMAGE_NAME" ]; then
        bed_fail "the image pin for $ARCH has fewer than three fields: '$pin'"
    fi
    GUEST_RECORDS=$HOME_DIR
}

# chaos_vagrant_opens_kvm: whether the `vagrant` login, which runs QEMU, can open the device. It
# is asked of a new process of that login, so that the groups it holds now are the ones tried.
chaos_vagrant_opens_kvm() {
    sudo -u vagrant sh -c ': <>"$1"' sh "$BED_SYSROOT$KVM_DEVICE" 2>/dev/null
}

# chaos_kvm_join: make `vagrant` a member of the group that owns the device. A container has the
# host's numeric group and no group of that number, so one is made.
chaos_kvm_join() {
    local gid group
    gid=$(stat -c %g "$BED_SYSROOT$KVM_DEVICE")
    [ "$gid" != 0 ] || bed_fail "$KVM_DEVICE belongs to root's group; the login vagrant is not added to it"
    group=$(getent group "$gid" | cut -d: -f1 || true)
    if [ -z "$group" ]; then
        group=hostkvm
        groupadd -g "$gid" "$group" || bed_fail "cannot make the group $group with the id $gid of $KVM_DEVICE"
    fi
    usermod -aG "$group" vagrant
}

# chaos_accel: fill ACCEL from BED_KVM, before anything is changed: with BED_KVM=1 the device has
# to exist and be one that root can open.
chaos_accel() {
    local device=$BED_SYSROOT$KVM_DEVICE
    case "${BED_KVM:-}" in
    "") ACCEL=tcg ;;
    1)
        [ -e "$device" ] || bed_fail "BED_KVM=1 but $KVM_DEVICE does not exist"
        { : <>"$device"; } 2>/dev/null ||
            bed_fail "BED_KVM=1 but $KVM_DEVICE cannot be opened, not even by root"
        ACCEL=kvm
        ;;
    *) bed_fail "BED_KVM is '${BED_KVM}'; it is unset (TCG) or 1 (KVM)" ;;
    esac
}

# chaos_kvm_access [join]: with KVM, the vagrant login has to be able to open the device. With
# `join` it is added to the device's group when it cannot open it; `start` only checks.
chaos_kvm_access() {
    [ "$ACCEL" = kvm ] || return 0
    if ! chaos_vagrant_opens_kvm; then
        [ "${1:-}" = join ] || bed_fail "BED_KVM=1 but the login vagrant cannot open $KVM_DEVICE; run install first"
        chaos_kvm_join
        chaos_vagrant_opens_kvm ||
            bed_fail "BED_KVM=1 but the login vagrant still cannot open $KVM_DEVICE after joining its group"
    fi
}

# chaos_accel_arg TEXT: the argument after `-accel` in a wrapper's text.
chaos_accel_arg() {
    local text=$1
    text=${text#* -accel }
    echo "${text%% *}"
}

# chaos_sha_of FILE: the file's sha256.
chaos_sha_of() {
    local sum
    sum=$(sha256sum "$1") || bed_fail "cannot read $1"
    echo "${sum%% *}"
}

# chaos_check_image [hash]: the image must be the pin, and the refusal is made before anything is
# downloaded or changed. Fills NEED_FETCH when the image is missing and no overlay waits for it
# (`install` downloads it; `start` says so). An overlay whose image is gone, or an image that is
# not the pin, is refused: the overlay's own image is not known. A settled `start` does not
# hash the image (`install` did); one that makes an overlay does.
chaos_check_image() {
    local home=$BED_SYSROOT$HOME_DIR way
    way="stop $UNIT if it runs (its open files hold their room), delete both $home/$IMAGE_NAME"
    way="$way and $home/$OVERLAY, and provision again; that makes a new guest"
    NEED_FETCH=
    if [ ! -e "$home/$IMAGE_NAME" ]; then
        [ ! -e "$home/$OVERLAY" ] || bed_fail "$home/$OVERLAY has no image, and its own is not known: $way"
        NEED_FETCH=1
        return 0
    fi
    [ "${1:-}" = hash ] || return 0
    [ "$(chaos_sha_of "$home/$IMAGE_NAME")" = "$IMAGE_SHA" ] ||
        bed_fail "$home/$IMAGE_NAME is not the pinned image: $way"
}

# chaos_check_space: the room for an image to download, asked before anything is.
chaos_check_space() {
    local home=$BED_SYSROOT$HOME_DIR avail
    [ -n "$NEED_FETCH" ] || return 0
    avail=$(df --output=avail -m "$(dirname "$home")" | tail -n 1)
    if [ "$avail" -lt "$FETCH_FREE_MB" ]; then
        bed_fail "need $FETCH_FREE_MB MB free under $(dirname "$HOME_DIR"), have ${avail} MB"
    fi
}

# chaos_clear_parts: a download that was cut off left a `.part`, which the next one removes anyway.
# It goes before the room is measured: the room it holds is the room that download needs.
chaos_clear_parts() {
    local part=$BED_SYSROOT$HOME_DIR/$IMAGE_NAME.part
    if [ -e "$part" ]; then
        rm -f "$part"
    fi
}

# chaos_download_image DEST: download the pinned image to DEST. Not yet held to the pin.
chaos_download_image() {
    curl -fL -o "$1" "$IMAGE_URL"
}

# chaos_hold_image FILE: FILE is the pinned image, or it is removed and the run refused.
chaos_hold_image() {
    if ! echo "$IMAGE_SHA  $1" | sha256sum -c - >/dev/null; then
        rm -f "$1"
        bed_fail "the cloud image does not match its pinned checksum; it is removed"
    fi
}

# chaos_fetch_image: the pinned image, when there is none: made under a part name, held to its
# checksum, owned by vagrant and only then moved, so that a cut leaves a part the next run removes.
# It is the guest-files directory's copy when this host has the directory, else a download.
chaos_fetch_image() {
    local image=$BED_SYSROOT$HOME_DIR/$IMAGE_NAME
    [ -n "$NEED_FETCH" ] || return 0
    if [ -n "$GUEST_SEED" ]; then
        guest_seed_take "$IMAGE_NAME" "$image.part"
    else
        chaos_download_image "$image.part"
    fi
    chaos_hold_image "$image.part"
    chown vagrant:vagrant "$image.part"
    mv "$image.part" "$image"
}

# chaos_stage_seed: render the seed beside the live one, as vagrant, which owns it. It replaces a
# staged seed of an earlier run, and appears under its name only once whole.
chaos_stage_seed() {
    local home=$BED_SYSROOT$HOME_DIR
    rm -rf "$home/seed.staging" "$home/seed.discard"
    if [ -d "$home/seed.new" ]; then
        # Renamed first: a cut in the removal of a staged seed that `start` reads would leave it
        # partial, and `start` alone would then reseed a healthy guest from it.
        mv "$home/seed.new" "$home/seed.discard"
        rm -rf "$home/seed.discard"
    fi
    sudo -u vagrant python3 -B "$RENDERER" --dest "$home/seed.staging"
    mv "$home/seed.staging" "$home/seed.new"
}

# chaos_seed_complete DIR: the three files cloud-localds reads are all there.
chaos_seed_complete() {
    local file
    for file in "${SEED_FILES[@]}"; do
        [ -f "$1/$file" ] || return 1
    done
}

# chaos_seed_differs NEW LIVE: fill SEED_DIFFERS from the three files cloud-localds reads, compared
# by name: a stray file in the live seed is no change, and a comparison that fails is neither a
# yes nor a no: it stops the run.
SEED_DIFFERS=
chaos_seed_differs() {
    local file rc
    SEED_DIFFERS=
    for file in "${SEED_FILES[@]}"; do
        rc=0
        cmp -s "$1/$file" "$2/$file" || rc=$?
        case $rc in
        0) ;;
        1) SEED_DIFFERS=1 ;;
        *) bed_fail "cannot compare $1/$file with $2/$file (cmp status $rc): nothing is changed" ;;
        esac
    done
}

# The two functions _lib.sh asks of a guest script. The guest is named by its element.
guest_unit_of() {
    echo "$UNIT"
}

guest_files_of() {
    local file
    printf '%s\n' "$BED_SYSROOT$WRAPPER" "$BED_SYSROOT/etc/systemd/system/$UNIT"
    for file in "${SEED_FILES[@]}"; do
        printf '%s\n' "$BED_SYSROOT$HOME_DIR/seed/$file"
    done
}

# chaos_start_checks: every refusal `start` can make, before it changes anything. Fills SEED_MOVE.
chaos_start_checks() {
    local home=$BED_SYSROOT$HOME_DIR wrote now seed
    chaos_kvm_access
    [ -e "$BED_SYSROOT$WRAPPER" ] || bed_fail "$BED_SYSROOT$WRAPPER is missing; run install first"
    [ -e "$BED_SYSROOT/etc/systemd/system/$UNIT" ] ||
        bed_fail "$BED_SYSROOT/etc/systemd/system/$UNIT is missing; run install first"
    wrote=$(chaos_accel_arg "$(<"$BED_SYSROOT$WRAPPER")")
    now=$(chaos_accel_arg "$(chaos_render --wrapper "$ARCH" --accel "$ACCEL")")
    [ "$wrote" = "$now" ] ||
        bed_fail "$WRAPPER was written for -accel $wrote, and BED_KVM asks for -accel $now: run install with the same BED_KVM"
    if [ ! -d "$home/seed.new" ] && [ ! -d "$home/seed" ]; then
        bed_fail "$home has no seed; run install first"
    fi
    SEED_MOVE=
    for seed in "$home/seed" "$home/seed.new"; do
        if { [ -e "$seed" ] || [ -L "$seed" ]; } && [ ! -d "$seed" ]; then
            bed_fail "$seed exists and is not a directory: nothing is changed; remove it, and run install"
        fi
    done
    if [ -d "$home/seed.new" ] && ! chaos_seed_complete "$home/seed.new"; then
        bed_fail "the staged seed $home/seed.new is incomplete; run install first"
    fi
    if [ -d "$home/seed" ] && ! chaos_seed_complete "$home/seed"; then
        bed_fail "the seed $home/seed is incomplete and the guest's disk is not touched; delete the seed to make a new guest"
    fi
    if [ -d "$home/seed.new" ]; then
        if [ ! -d "$home/seed" ]; then
            SEED_MOVE=1
        else
            chaos_seed_differs "$home/seed.new" "$home/seed"
            SEED_MOVE=$SEED_DIFFERS
        fi
    fi
    # The image is hashed when an overlay is to be made over it, and only then.
    if [ -n "$SEED_MOVE" ] || [ ! -e "$home/$OVERLAY" ]; then
        chaos_check_image hash
    else
        chaos_check_image
    fi
    [ -z "$NEED_FETCH" ] || bed_fail "$home/$IMAGE_NAME is missing; run install first"
}

# chaos_make_stopped: stop the guest, once per run, before something it runs on is made or dropped.
CHAOS_STOPPED=
chaos_make_stopped() {
    local state
    if [ -z "$CHAOS_STOPPED" ]; then
        systemctl stop "$UNIT" 2>/dev/null || true
        # The stop's own result is not trusted, and neither is a yes or no: the state is read, and
        # only `inactive` (a unit that does not exist reads so) or `failed` lets a file go.
        # Anything else, an error and an empty answer included, ends the run before a file is
        # removed: QEMU would go on writing to a disk nobody can find.
        state=$(systemctl show -p ActiveState --value "$UNIT" 2>/dev/null) || state=
        case $state in
        inactive | failed) ;;
        *) bed_fail "$UNIT is '${state:-unknown}' after systemctl stop, not inactive or failed: nothing was removed" ;;
        esac
        CHAOS_STOPPED=1
    fi
}

# chaos_reseed: make the guest's seed, seed iso and overlay what the staged seed says. The seed is
# the guest's identity, so a changed one is the only way a change reaches a guest that has booted:
# the guest is stopped, its overlay and iso are dropped, and the new seed moves in. A cut anywhere
# in it leaves a state the next run finishes: the staged seed stays until its move, and an iso or
# an overlay that is missing is made.
chaos_reseed() {
    local home=$BED_SYSROOT$HOME_DIR
    if [ -n "$SEED_MOVE" ]; then
        chaos_make_stopped
        rm -f "$home/$OVERLAY" "$home/$ISO"
        # Renamed, never removed in place: a cut would leave a live seed that is half there,
        # which no later run could tell from a seed that was never whole.
        if [ -d "$home/seed" ]; then
            mv "$home/seed" "$home/seed.discard"
        fi
        mv "$home/seed.new" "$home/seed"
        rm -rf "$home/seed.discard"
    fi
    if [ -d "$home/seed.new" ]; then
        # The staged seed is the live one's twin: renamed first, so that a cut in the removal
        # leaves a name nothing reads.
        mv "$home/seed.new" "$home/seed.staging"
        rm -rf "$home/seed.staging"
    fi
    # A guest that runs on a file about to be made is stopped first, so that it is restarted onto
    # the new one. Each file is made under a name of its own, owned by vagrant, and only then
    # moved: a cut never leaves a half-made one, or one owned by root, that the next run would
    # take for whole.
    if [ ! -e "$home/$ISO" ]; then
        chaos_make_stopped
        rm -f "$home/$ISO.part"
        cloud-localds -N "$home/seed/network-config" "$home/$ISO.part" \
            "$home/seed/user-data" "$home/seed/meta-data"
        chown vagrant:vagrant "$home/$ISO.part"
        mv "$home/$ISO.part" "$home/$ISO"
    fi
    if [ ! -e "$home/$OVERLAY" ]; then
        chaos_make_stopped
        rm -f "$home/$OVERLAY.part"
        qemu-img create -f qcow2 -b "$HOME_DIR/$IMAGE_NAME" -F qcow2 "$home/$OVERLAY.part" "${DISK_GB}G"
        chown vagrant:vagrant "$home/$OVERLAY.part"
        mv "$home/$OVERLAY.part" "$home/$OVERLAY"
    fi
}

# `packages` is run by an image build too, on a machine that is no bed host: it has no guard.
role_packages() {
    local qemu="qemu-system-x86"
    if [ "$(dpkg --print-architecture)" = arm64 ]; then
        qemu="qemu-system-arm"
    fi
    bed_apt_install python3 curl cloud-image-utils qemu-utils "$qemu"
}

# fetch DIR: the pinned image of this machine's architecture, downloaded into DIR.
role_fetch() {
    bed_apt_install python3
    chaos_facts
    mkdir -p "$1"
    chaos_download_image "$1/$IMAGE_NAME"
    chaos_hold_image "$1/$IMAGE_NAME"
}

role_install() {
    guest_need_bed_host
    guest_seed_resolve
    chaos_accel
    # python3 reads the guest's names; it is the one package installed before the refusals.
    bed_apt_install python3
    chaos_facts
    chaos_clear_parts
    chaos_check_image hash
    chaos_check_space
    chaos_kvm_access join
    role_packages
    # The guest's console writes to the journal: cap it. The journal is restarted by `start`.
    mkdir -p "$BED_SYSROOT${JOURNAL_CONF%/*}"
    bed_put "$JOURNAL_CONF" 0644 systemd-journald <<EOF
[Journal]
SystemMaxUse=$JOURNAL_MAX
EOF
    install -d -o vagrant -g vagrant "$BED_SYSROOT$HOME_DIR"
    chaos_fetch_image
    chaos_stage_seed
    chaos_put "$WRAPPER" 0755 --wrapper "$ARCH" --accel "$ACCEL"
    chown vagrant:vagrant "$BED_SYSROOT$WRAPPER"
    chaos_put "/etc/systemd/system/$UNIT" 0644 --unit
    bed_enable "$UNIT"
}

role_start() {
    guest_need_bed_host
    chaos_accel
    chaos_facts
    chaos_start_checks
    bed_up systemd-journald
    journalctl --vacuum-size="$JOURNAL_MAX"
    chaos_reseed
    guest_start "$ELEMENT"
    guest_finish
}

guest_fetch_verb "$@"
bed_dispatch "$@"
