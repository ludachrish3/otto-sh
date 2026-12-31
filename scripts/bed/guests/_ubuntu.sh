# shellcheck shell=bash
# shellcheck disable=SC2034 # the variables below are read by the scripts that source this file
# What the guest scripts of the Ubuntu 24.04 guests share (chaos.sh, ubuntu_modules.sh); sourced after
# _lib.sh and _seed.sh, never run. It is a file of its own so that the Zephyr firmware's recipe
# (scripts/bed/zephyr_guests.py RECIPE, which hashes _lib.sh) does not change when these functions do.
#
# One image, one seed, one overlay and one unit per guest, whichever script starts it. Everything
# the guest IS (its MACs, addresses, TAPs, QEMU command line, firmware, seed, the names of its
# files) is printed by scripts/render_chaos_guest_seed.py, and nothing here restates it. A script
# says WHICH guest with UBUNTU_GUEST_ARGS (`--guest ELEMENT`; empty is the reboot guest), and the
# renderer's answers are read here once, into the variables below.
#
# `install` and `start` are one sequence (ubuntu_install, ubuntu_start) for every Ubuntu guest, so
# that a refusal, a reseed or a restart is decided in one place. What differs is a hook of the
# script, defined before the sequence runs:
#
#   ubuntu_choose        fill ACCEL (and ACCEL_WHY: why the guest runs on KVM, when it does), and
#                        UBUNTU_GUEST_ARGS when the script serves more than the reboot guest
#   ubuntu_write_files   write the program the unit runs (WRAPPER) and the unit, with ubuntu_put
#
# and these, which a script may leave out:
#
#   ubuntu_host_setup    what `install` does to the host between the packages and the guest's home
#   ubuntu_check_program a refusal of `start` about the program, once it and the unit are there
#   ubuntu_host_start    what `start` does to the host before the guest's disk is touched
#
# Two things the renderer says about a guest and a script chooses, both read here:
#
#   DISK_KIND   `fresh` when the guest's unit makes the overlay anew at each start (the unit's own
#               `prepare`, the only place that makes it: this file makes none and asks for none),
#               `kept` when the overlay is made once, by `start`. A fresh guest also has an ssh
#               host key of its own, made once by `install` and put in its seed, since its disk,
#               and the key on it, is new at each start.
#   ON_DEMAND   `1` when the unit is installed and not enabled: `install` leaves it disabled and
#               `start` prepares everything a start needs and does not start it. A script sets it
#               in ubuntu_choose.
#
# Whether the guest restarts is _lib.sh's: the record hashes the program, the unit and the three
# seed files, which guest_files_of below lists.
#
# One rule for the accelerator: a guest runs on KVM or on TCG, as ubuntu_choose says. On KVM it
# runs on KVM or the run fails, naming /dev/kvm, before anything is changed; there is no fall back.
# The `vagrant` login is made a member of the group that owns /dev/kvm, read from the device: a
# container has no group of that number. The device is checked, and the refusals of the run made,
# before the group is joined; a join that then fails leaves the group made.

RENDERER=$BED_ROOT/scripts/render_chaos_guest_seed.py
KVM_DEVICE=/dev/kvm
# Free space, under the guest's home's parent, that an image to download needs. The room for an
# overlay made over an image that is already there is not checked: it grows on the guest's own use.
FETCH_FREE_MB=3072
ACCEL=tcg
ACCEL_WHY=
ON_DEMAND=
ARCH=
ELEMENT=
UNIT=
HOME_DIR=
WRAPPER=
OVERLAY=
ISO=
DISK_GB=
DISK_KIND=
HOST_KEY=
IMAGE_URL=
IMAGE_SHA=
IMAGE_NAME=
NEED_FETCH=
SEED_MOVE=
UBUNTU_GUEST_ARGS=()
# The files cloud-localds reads, which are the whole of the seed.
SEED_FILES=(user-data meta-data network-config)

# ubuntu_hook NAME: run the hook NAME when the script defines it.
ubuntu_hook() {
    if declare -F "$1" >/dev/null; then
        "$1"
    fi
}

