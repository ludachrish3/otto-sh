#!/bin/bash
# The reboot guest on test4: one Ubuntu 24.04 cloud image under QEMU, behind its own pair of TAPs,
# that the chaos lane reboots so that no hypervisor VM is ever stranded. `chaos.sh install|start|
# packages`, run as root, and safe to run again; provision/_lib.sh says what the verbs and the rerun
# rules are, and _lib.sh (here) decides when the guest restarts. It runs after zephyr.sh on its host.
#
# What the guest is, and the whole sequence of `install` and `start`, are shared with the kernel
# module guests' script (_ubuntu.sh); this file is what is the reboot guest's alone: the
# accelerator it is asked for, the wrapper it runs, the journal cap and `fetch`. Everything the
# guest IS (its MACs, addresses, TAPs, QEMU command line, firmware, seed, the names of its files)
# is printed by scripts/render_chaos_guest_seed.py, and this script restates none of it. The guest
# is amd64 or arm64 as its host is.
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
# downloads the image into DIR, held to the pin, by the same function `install` downloads with. The
# kernel module guests' script takes the same image from the same directory, and downloads it as
# this script does where there is none; only this script has `fetch`.
#
# The image is the pin or the run refuses (install before it downloads anything, start before it
# changes anything): an overlay with no image, or an image that is not the pin, cannot be told
# from one that is the overlay's own, so neither is replaced or adopted. The way out is the same:
# delete the image and the overlay, and provision again; that makes a new guest.
#
# One rule for the accelerator: the guest runs on TCG, always, unless BED_KVM=1 is set. With
# BED_KVM=1 it runs on KVM or the run fails, naming /dev/kvm, before anything is changed; there is
# no fall back, and nothing about the host decides it. Any other non-empty value is refused. A
# reboot under TCG is slower than the guest's own reboot timeout, so a container must set BED_KVM=1
# (and must give it to both verbs). `start` refuses a wrapper that was written for the other
# accelerator.
set -euo pipefail
# shellcheck source=../provision/_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/../provision/_lib.sh"
# shellcheck source=_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"
# shellcheck source=_seed.sh
. "$(dirname "${BASH_SOURCE[0]}")/_seed.sh"
# shellcheck source=_ubuntu.sh
. "$(dirname "${BASH_SOURCE[0]}")/_ubuntu.sh"

JOURNAL_CONF=/etc/systemd/journald.conf.d/otto-chaos.conf
JOURNAL_MAX=200M

# The hooks of _ubuntu.sh. The reboot guest is the renderer's default, so there is no guest to name.
ubuntu_choose() {
    case "${BED_KVM:-}" in
    "") ACCEL=tcg ;;
    1) ubuntu_use_kvm "BED_KVM=1" ;;
    *) bed_fail "BED_KVM is '${BED_KVM}'; it is unset (TCG) or 1 (KVM)" ;;
    esac
}

# The guest's console writes to the journal: cap it. The journal is restarted by `start`.
ubuntu_host_setup() {
    mkdir -p "$BED_SYSROOT${JOURNAL_CONF%/*}"
    bed_put "$JOURNAL_CONF" 0644 systemd-journald <<EOF
[Journal]
SystemMaxUse=$JOURNAL_MAX
EOF
}

ubuntu_write_files() {
    ubuntu_put "$WRAPPER" 0755 --wrapper "$ARCH" --accel "$ACCEL"
    chown vagrant:vagrant "$BED_SYSROOT$WRAPPER"
    ubuntu_put "/etc/systemd/system/$UNIT" 0644 --unit
}

# chaos_accel_arg TEXT: the argument after `-accel` in a wrapper's text.
chaos_accel_arg() {
    local text=$1
    text=${text#* -accel }
    echo "${text%% *}"
}

# `start` refuses a wrapper that was written for the other accelerator.
ubuntu_check_program() {
    local wrote now
    wrote=$(chaos_accel_arg "$(<"$BED_SYSROOT$WRAPPER")")
    now=$(chaos_accel_arg "$(ubuntu_render --wrapper "$ARCH" --accel "$ACCEL")")
    [ "$wrote" = "$now" ] ||
        bed_fail "$WRAPPER was written for -accel $wrote, and BED_KVM asks for -accel $now: run install with the same BED_KVM"
}

ubuntu_host_start() {
    bed_up systemd-journald
    journalctl --vacuum-size="$JOURNAL_MAX"
}

role_packages() {
    ubuntu_packages
}

# fetch DIR: the pinned image of this machine's architecture, downloaded into DIR.
role_fetch() {
    bed_apt_install python3
    ubuntu_facts
    mkdir -p "$1"
    ubuntu_download_image "$1/$IMAGE_NAME"
    ubuntu_hold_image "$1/$IMAGE_NAME"
}

role_install() {
    ubuntu_install
}

role_start() {
    ubuntu_start
}

guest_fetch_verb "$@"
bed_dispatch "$@"
