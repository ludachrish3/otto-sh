#!/bin/bash
# The old-kernel guests on test1: small QEMU guests, one per kernel build that the kernel-module
# coverage library is proven on (docs/architecture/subsystems/kmodcov-guests.md). `kmodcov.sh
# install|start|packages`, run as root, and safe to run again; provision/_lib.sh says what the verbs
# and the rerun rules are.
#
# The guests are on demand: the suite starts each one when a test needs it, through the template unit
# kmodcov-guest@<id>, and stops it after. So `install` writes everything a guest is started from and
# enables nothing, and `start` starts none. It checks that the guests are installed, for the
# accelerator this run asks for, and makes their TAPs.
#
# What a guest is (its addresses, its files, its machine and kernel command line) is asked of
# tests/_fixtures/kmodcov_guests.py, and nothing here restates it. BED_KMODCOV_KERNEL (boot.sh, from
# the run file) names one kernel of the guests' build recipe: then its guests alone are installed
# and checked. Empty or unset, as on a VM, it is every guest.
#
# The guests are emulated unless BED_ACCEL=kvm asks for KVM (_kvm.sh). On KVM their CPU and its
# vendor are fixed, so that a guest is the same on every runner.
#
# A guest's kernel and initramfs come from the release the helper's pin file names, through the
# helper's own cache of the login vagrant: a file is downloaded only when the cache has none with the
# pinned hash, and never with OTTO_KMODCOV_NO_PULL=1: a file the cache lacks then fails the install.
# A container of the runner's bed that is told so (boot.sh, from the run file) has the files of its one
# kernel mounted (_seed.sh): that directory is the helper's cache there, read and never written.
set -euo pipefail
# shellcheck source=../provision/_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/../provision/_lib.sh"
# shellcheck source=_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"
# shellcheck source=_kvm.sh
. "$(dirname "${BASH_SOURCE[0]}")/_kvm.sh"
# shellcheck source=_seed.sh
. "$(dirname "${BASH_SOURCE[0]}")/_seed.sh"

HELPER=$BED_ROOT/tests/_fixtures/kmodcov_guests.py
HOME_DIR=/home/vagrant/kmodcov-guests
TAP_HELPER=/usr/local/sbin/kmodcov-guest-tap
TEMPLATE=/etc/systemd/system/kmodcov-guest@.service
GUESTS=()

# test1 runs the BusyBox guests under the same QEMU: a package install that replaced a library of it
# had needrestart restart them.
export NEEDRESTART_SUSPEND=1

# kmodcov_read_guests: fill GUESTS with the helper's rows, one a guest: id, test1's address, the
# guest's address, TAP and console port.
kmodcov_read_guests() {
    local table
    table=$(python3 -I "$HELPER" test1-guests "${BED_KMODCOV_KERNEL:-}") ||
        bed_fail "the helper names no guests for BED_KMODCOV_KERNEL='${BED_KMODCOV_KERNEL:-}'"
    mapfile -t GUESTS <<<"$table"
}

# kmodcov_guest ROW: split a row into the caller's locals; `dir` is the guest's directory.
kmodcov_guest() {
    # shellcheck disable=SC2034 # each caller reads the fields it needs
    IFS=$'\t' read -r id hip gip tap port <<<"$1"
    dir=$BED_SYSROOT$HOME_DIR/$id
}

# kmodcov_run_sh: print the boot script of the guest in the caller's locals, for ACCEL.
kmodcov_run_sh() {
    python3 -I "$HELPER" run-sh "$id" "$hip" "$gip" "$tap" "$port" "$ACCEL"
}

# kmodcov_put_images: the guest's kernel and initramfs, each copied only when it differs, under a
# temporary name in the same directory and then renamed: a guest never boots a half-copied image.
kmodcov_put_images() {
    local assets asset src dest
    assets=$(python3 -I "$HELPER" installed-assets "$id")
    for asset in $assets; do
        case $asset in
        initramfs-*) dest=$dir/initramfs ;;
        *) dest=$dir/bzImage ;;
        esac
        # As vagrant, whose cache it is. A file that is not the pinned one fails here. sudo drops the
        # caller's variables, and a dropped refusal of downloads would download, so it is named again,
        # with the directory that takes the cache's place.
        src=$(sudo -u vagrant \
            env ${OTTO_KMODCOV_NO_PULL+"OTTO_KMODCOV_NO_PULL=$OTTO_KMODCOV_NO_PULL"} \
            ${GUEST_SEED:+"OTTO_KMODCOV_GUEST_CACHE=$GUEST_SEED"} \
            python3 "$HELPER" asset "$asset")
        if ! cmp -s "$src" "$dest"; then
            install -m 0644 -o vagrant -g vagrant "$src" "$dest.part"
            mv -f "$dest.part" "$dest"
        fi
    done
}