# ubuntu_render ARG...: the renderer's output, for the script's guest (the image pins and the lookup
# of a guest by its hop name none); a renderer that fails stops the run.
ubuntu_render() {
    local args=("$@")
    case $1 in
    --image-pin | --guest-on) ;;
    *) args+=("${UBUNTU_GUEST_ARGS[@]}") ;;
    esac
    python3 -B "$RENDERER" "${args[@]}" || bed_fail "the renderer failed: $*"
}

# ubuntu_put PATH MODE ARG...: write the renderer's output to PATH only when it differs. The output
# is held whole first, so a renderer that dies half way never leaves a truncated file; the `x`
# keeps the text's own last newline through the command substitution.
ubuntu_put() {
    local path=$1 mode=$2 text
    shift 2
    text=$(python3 -B "$RENDERER" "$@" "${UBUNTU_GUEST_ARGS[@]}" && printf x) ||
        bed_fail "the renderer failed: $*"
    printf '%s' "${text%x}" | bed_put "$path" "$mode"
}

# ubuntu_facts: fill the names and the image pin from the renderer.
ubuntu_facts() {
    local facts pin
    ARCH=$(dpkg --print-architecture)
    facts=$(ubuntu_render --facts)
    IFS=$'\t' read -r ELEMENT UNIT HOME_DIR WRAPPER OVERLAY ISO DISK_GB DISK_KIND <<<"$facts"
    if [ -z "$DISK_KIND" ]; then
        bed_fail "the renderer's facts have fewer than eight fields: '$facts'"
    fi
    case $DISK_KIND in
    fresh | kept) ;;
    *) bed_fail "the renderer's disk kind for $ELEMENT is '$DISK_KIND', not fresh or kept" ;;
    esac
    HOST_KEY=$HOME_DIR/ssh_host_ed25519_key
    pin=$(ubuntu_render --image-pin "$ARCH")
    read -r IMAGE_URL IMAGE_SHA IMAGE_NAME <<<"$pin"
    if [ -z "$IMAGE_NAME" ]; then
        bed_fail "the image pin for $ARCH has fewer than three fields: '$pin'"
    fi
    GUEST_RECORDS=$HOME_DIR
}

# ubuntu_use_kvm WHY: the guest runs on KVM, for the reason WHY (it opens every refusal that names
# the device). The device has to exist and be one that root can open.
ubuntu_use_kvm() {
    local device=$BED_SYSROOT$KVM_DEVICE
    ACCEL_WHY=$1
    [ -e "$device" ] || bed_fail "$ACCEL_WHY but $KVM_DEVICE does not exist"
    { : <>"$device"; } 2>/dev/null ||
        bed_fail "$ACCEL_WHY but $KVM_DEVICE cannot be opened, not even by root"
    ACCEL=kvm
}

# ubuntu_vagrant_opens_kvm: whether the `vagrant` login, which runs QEMU, can open the device. It
# is asked of a new process of that login, so that the groups it holds now are the ones tried.
ubuntu_vagrant_opens_kvm() {
    sudo -u vagrant sh -c ': <>"$1"' sh "$BED_SYSROOT$KVM_DEVICE" 2>/dev/null
}

