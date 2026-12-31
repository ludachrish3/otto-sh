#!/bin/bash
# The kernel-module guest of one host: an Ubuntu 24.04 cloud image under QEMU, behind its own TAP,
# that the module tests load modules into instead of loading them on the host. `ubuntu_modules.sh
# install|start|packages`, run as root, and safe to run again; provision/_lib.sh says what the verbs
# and the rerun rules are, and _lib.sh (here) decides when the guest restarts.
#
# A bed host runs exactly one module guest, and the table in scripts/render_chaos_guest_seed.py
# says which: the guest on a hop. The hop is the host's key in scripts/bed/hosts.json, which is the
# first word of the run file that scripts/bed/image/boot.sh reads, and boot.sh exports it as
# BED_KEY. The machine's hostname is no key: test4's is `zephyr`.
#
# This is the same guest as the reboot guest's (chaos.sh), and its script is the same sequence:
# _ubuntu.sh holds it, from the refusals to the reseed and the restart, and the renderer holds
# everything the guest IS. What is this script's own:
#
#   - the accelerator is the table's unless BED_ACCEL names one (kvm or tcg; anything else fails the
#     run naming it). A module guest runs on KVM, and a host without a usable /dev/kvm fails the
#     run naming it: emulation is only taken when it is asked for, never as a fall back.
#     BED_KVM, which picks the reboot guest's, is not read.
#   - BED_ON_DEMAND=1 installs the guest without enabling it (and disables one that was), and
#     makes `start` prepare everything a start needs without starting it: the guest is then
#     started by whatever wants it. Unset, the unit is enabled and started with the bed.
#   - its disk is new at each start: the unit's prepare step makes the overlay, so this script
#     makes none. Its ssh host key is made once, by `install`, and is in the seed.
#   - the unit runs the launcher (scripts/bed/guests/qemu_guest.py) in the foreground, once per
#     start, with the machine arguments the renderer prints. There is no wrapper script: the
#     launcher's installed copy is the program the unit runs, so a changed launcher restarts the
#     guest like a changed unit does. The launcher makes the guest's TAP, writes a fresh console
#     log for each start (the old one stays as console.log.N) and removes what a killed run left.
#   - the unit does not restart itself (the renderer says why), and there is no journal cap, since
#     the console goes to its own file.
#
# It has no `fetch`: the image is the reboot guest's. On a runner it is taken from the guest-files
# directory that chaos.sh fills (_seed.sh says how a container finds it; a host that runs this
# script and no other that downloads files is given that directory by runner_bed), and on a VM
# without the directory `install` downloads it, as chaos.sh does, with the same function.
set -euo pipefail
# shellcheck source=../provision/_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/../provision/_lib.sh"
# shellcheck source=_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"
# shellcheck source=_seed.sh
. "$(dirname "${BASH_SOURCE[0]}")/_seed.sh"
# shellcheck source=_ubuntu.sh
. "$(dirname "${BASH_SOURCE[0]}")/_ubuntu.sh"

LAUNCHER=$BED_ROOT/scripts/bed/guests/qemu_guest.py

# The hooks of _ubuntu.sh. python3 is there before this script runs: boot.sh reads hosts.json with it.
ubuntu_choose() {
    local element accel
    [ -n "${BED_KEY:-}" ] ||
        bed_fail "BED_KEY is not set: this script runs from the bed's boot script, which names the host"
    command -v python3 >/dev/null || bed_fail "python3 is missing: the renderer needs it"
    # --launched: the reboot guest, which chaos.sh serves, is never this script's.
    element=$(python3 -B "$RENDERER" --guest-on "$BED_KEY" --launched) ||
        bed_fail "no module guest runs on the host '$BED_KEY'"
    UBUNTU_GUEST_ARGS=(--guest "$element")
    case "${BED_ON_DEMAND:-}" in
    "") ON_DEMAND= ;;
    1) ON_DEMAND=1 ;;
    *) bed_fail "BED_ON_DEMAND is '${BED_ON_DEMAND}'; it is unset or 1" ;;
    esac
    accel=${BED_ACCEL:-$(ubuntu_render --own-accel)}
    case $accel in
    kvm) ubuntu_use_kvm "$element runs on KVM" ;;
    tcg) ACCEL=tcg ;;
    *) bed_fail "the accelerator of $element is '$accel' (BED_ACCEL, or the renderer's), not kvm or tcg" ;;
    esac
}

# `start` refuses a unit that has no prepare step: one written before the guests had a new disk at
# each start would boot on the overlay of the last run.
ubuntu_check_program() {
    grep -q '^ExecStartPre=' "$BED_SYSROOT/etc/systemd/system/$UNIT" ||
        bed_fail "$UNIT has no ExecStartPre= (the step that makes the guest's disk): run install first"
}

ubuntu_write_files() {
    [ -f "$LAUNCHER" ] || bed_fail "$LAUNCHER is missing"
    bed_put "$WRAPPER" 0755 <"$LAUNCHER"
    ubuntu_put "/etc/systemd/system/$UNIT" 0644 --unit --arch "$ARCH" --accel "$ACCEL"
}

role_packages() {
    ubuntu_packages
}

role_install() {
    ubuntu_install
}

role_start() {
    ubuntu_start
}

bed_dispatch "$@"
