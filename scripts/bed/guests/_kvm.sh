# shellcheck shell=bash
# shellcheck disable=SC2034 # ACCEL and ACCEL_WHY are read by the scripts that source this file
# The one check of /dev/kvm for the guest scripts that run a guest on it (busybox.sh, kmodcov.sh, and
# through _ubuntu.sh the Ubuntu guests); sourced after _lib.sh, never run. A file of its own, not part of
# _lib.sh, which the Zephyr firmware's recipe hashes (scripts/bed/zephyr_guests.py RECIPE).
#
# On KVM a guest runs on KVM or the run fails, naming /dev/kvm, before anything is changed; there
# is no fall back. The `vagrant` login, which runs QEMU, is made a member of the group that owns
# /dev/kvm, read from the device: a container has no group of that number. The device is checked,
# and the refusals of the run made, before the group is joined; a join that then fails leaves the
# group made.

KVM_DEVICE=/dev/kvm
ACCEL=tcg
ACCEL_WHY=

# kvm_use WHY: the guest runs on KVM, for the reason WHY (it opens every refusal that names the
# device). The device has to exist and be one that root can open.
kvm_use() {
    local device=$BED_SYSROOT$KVM_DEVICE
    ACCEL_WHY=$1
    [ -e "$device" ] || bed_fail "$ACCEL_WHY but $KVM_DEVICE does not exist"
    { : <>"$device"; } 2>/dev/null ||
        bed_fail "$ACCEL_WHY but $KVM_DEVICE cannot be opened, not even by root"
    ACCEL=kvm
}

# kvm_choose: fill ACCEL from BED_ACCEL, for the scripts whose guests are emulated when it is unset (on
# a VM); with kvm the device is checked.
kvm_choose() {
    case "${BED_ACCEL:-tcg}" in
    kvm) kvm_use "BED_ACCEL=kvm" ;;
    tcg) ACCEL=tcg ;;
    *) bed_fail "BED_ACCEL is '${BED_ACCEL}'; it is unset (tcg), kvm or tcg" ;;
    esac
}

# kvm_vagrant_opens: whether the `vagrant` login can open the device. It is asked of a new process
# of that login, so that the groups it holds now are the ones tried.
kvm_vagrant_opens() {
    sudo -u vagrant sh -c ': <>"$1"' sh "$BED_SYSROOT$KVM_DEVICE" 2>/dev/null
}

# kvm_join: make `vagrant` a member of the group that owns the device.
kvm_join() {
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

# kvm_access [join]: with KVM, the vagrant login has to be able to open the device. With `join` it
# is added to the device's group when it cannot open it; `start` only checks.
kvm_access() {
    [ "$ACCEL" = kvm ] || return 0
    if ! kvm_vagrant_opens; then
        [ "${1:-}" = join ] || bed_fail "$ACCEL_WHY but the login vagrant cannot open $KVM_DEVICE; run install first"
        kvm_join
        kvm_vagrant_opens ||
            bed_fail "$ACCEL_WHY but the login vagrant still cannot open $KVM_DEVICE after joining its group"
    fi
}