# ubuntu_kvm_join: make `vagrant` a member of the group that owns the device. A container has the
# host's numeric group and no group of that number, so one is made.
ubuntu_kvm_join() {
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

# ubuntu_kvm_access [join]: with KVM, the vagrant login has to be able to open the device. With
# `join` it is added to the device's group when it cannot open it; `start` only checks.
ubuntu_kvm_access() {
    [ "$ACCEL" = kvm ] || return 0
    if ! ubuntu_vagrant_opens_kvm; then
        [ "${1:-}" = join ] || bed_fail "$ACCEL_WHY but the login vagrant cannot open $KVM_DEVICE; run install first"
        ubuntu_kvm_join
        ubuntu_vagrant_opens_kvm ||
            bed_fail "$ACCEL_WHY but the login vagrant still cannot open $KVM_DEVICE after joining its group"
    fi
}

# ubuntu_sha_of FILE: the file's sha256.
ubuntu_sha_of() {
    local sum
    sum=$(sha256sum "$1") || bed_fail "cannot read $1"
    echo "${sum%% *}"
}

# ubuntu_check_image [hash]: the image must be the pin, and the refusal is made before anything is
# downloaded or changed. Fills NEED_FETCH when the image is missing and no overlay waits for it
# (`install` downloads it; `start` says so). An overlay whose image is gone, or an image that is
# not the pin, is refused: the overlay's own image is not known. A guest whose disk is fresh has
# no overlay that waits for its image: the unit makes one over it at each start, so the image is
# what it needs, and a missing one is fetched. A settled `start` does not hash the image
# (`install` did); one that makes an overlay does, and so does one of a fresh guest.
ubuntu_check_image() {
    local home=$BED_SYSROOT$HOME_DIR way
    way="stop $UNIT if it runs (its open files hold their room), delete both $home/$IMAGE_NAME"
    way="$way and $home/$OVERLAY, and provision again; that makes a new guest"
    NEED_FETCH=
    if [ ! -e "$home/$IMAGE_NAME" ]; then
        [ "$DISK_KIND" = fresh ] || [ ! -e "$home/$OVERLAY" ] || bed_fail "$home/$OVERLAY has no image, and its own is not known: $way"
        NEED_FETCH=1
        return 0
    fi
    [ "${1:-}" = hash ] || return 0
    [ "$(ubuntu_sha_of "$home/$IMAGE_NAME")" = "$IMAGE_SHA" ] ||
        bed_fail "$home/$IMAGE_NAME is not the pinned image: $way"
}

# ubuntu_check_space: the room for an image to download, asked before anything is.
ubuntu_check_space() {
    local home=$BED_SYSROOT$HOME_DIR avail
    [ -n "$NEED_FETCH" ] || return 0
    avail=$(df --output=avail -m "$(dirname "$home")" | tail -n 1)
    if [ "$avail" -lt "$FETCH_FREE_MB" ]; then
        bed_fail "need $FETCH_FREE_MB MB free under $(dirname "$HOME_DIR"), have ${avail} MB"
    fi
}

# ubuntu_clear_parts: a download that was cut off left a `.part`, which the next one removes anyway.
# It goes before the room is measured: the room it holds is the room that download needs.
ubuntu_clear_parts() {
    local part=$BED_SYSROOT$HOME_DIR/$IMAGE_NAME.part
    if [ -e "$part" ]; then
        rm -f "$part"
    fi
}

# ubuntu_download_image DEST: download the pinned image to DEST. Not yet held to the pin.
ubuntu_download_image() {
    curl -fL -o "$1" "$IMAGE_URL"
}

# ubuntu_hold_image FILE: FILE is the pinned image, or it is removed and the run refused.
ubuntu_hold_image() {
    if ! echo "$IMAGE_SHA  $1" | sha256sum -c - >/dev/null; then
        rm -f "$1"
        bed_fail "the cloud image does not match its pinned checksum; it is removed"
    fi
}

# ubuntu_fetch_image: the pinned image, when there is none: made under a part name, held to its
# checksum, owned by vagrant and only then moved, so that a cut leaves a part the next run removes.
# It is the guest-files directory's copy when this host has the directory, else a download.
ubuntu_fetch_image() {
    local image=$BED_SYSROOT$HOME_DIR/$IMAGE_NAME
    [ -n "$NEED_FETCH" ] || return 0
    if [ -n "$GUEST_SEED" ]; then
        guest_seed_take "$IMAGE_NAME" "$image.part"
    else
        ubuntu_download_image "$image.part"
    fi
    ubuntu_hold_image "$image.part"
    chown vagrant:vagrant "$image.part"
    mv "$image.part" "$image"
}

# ubuntu_stage_seed: render the seed beside the live one, as vagrant, which owns it. It replaces a
# staged seed of an earlier run, and appears under its name only once whole.
ubuntu_stage_seed() {
    local home=$BED_SYSROOT$HOME_DIR
    rm -rf "$home/seed.staging" "$home/seed.discard"
    if [ -d "$home/seed.new" ]; then
        # Renamed first: a cut in the removal of a staged seed that `start` reads would leave it
        # partial, and `start` alone would then reseed a healthy guest from it.
        mv "$home/seed.new" "$home/seed.discard"
        rm -rf "$home/seed.discard"
    fi
    local key_args=()
    if [ "$DISK_KIND" = fresh ]; then
        key_args=(--host-key "$BED_SYSROOT$HOST_KEY")
    fi
    sudo -u vagrant python3 -B "$RENDERER" --dest "$home/seed.staging" "${UBUNTU_GUEST_ARGS[@]}" "${key_args[@]}"
    mv "$home/seed.staging" "$home/seed.new"
}

# ubuntu_host_key: a guest whose disk is fresh gets its ssh host key here, once, and keeps it: it
# is made as vagrant under a part name and moved into place, the public half first, so that the
# private half's presence says both are whole. A cut leaves a part, or a public half alone, which
# the next run replaces. It is in the seed, so the guest has the same key at each start.
ubuntu_host_key() {
    local key=$BED_SYSROOT$HOST_KEY
    [ "$DISK_KIND" = fresh ] || return 0
    if [ -e "$key" ] && [ -e "$key.pub" ]; then
        return 0
    fi
    rm -f "$key" "$key.pub" "$key.part" "$key.part.pub"
    sudo -u vagrant ssh-keygen -q -t ed25519 -N '' -C "$ELEMENT" -f "$key.part"
    mv "$key.part.pub" "$key.pub"
    mv "$key.part" "$key"
}

# ubuntu_seed_complete DIR: the three files cloud-localds reads are all there.
ubuntu_seed_complete() {
    local file
    for file in "${SEED_FILES[@]}"; do
        [ -f "$1/$file" ] || return 1
    done
}

# ubuntu_seed_differs NEW LIVE: fill SEED_DIFFERS from the three files cloud-localds reads, compared
# by name: a stray file in the live seed is no change, and a comparison that fails is neither a
# yes nor a no: it stops the run.
SEED_DIFFERS=
ubuntu_seed_differs() {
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

# The two functions _lib.sh asks of a guest script. The guest is named by its element. The program
# the unit runs is in the list: a change of it restarts the guest, as a change of the unit does.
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

# ubuntu_check_files: the refusals of `start` about what `install` leaves: KVM, the program, the unit.
ubuntu_check_files() {
    ubuntu_kvm_access
    [ -e "$BED_SYSROOT$WRAPPER" ] || bed_fail "$BED_SYSROOT$WRAPPER is missing; run install first"
    [ -e "$BED_SYSROOT/etc/systemd/system/$UNIT" ] ||
        bed_fail "$BED_SYSROOT/etc/systemd/system/$UNIT is missing; run install first"
}

# ubuntu_check_seed: the refusals of `start` about the seed and the image, made before it changes
# anything. Fills SEED_MOVE.
ubuntu_check_seed() {
    local home=$BED_SYSROOT$HOME_DIR seed
    if [ ! -d "$home/seed.new" ] && [ ! -d "$home/seed" ]; then
        bed_fail "$home has no seed; run install first"
    fi
    SEED_MOVE=
    for seed in "$home/seed" "$home/seed.new"; do
        if { [ -e "$seed" ] || [ -L "$seed" ]; } && [ ! -d "$seed" ]; then
            bed_fail "$seed exists and is not a directory: nothing is changed; remove it, and run install"
        fi
    done
    if [ -d "$home/seed.new" ] && ! ubuntu_seed_complete "$home/seed.new"; then
        bed_fail "the staged seed $home/seed.new is incomplete; run install first"
    fi
    if [ -d "$home/seed" ] && ! ubuntu_seed_complete "$home/seed"; then
        bed_fail "the seed $home/seed is incomplete and the guest's disk is not touched; delete the seed to make a new guest"
    fi
    if [ -d "$home/seed.new" ]; then
        if [ ! -d "$home/seed" ]; then
            SEED_MOVE=1
        else
            ubuntu_seed_differs "$home/seed.new" "$home/seed"
            SEED_MOVE=$SEED_DIFFERS
        fi
    fi
    # The image is hashed when an overlay is to be made over it, and only then. The unit of a
    # fresh guest makes one at each start.
    if [ -n "$SEED_MOVE" ] || [ "$DISK_KIND" = fresh ] || [ ! -e "$home/$OVERLAY" ]; then
        ubuntu_check_image hash
    else
        ubuntu_check_image
    fi
    [ -z "$NEED_FETCH" ] || bed_fail "$home/$IMAGE_NAME is missing; run install first"
}

# ubuntu_make_stopped: stop the guest, once per run, before something it runs on is made or dropped.
UBUNTU_STOPPED=
ubuntu_make_stopped() {
    local state
    if [ -z "$UBUNTU_STOPPED" ]; then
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
        UBUNTU_STOPPED=1
    fi
}

# ubuntu_reseed: make the guest's seed, seed iso and overlay what the staged seed says. The seed is
# the guest's identity, so a changed one is the only way a change reaches a guest that has booted:
# the guest is stopped, its overlay and iso are dropped, and the new seed moves in. A cut anywhere
# in it leaves a state the next run finishes: the staged seed stays until its move, and an iso or
# an overlay that is missing is made.
ubuntu_reseed() {
    local home=$BED_SYSROOT$HOME_DIR
    if [ -n "$SEED_MOVE" ]; then
        ubuntu_make_stopped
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
        ubuntu_make_stopped
        rm -f "$home/$ISO.part"
        cloud-localds -N "$home/seed/network-config" "$home/$ISO.part" \
            "$home/seed/user-data" "$home/seed/meta-data"
        chown vagrant:vagrant "$home/$ISO.part"
        mv "$home/$ISO.part" "$home/$ISO"
    fi
    # A fresh guest's overlay is the unit's to make, at each start.
    if [ "$DISK_KIND" = kept ] && [ ! -e "$home/$OVERLAY" ]; then
        ubuntu_make_stopped
        rm -f "$home/$OVERLAY.part"
        qemu-img create -f qcow2 -b "$HOME_DIR/$IMAGE_NAME" -F qcow2 "$home/$OVERLAY.part" "${DISK_GB}G"
        chown vagrant:vagrant "$home/$OVERLAY.part"
        mv "$home/$OVERLAY.part" "$home/$OVERLAY"
    fi
}

# ubuntu_packages: what the guests need on their host, which `install` and an image build install. It
# is run by an image build too, on a machine that is no bed host: it has no guard.
ubuntu_packages() {
    local qemu="qemu-system-x86"
    if [ "$(dpkg --print-architecture)" = arm64 ]; then
        qemu="qemu-system-arm"
    fi
    bed_apt_install python3 curl cloud-image-utils qemu-utils "$qemu"
}

# ubuntu_install: the whole of `install`. Nothing that is running is touched.
ubuntu_install() {
    guest_need_bed_host
    guest_seed_resolve
    ubuntu_choose
    # python3 reads the guest's names; it is the one package installed before the refusals.
    bed_apt_install python3
    ubuntu_facts
    ubuntu_clear_parts
    ubuntu_check_image hash
    ubuntu_check_space
    ubuntu_kvm_access join
    ubuntu_packages
    ubuntu_hook ubuntu_host_setup
    install -d -o vagrant -g vagrant "$BED_SYSROOT$HOME_DIR"
    ubuntu_fetch_image
    ubuntu_host_key
    ubuntu_stage_seed
    ubuntu_write_files
    if [ -n "$ON_DEMAND" ]; then
        # Not started with the host: something that wants the guest starts it. A unit that was
        # enabled is not any more (read back: a state that cannot be read is no answer); one
        # that runs is left running here and stopped by `start`.
        local unit_state
        systemctl disable "$UNIT" || true
        unit_state=$(systemctl is-enabled "$UNIT" 2>/dev/null) || true
        if [ -z "$unit_state" ] || [ "$unit_state" = enabled ]; then
            echo "$UNIT is not disabled: systemctl is-enabled says '${unit_state:-nothing}'" >&2
            return 1
        fi
    else
        bed_enable "$UNIT"
    fi
}

# ubuntu_start: the whole of `start`: every refusal first, then the reseed and the restart.
ubuntu_start() {
    guest_need_bed_host
    ubuntu_choose
    ubuntu_facts
    ubuntu_check_files
    ubuntu_hook ubuntu_check_program
    ubuntu_check_seed
    ubuntu_hook ubuntu_host_start
    if [ -n "$ON_DEMAND" ]; then
        # Everything a start needs, and no start: a guest that runs is stopped before its seed
        # changes, the unit is loaded, and no record says it was started with these files.
        ubuntu_make_stopped
        ubuntu_reseed
        systemctl daemon-reload
        rm -f "$BED_SYSROOT$GUEST_RECORDS/started-$ELEMENT"
        return 0
    fi
    ubuntu_reseed
    guest_start "$ELEMENT"
    guest_finish
}