# kmodcov_write_guest ROW: everything the unit starts the guest from.
kmodcov_write_guest() {
    local id hip gip tap port dir text
    kmodcov_guest "$1"
    install -d -o vagrant -g vagrant "$dir"
    kmodcov_put_images
    bed_put "$HOME_DIR/$id/tap.env" 0644 <<EOF
TAP=$tap
HOP_IP=$hip
EOF
    text=$(kmodcov_run_sh)
    bed_put "$HOME_DIR/$id/run.sh" 0755 <<<"$text"
    chown vagrant:vagrant "$dir/run.sh"
}

# kmodcov_check_guest ROW: the guest is installed, and its boot script is the one this run would
# write. One written for the other accelerator would run on that one, and say nothing.
kmodcov_check_guest() {
    local id hip gip tap port dir text name
    kmodcov_guest "$1"
    for name in bzImage initramfs tap.env run.sh; do
        [ -s "$dir/$name" ] || bed_fail "$dir/$name is missing; run install first"
    done
    text=$(kmodcov_run_sh)
    cmp -s "$dir/run.sh" - <<<"$text" ||
        bed_fail "$dir/run.sh is not the one this checkout writes for BED_ACCEL=$ACCEL: run install with the same BED_ACCEL"
}

# kmodcov_write_tap_helper: the command that adds a guest's TAP when it is absent and (re)states test1's
# address on it. The unit runs it too, so a guest still starts after test1 rebooted and its TAPs are
# gone. A device of that name that is not a tap owned by vagrant is refused, never reused: qemu, which
# runs as vagrant, could not open it.
kmodcov_write_tap_helper() {
    bed_put "$TAP_HELPER" 0755 <<'EOF'
#!/bin/sh
# kmodcov-guest-tap <tap> <test1 address>: the guest's TAP, owned by vagrant.
set -e
if ip link show "$1" >/dev/null 2>&1; then
    # IFF_TAP is 0x0002 in tun_flags; owner is the uid the tap was made for.
    flags=$(cat "/sys/class/net/$1/tun_flags" 2>/dev/null || echo 0)
    owner=$(cat "/sys/class/net/$1/owner" 2>/dev/null || echo -1)
    if [ $((flags & 2)) -eq 0 ] || [ "$owner" != "$(id -u vagrant)" ]; then
        echo "kmodcov-guest-tap: $1 exists but is not a tap device owned by vagrant" >&2
        exit 1
    fi
else
    ip tuntap add dev "$1" mode tap user vagrant
fi
ip addr replace "$2/30" dev "$1"
ip link set "$1" up
EOF
}

# kmodcov_write_template: the unit of every guest. It has no [Install] section, so nothing can enable
# a guest, and it does not restart one: a guest that crashed stays visible as a stopped unit.
kmodcov_write_template() {
    bed_put "$TEMPLATE" 0644 daemon-reload <<'EOF'
[Unit]
Description=kmodcov guest %i under QEMU on test1
After=network.target

[Service]
Type=simple
User=vagrant
RuntimeDirectory=kmodcov-guests
RuntimeDirectoryPreserve=yes
LogsDirectory=kmodcov-guests
EnvironmentFile=/home/vagrant/kmodcov-guests/%i/tap.env
ExecStartPre=+/usr/local/sbin/kmodcov-guest-tap ${TAP} ${HOP_IP}
ExecStart=/home/vagrant/kmodcov-guests/%i/run.sh
Restart=no
EOF
}

role_packages() {
    bed_apt_install python3 qemu-system-x86
}

role_install() {
    local row
    guest_need_bed_host
    kvm_choose
    if [ "${OTTO_KMODCOV_NO_PULL:-}" = 1 ]; then guest_seed_resolve; fi
    bed_apt_install python3
    kmodcov_read_guests
    kvm_access join
    role_packages
    install -d -o vagrant -g vagrant "$BED_SYSROOT$HOME_DIR"
    kmodcov_write_tap_helper
    for row in "${GUESTS[@]}"; do
        kmodcov_write_guest "$row"
    done
    kmodcov_write_template
}

role_start() {
    local row id hip gip tap port dir
    guest_need_bed_host
    kvm_choose
    kvm_access
    kmodcov_read_guests
    [ -f "$BED_SYSROOT$TEMPLATE" ] || bed_fail "$TEMPLATE is missing; run install first"
    for row in "${GUESTS[@]}"; do
        kmodcov_check_guest "$row"
    done
    # shellcheck disable=SC2119 # no unit: this only has systemd read the template again
    bed_up
    for row in "${GUESTS[@]}"; do
        kmodcov_guest "$row"
        "$BED_SYSROOT$TAP_HELPER" "$tap" "$hip"
    done
}

bed_dispatch "$@"
