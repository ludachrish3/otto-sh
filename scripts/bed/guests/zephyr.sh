#!/bin/bash
# The Zephyr bed guests on test4: four x86 guests on their own TAPs (a /30 each, with an SNMP relay
# on the host's address and a TFTP server on the first guest's TAP) and three ARM serial guests,
# each a systemd unit that runs one firmware image under QEMU. Run as root, and safe to run again;
# provision/_lib.sh says what the verbs and the rerun rules are, and _lib.sh (here) decides when a
# guest restarts.
#
#   packages                           the packages the guests need
#   install [GROUP...] [--firmware DIR]
#   start [GROUP...] [--firmware DIR]  all of the parts below, in this order, for the guests of the
#                                      groups (every group when none is named): x86 and arm
#   install-guests / start-guests      the guests' wrappers and units, and the guests
#   install-relays / start-relays      the SNMP relay of each guest that has a relay port
#   install-tftp / start-tftp          the TFTP server, when its guest is among the groups
#
# The guests, ports, addresses and TAPs are read from scripts/bed/zephyr_guests.json through
# scripts/bed/zephyr_guests.py; this script restates none of them. Each Vagrant provisioner of the
# zephyr VM that sets up guests runs one part of it, so that it can still be run alone.
#
# `install` writes files and enables units, and never stops, starts or changes a live guest or its
# TAP; everything that does is in `start`. A guest runs the firmware that scripts/bed/guests/
# zephyr_build.sh built (DIR/<unit>.elf, where DIR is the build's firmware directory below the
# builder's home, or the one --firmware names). A group is installed or started only when
# `zephyr_build.sh verify` accepts it: the one definition of a complete firmware directory. A
# refusal is made before anything is written or touched, and names the group and the file; so is
# every other refusal of a run, for all its parts together (a missing file, a missing qemu). `start`
# takes the firmware directory that `install` took: it refuses a guest whose wrapper boots another,
# or runs another qemu, than the ones it verified and hashes. A guest still down after its restart
# is named on stderr, and the run ends non-zero once every guest has been handled.
#
# The x86 guests run the qemu-system-i386 of the SDK the table pins for them, by its exact path
# below the install root; Zephyr's e1000 driver does not work under the distribution's qemu. Its
# absence is a failure that names the path. The ARM guests run the distribution's qemu-system-arm.
# What a guest is restarted on is its elf, its wrapper and unit, and that qemu.
#
# TAPs: a unit makes its own TAP when it starts and removes it when it stops. `start` deletes only
# the devices the table lists as retired (what an earlier layout made); a TAP a guest is running
# on is never deleted here.
#
# An ARM guest's UART0 is a telnet listener on 127.0.0.1 (the console term tunnels into this host),
# and its second UART, when it has one, a raw TCP listener on its loopback alias: raw because the
# protocol frames are binary and telnet would escape 0xFF. The alias must be a host address, not
# the network or broadcast address of a /30 that a TAP owns: those route to the TAP, which is down
# for these guests, and a connect fails with "Network unreachable".
set -euo pipefail
# shellcheck source=../provision/_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/../provision/_lib.sh"
# shellcheck source=_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"

READER=$BED_ROOT/scripts/bed/zephyr_guests.py
BUILD=$BED_ROOT/scripts/bed/guests/zephyr_build.sh
# The host of the bed these guests run on: the address the SNMP relays listen on is its own.
HOST_KEY=test4
UNIT_DIR=/etc/systemd/system
FIELDS=12
PACKAGES_COMMON=(python3)
# libpixman and libfdt are the libraries the SDK's qemu does not carry.
PACKAGES_GUESTS=(qemu-system-arm libpixman-1-0 libfdt1)
PACKAGES_RELAYS=(socat)
PACKAGES_TFTP=(tftpd-hpa)
VERB=
PARTS=()
FIRMWARE_ARG=
SELECTED=()
INSTALL_ROOT=
FIRMWARE=
ROWS=()
TFTP_UNIT=
TFTP_PORT=
TFTP_ADDRESS=
BIND=
declare -A ROW_OF=()
declare -A QEMU_OF=()
declare -A QEMU_READ_OF=()
declare -A NAMES_OF=()

# zephyr_table ARG...: ask the reader of the table; its own message says what is wrong.
zephyr_table() {
    python3 -B "$READER" "$@"
}

zephyr_usage() {
    echo "usage: $(basename "$0") packages | install|start [GROUP...] [--firmware DIR] |" \
        "install-guests|install-relays|install-tftp|start-guests|start-relays|start-tftp" \
        "[GROUP...] [--firmware DIR]" >&2
    exit 2
}

# zephyr_args VERB ARG...: fill VERB (what bed_dispatch is asked), PARTS (what it is asked of),
# SELECTED (the groups named) and FIRMWARE_ARG.
zephyr_args() {
    local verb=${1:-}
    [ "$#" -eq 0 ] || shift
    FIRMWARE_ARG=
    SELECTED=()
    PARTS=()
    while [ "$#" -gt 0 ]; do
        case $1 in
        --firmware)
            [ "$#" -ge 2 ] || zephyr_usage
            FIRMWARE_ARG=$2
            shift 2
            ;;
        -*) zephyr_usage ;;
        *)
            SELECTED+=("$1")
            shift
            ;;
        esac
    done
    case $verb in
    packages | install | start)
        VERB=$verb
        PARTS=(guests relays tftp)
        ;;
    install-guests | install-relays | install-tftp | start-guests | start-relays | start-tftp)
        VERB=${verb%%-*}
        PARTS=("${verb#*-}")
        ;;
    *) zephyr_usage ;;
    esac
}

# zephyr_load: read the table for the selected groups: INSTALL_ROOT, FIRMWARE, and one row per
# guest in ROWS and ROW_OF (by unit). A row that is not what this script reads is refused before
# anything is written.
zephyr_load() {
    local names rows row fields unit fw
    INSTALL_ROOT=$(zephyr_table get install_root) || exit $?
    if [ "${#SELECTED[@]}" -eq 0 ]; then
        names=$(zephyr_table groups) || exit $?
        mapfile -t SELECTED <<<"$names"
    fi
    rows=$(zephyr_table units "${SELECTED[@]}") || exit $?
    [ -n "$rows" ] || bed_fail "the table has no guest of the groups ${SELECTED[*]}"
    mapfile -t ROWS <<<"$rows"
    ROW_OF=()
    for row in "${ROWS[@]}"; do
        IFS=$'\t' read -r -a fields <<<"$row"
        [ "${#fields[@]}" -eq "$FIELDS" ] || bed_fail "a row of the guest table is not $FIELDS fields: $row"
        unit=${fields[0]}
        case $unit in
        tftp | relay-*) bed_fail "the guest unit $unit has the name of a relay's or the TFTP server's record" ;;
        esac
        ROW_OF[$unit]=$row
    done
    fw=$(zephyr_table get firmware_dir) || exit $?
    # The wrappers write the directory unquoted into a shell command, so a character the shell
    # reads as anything else would boot another path than the one verified.
    FIRMWARE=$(guest_firmware_dir "the firmware directory" "$FIRMWARE_ARG" "$INSTALL_ROOT" "$fw") || exit $?
    GUEST_RECORDS=$INSTALL_ROOT/zephyr-bed
}

# zephyr_guest ROW: split a guest's row into the z_ variables (the unit's own names with them).
zephyr_guest() {
    # shellcheck disable=SC2034 # each field is read by the writer of one kind of guest or another
    IFS=$'\t' read -r z_unit z_group z_version z_board z_tap z_host_ip z_address z_machine z_cport z_pport z_rport z_sdk <<<"$1"
    z_service=zephyr-qemu-$z_unit.service
    z_wrapper=$INSTALL_ROOT/run-zephyr-qemu-$z_unit.sh
}

# zephyr_verify_firmware: refuse a group whose firmware is not a complete build of this checkout,
# by asking the build's own verb, before anything is changed.
zephyr_verify_firmware() {
    local group
    for group in "${SELECTED[@]}"; do
        bash "$BUILD" verify --out "$BED_SYSROOT$FIRMWARE" "$group" ||
            bed_fail "the $group firmware in $FIRMWARE is not a complete build of this checkout"
    done
}

# zephyr_resolve_qemu [early]: the qemu each selected group runs, in QEMU_OF (the path a wrapper
# runs) and QEMU_READ_OF (where this script reads it). A group whose rows name an SDK runs that
# SDK's qemu-system-i386, at its exact path; a group that names none runs the distribution's
# qemu-system-arm. `early` is the check before packages are installed: it settles the pinned ones,
# and leaves the distribution's, which the packages bring, to the call after them.
zephyr_resolve_qemu() {
    local row group sdk path
    QEMU_OF=()
    QEMU_READ_OF=()
    for row in "${ROWS[@]}"; do
        zephyr_guest "$row"
        group=$z_group
        sdk=$z_sdk
        if [ "$sdk" != - ]; then
            path=$INSTALL_ROOT/zephyr-sdk-$sdk/sysroots/$(uname -m)-pokysdk-linux/usr/bin/qemu-system-i386
            [ -x "$BED_SYSROOT$path" ] ||
                bed_fail "the qemu of Zephyr SDK $sdk is not at $path; the $group guests run that one and no other"
            QEMU_OF[$group]=$path
            QEMU_READ_OF[$group]=$BED_SYSROOT$path
        elif [ "$z_tap" != - ]; then
            bed_fail "the $group guests have a TAP and run the SDK's qemu, but the table pins no SDK for them"
        elif [ "${1:-}" != early ]; then
            path=$(command -v qemu-system-arm) || bed_fail "qemu-system-arm is not installed"
            QEMU_OF[$group]=$path
            QEMU_READ_OF[$group]=$path
        fi
    done
}

# zephyr_install_packages PART: the packages one part needs, from fresh lists, the missing ones.
zephyr_install_packages() {
    case $1 in
    guests) bed_apt_install "${PACKAGES_COMMON[@]}" "${PACKAGES_GUESTS[@]}" ;;
    relays) bed_apt_install "${PACKAGES_COMMON[@]}" "${PACKAGES_RELAYS[@]}" ;;
    tftp) bed_apt_install "${PACKAGES_COMMON[@]}" "${PACKAGES_TFTP[@]}" ;;
    esac
}

# zephyr_write_net_guest: the wrapper and unit of a guest with a TAP (an x86 guest).
zephyr_write_net_guest() {
    bed_put "$z_wrapper" 0755 <<EOF
#!/usr/bin/env bash
# Launch the ${z_unit} Zephyr image under QEMU on TAP ${z_tap}. Hand-rolled qemu invocation
# (rather than the build's run target) so that each guest can take its own TAP: the run target
# hard-codes the TAP's name.
#
# The qemu is the SDK's qemu-system-i386, at the path the table pins. The distribution's one has
# an e1000 emulation that Zephyr's driver cannot use: the guest boots, but ARP replies never reach
# the host.
#
# -m 256: the shell and network stack need about 10 MB; the rest is room for the FAT and LittleFS
# partitions, which are RAM-backed and 100 MiB. The machine model differs by Zephyr era: 3.x and 4.x
# use q35 without ACPI, 2.7 uses qemu's default i440FX machine and faults on q35. -cpu with +pae
# is needed: without PAE the guest triple-faults before the kernel runs.
set -euo pipefail
exec ${QEMU_OF[$z_group]} \\
    -m 256 \\
    -cpu qemu32,+nx,+pae \\
    ${z_machine} \\
    -device isa-debug-exit,iobase=0xf4,iosize=0x04 \\
    -no-reboot \\
    -nographic \\
    -chardev stdio,id=con,mux=on \\
    -serial chardev:con \\
    -mon chardev=con,mode=readline \\
    -nic tap,model=e1000,script=no,downscript=no,ifname=${z_tap} \\
    -kernel ${FIRMWARE}/${z_unit}.elf
EOF
    chown vagrant:vagrant "$BED_SYSROOT$z_wrapper"

    bed_put "$UNIT_DIR/$z_service" 0644 <<EOF
[Unit]
Description=Zephyr shell sample (${z_unit}) under QEMU on ${z_tap}
After=network.target

[Service]
Type=simple
User=vagrant
$(guest_tap_up "$z_tap" "$z_host_ip")
ExecStart=${z_wrapper}
$(guest_tap_down "$z_tap")
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
}

# zephyr_write_serial_guest: the wrapper and unit of a guest with no NIC (an ARM guest): its
# console is a telnet listener on loopback, and its second UART, when it has one, a raw TCP one.
zephyr_write_serial_guest() {
    local proto_serial=""
    if [ "$z_pport" != - ]; then
        proto_serial="-serial tcp:${z_address}:${z_pport},server=on,wait=off "
    fi
    bed_put "$z_wrapper" 0755 <<EOF
#!/usr/bin/env bash
# Launch the ${z_unit} instance (zephyr ${z_version}, ${z_board}) under QEMU, bridging UART0
# to a telnet listener on 127.0.0.1:${z_cport}. Serial telnet and no NIC: the mps2 LAN9118
# cannot receive a multi-frame load_hex line, and a serial console needs no networking in the
# guest. A second -serial, raw TCP and binary-safe, bridges uart1 for extension protocols where
# the table gives the guest a protocol port.
set -euo pipefail
exec ${QEMU_OF[$z_group]} \\
    ${z_machine} \\
    -display none \\
    -monitor none \\
    -serial telnet:127.0.0.1:${z_cport},server,nowait \\
    ${proto_serial}\\
    -kernel ${FIRMWARE}/${z_unit}.elf
EOF
    chown vagrant:vagrant "$BED_SYSROOT$z_wrapper"

    bed_put "$UNIT_DIR/$z_service" 0644 <<EOF
[Unit]
Description=Zephyr ${z_version} serial-telnet instance (${z_board}) under QEMU
After=network.target

[Service]
Type=simple
User=vagrant
# Put the listen address of the protocol port on lo.
ExecStartPre=+/bin/sh -c 'ip addr add ${z_address}/32 dev lo 2>/dev/null; true'
ExecStart=${z_wrapper}
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
}

# zephyr_has_part PART: whether this run does that part.
zephyr_has_part() {
    local part
    for part in "${PARTS[@]}"; do
        [ "$part" != "$1" ] || return 0
    done
    return 1
}

# zephyr_install_checks: every refusal of `install`, for all its parts together, before the first
# change. What cannot be checked yet is the distribution's qemu-system-arm, which the packages
# bring: it is checked after them.
zephyr_install_checks() {
    if zephyr_has_part guests; then
        zephyr_verify_firmware
        zephyr_resolve_qemu early
        [ -d "$BED_SYSROOT$INSTALL_ROOT" ] || bed_fail "$INSTALL_ROOT does not exist; the vagrant login is the image's to supply"
    fi
    if zephyr_has_part relays; then
        BIND=$(bed_get "host.$HOST_KEY.mgmt_ip") || bed_fail "the host $HOST_KEY has no management address in hosts.json"
    fi
}

# zephyr_resolve_names: the names (see guest_unit_of) of the selected guests, relays and server,
# once, in NAMES_OF by part (space separated: a unit has no space in its name). Both the checks and
# the starts of a run take them from here.
zephyr_resolve_names() {
    local row
    NAMES_OF=([guests]="" [relays]="" [tftp]="")
    for row in "${ROWS[@]}"; do
        zephyr_guest "$row"
        NAMES_OF[guests]+="$z_unit "
        [ "$z_rport" = - ] || NAMES_OF[relays]+="relay-$z_unit "
    done
    if zephyr_tftp_row; then
        NAMES_OF[tftp]="tftp "
    fi
}

# zephyr_dependent NAME: what a relay (relay-<unit>) or the TFTP server (tftp) is made of, once, for
# every use of it: d_unit (its unit), d_files (the files it is started from that must exist),
# d_units (the unit file and every drop-in that exist: all of what systemd reads of it), d_guest
# (the one guest it must require) and d_group (that guest's group).
zephyr_dependent() {
    local dir file
    case $1 in
    relay-*)
        [ -n "${ROW_OF[${1#relay-}]+x}" ] || bed_fail "no guest ${1#relay-} in the table"
        zephyr_guest "${ROW_OF[${1#relay-}]}"
        d_unit=$(guest_unit_of "$1")
        d_files=("$BED_SYSROOT$UNIT_DIR/$d_unit")
        ;;
    tftp)
        zephyr_tftp_row || bed_fail "the groups ${SELECTED[*]} hold no guest of the TFTP server"
        d_unit=$(guest_unit_of "$1")
        d_files=("$BED_SYSROOT/etc/default/tftpd-hpa" "$BED_SYSROOT$UNIT_DIR/$d_unit.d/override.conf")
        ;;
    *) bed_fail "$1 is not a relay or the server" ;;
    esac
    d_guest=$z_service
    d_group=$z_group
    d_units=()
    dir=$BED_SYSROOT$UNIT_DIR/$d_unit
    for file in "$dir" "$dir".d/*.conf; do
        if [ -f "$file" ]; then
            d_units+=("$file")
        fi
    done
}

# zephyr_required_guests FILE...: the guest units (zephyr-qemu*.service) the files name, sorted, on
# one line. Every name outside a comment and an ordering line (After=, Before=) counts: Requires=
# is what install writes, but Wants=, BindsTo= and others start a guest too, and systemd continues
# a line over comments. So nothing is parsed, and a name that only looks required is refused too.
# This is a check against leftovers (a unit or drop-in an earlier install or a hand left naming
# another guest), not a proof of what systemd will start: it reads the text, so a hand-written
# override that hides a guest's name (a name built by a specifier, or one read from another file)
# is not seen.
zephyr_required_guests() {
    { grep -hvE '^[[:space:]]*([#;]|(After|Before)[[:space:]]*=)' "$@" || true; } |
        { grep -oE 'zephyr-qemu[^[:space:]]*\.service' || true; } |
        sort -u | tr '\n' ' ' | sed 's/ $//'
}

# zephyr_check_requires: the relays and the server are started on the strength of the guests they
# require, so refuse an installed unit whose files (the unit and every drop-in) require any other
# guest than the table's, or more than it, naming the install verb that rewrites it.
zephyr_check_requires() {
    local part name names got
    for part in relays tftp; do
        zephyr_has_part "$part" || continue
        read -r -a names <<<"${NAMES_OF[$part]}"
        for name in "${names[@]}"; do
            zephyr_dependent "$name"
            got=$(zephyr_required_guests "${d_units[@]}")
            [ "$got" = "$d_guest" ] ||
                bed_fail "$d_unit requires '${got:-no guest}', not just $d_guest: run $(basename "$0") install-$part"
        done
    done
}

# zephyr_check_running_guests: the relays and the server require guests, so starting them starts
# a stopped guest from files that nothing here has checked. Refuse that, before any change, unless
# the run starts the guests itself (its own checks cover them).
zephyr_check_running_guests() {
    local part name names down=() groups=() command
    if zephyr_has_part guests; then
        return 0
    fi
    for part in relays tftp; do
        zephyr_has_part "$part" || continue
        read -r -a names <<<"${NAMES_OF[$part]}"
        for name in "${names[@]}"; do
            zephyr_dependent "$name"
            if ! systemctl is-active --quiet "$d_guest"; then
                down+=("$d_guest")
                case " ${groups[*]} " in
                *" $d_group "*) ;;
                *) groups+=("$d_group") ;;
                esac
            fi
        done
    done
    if [ "${#down[@]}" -gt 0 ]; then
        command="$(basename "$0") start-guests ${groups[*]}"
        if [ -n "$FIRMWARE_ARG" ]; then
            command+=" --firmware $FIRMWARE_ARG"
        fi
        bed_fail "${down[*]} is not active: the relays and the server start it, from firmware this run does not check. Run: $command"
    fi
}

# zephyr_check_wrappers: a guest is started from the wrapper `install` wrote, so refuse a wrapper
# that does not boot the firmware directory this run verified, or run the qemu it resolved: they
# were written by an install with other arguments, and the elf files hashed here would not be the
# ones that boot.
zephyr_check_wrappers() {
    local row text kernel
    for row in "${ROWS[@]}"; do
        zephyr_guest "$row"
        text=$(<"$BED_SYSROOT$z_wrapper")
        kernel=${text##*-kernel }
        kernel=${kernel%%$'\n'*}
        [ "$kernel" = "$FIRMWARE/$z_unit.elf" ] ||
            bed_fail "$z_wrapper boots $kernel, not $FIRMWARE/$z_unit.elf: start takes the firmware directory that install took"
        [[ $text == *$'\nexec '"${QEMU_OF[$z_group]}"' '* ]] ||
            bed_fail "$z_wrapper does not run ${QEMU_OF[$z_group]}: run install again"
    done
}

# zephyr_start_checks: every refusal of `start`, for all its parts together, before the first
# change: the firmware, the qemu, every file a guest, relay or the server is started from, and
# the wrappers.
zephyr_start_checks() {
    local part more names=()
    if zephyr_has_part guests; then
        zephyr_verify_firmware
        zephyr_resolve_qemu
    fi
    zephyr_resolve_names
    for part in "${PARTS[@]}"; do
        read -r -a more <<<"${NAMES_OF[$part]}"
        names+=("${more[@]}")
    done
    if [ "${#names[@]}" -gt 0 ]; then
        guest_require "${names[@]}"
    fi
    if zephyr_has_part guests; then
        zephyr_check_wrappers
    fi
    zephyr_check_requires
    zephyr_check_running_guests
}

# zephyr_install_guests: the wrapper and unit of every selected guest, enabled.
zephyr_install_guests() {
    local row
    for row in "${ROWS[@]}"; do
        zephyr_guest "$row"
        if [ "$z_tap" != - ]; then
            zephyr_write_net_guest
        else
            zephyr_write_serial_guest
        fi
        bed_enable "$z_service"
    done
}

# zephyr_install_relays: the unit of each SNMP relay: a UDP relay from this host's own address to
# the guest's agent, over a channel that does not contend with the guest's single shell session.
# The guests sit on TAP-side /30s that only this host reaches; the relay is how the manager on
# the private network does.
zephyr_install_relays() {
    local row
    for row in "${ROWS[@]}"; do
        zephyr_guest "$row"
        [ "$z_rport" != - ] || continue
        bed_put "$UNIT_DIR/zephyr-snmp-relay-$z_unit.service" 0644 <<EOF
[Unit]
Description=SNMP UDP relay for Zephyr ${z_unit} (${BIND}:${z_rport} -> ${z_address}:161)
# The relay only makes sense while the instance is up; pull it along with the
# QEMU unit so a restart of the instance re-establishes the relay's peer.
After=${z_service}
Requires=${z_service}

[Service]
Type=simple
# UDP4-LISTEN,fork spawns a child per client so concurrent pollers don't
# serialize; -T15 reaps idle children. reuseaddr survives quick restarts.
ExecStart=/usr/bin/socat -T15 UDP4-LISTEN:${z_rport},bind=${BIND},fork,reuseaddr UDP4:${z_address}:161
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
        bed_enable "zephyr-snmp-relay-$z_unit.service"
    done
}

# zephyr_tftp_row: fill TFTP_UNIT, TFTP_PORT and TFTP_ADDRESS (the host side of the TFTP guest's
# /30); fail when that guest is not among the selected ones.
zephyr_tftp_row() {
    TFTP_UNIT=$(zephyr_table get tftp.unit) || exit $?
    [ -n "${ROW_OF[$TFTP_UNIT]+x}" ] || return 1
    TFTP_PORT=$(zephyr_table get tftp.port) || exit $?
    zephyr_guest "${ROW_OF[$TFTP_UNIT]}"
    TFTP_ADDRESS=$z_host_ip
}

# zephyr_install_tftp: the TFTP server, bound to the host side of the TFTP guest's TAP only, so
# that the guest reaches it and the private network does not; ordered after that guest's unit so
# that it binds once the TAP exists.
zephyr_install_tftp() {
    zephyr_tftp_row || return 0
    mkdir -p "$BED_SYSROOT/srv/tftp"
    chmod 777 "$BED_SYSROOT/srv/tftp"
    bed_put /etc/default/tftpd-hpa 0644 <<EOF
TFTP_USERNAME="tftp"
TFTP_DIRECTORY="/srv/tftp"
TFTP_ADDRESS="${TFTP_ADDRESS}:${TFTP_PORT}"
TFTP_OPTIONS="--secure --create --permissive"
EOF
    mkdir -p "$BED_SYSROOT$UNIT_DIR/tftpd-hpa.service.d"
    bed_put "$UNIT_DIR/tftpd-hpa.service.d/override.conf" 0644 <<EOF
[Unit]
After=zephyr-qemu-${TFTP_UNIT}.service
Requires=zephyr-qemu-${TFTP_UNIT}.service
EOF
    bed_enable tftpd-hpa
}

# The two functions _lib.sh asks of a guest script. A guest is named by its unit id, an SNMP relay
# by relay- and its guest's, and the TFTP server by tftp.
guest_unit_of() {
    case $1 in
    relay-*) echo "zephyr-snmp-relay-${1#relay-}.service" ;;
    tftp) echo tftpd-hpa.service ;;
    *)
        [ -n "${ROW_OF[$1]+x}" ] || bed_fail "no guest $1 in the table"
        zephyr_guest "${ROW_OF[$1]}"
        echo "$z_service"
        ;;
    esac
}

guest_files_of() {
    local file
    case $1 in
    relay-* | tftp)
        zephyr_dependent "$1"
        printf '%s\n' "${d_files[@]}"
        for file in "${d_units[@]}"; do
            case " ${d_files[*]} " in
            *" $file "*) ;;
            *) echo "$file" ;;
            esac
        done
        ;;
    *)
        [ -n "${ROW_OF[$1]+x}" ] || bed_fail "no guest $1 in the table"
        zephyr_guest "${ROW_OF[$1]}"
        printf '%s\n' "$BED_SYSROOT$FIRMWARE/$z_unit.elf" "$BED_SYSROOT$z_wrapper" \
            "$BED_SYSROOT$UNIT_DIR/$z_service" "${QEMU_READ_OF[$z_group]}"
        ;;
    esac
}

# zephyr_clean_up: what an earlier layout left. Only for a host that runs guests with a TAP: the
# first layout's single unit (stopped, disabled, removed), and the devices the table lists as
# retired. A device that is not listed is never deleted, so a guest that is running keeps its TAP.
zephyr_clean_up() {
    local row taps tap net=
    for row in "${ROWS[@]}"; do
        zephyr_guest "$row"
        [ "$z_tap" = - ] || net=1
    done
    [ -n "$net" ] || return 0
    if [ -e "$BED_SYSROOT$UNIT_DIR/zephyr-qemu.service" ] || [ -e "$BED_SYSROOT$INSTALL_ROOT/run-zephyr-qemu.sh" ]; then
        systemctl stop zephyr-qemu.service 2>/dev/null || true
        systemctl disable zephyr-qemu.service 2>/dev/null || true
        rm -f "$BED_SYSROOT$UNIT_DIR/zephyr-qemu.service" "$BED_SYSROOT$INSTALL_ROOT/run-zephyr-qemu.sh"
        systemctl daemon-reload
    fi
    taps=$(zephyr_table get retired_taps) || exit $?
    while IFS= read -r tap; do
        [ -n "$tap" ] || continue
        if ip link show "$tap" >/dev/null 2>&1; then
            ip link del "$tap"
        fi
    done <<<"$taps"
}

# zephyr_start_guests: clean up, then start each guest that needs it.
zephyr_start_guests() {
    local names
    read -r -a names <<<"${NAMES_OF[guests]}"
    zephyr_clean_up
    guest_start "${names[@]}"
}

# zephyr_start_relays: each relay that is new, changed or stopped.
zephyr_start_relays() {
    local names
    read -r -a names <<<"${NAMES_OF[relays]}"
    if [ "${#names[@]}" -gt 0 ]; then
        guest_start "${names[@]}"
    fi
}

# zephyr_start_tftp: the TFTP server, when it is new, changed or stopped.
zephyr_start_tftp() {
    if [ -n "${NAMES_OF[tftp]}" ]; then
        guest_start tftp
    fi
}

role_packages() {
    bed_apt_install "${PACKAGES_COMMON[@]}" "${PACKAGES_GUESTS[@]}" "${PACKAGES_RELAYS[@]}" \
        "${PACKAGES_TFTP[@]}"
}

role_install() {
    local part
    guest_need_bed_host
    bed_apt_install python3
    zephyr_load
    zephyr_install_checks
    for part in "${PARTS[@]}"; do
        case $part in
        guests | relays) zephyr_install_packages "$part" ;;
        tftp)
            if zephyr_tftp_row; then
                zephyr_install_packages tftp
            fi
            ;;
        esac
    done
    if zephyr_has_part guests; then
        zephyr_resolve_qemu
    fi
    for part in "${PARTS[@]}"; do
        case $part in
        guests) zephyr_install_guests ;;
        relays) zephyr_install_relays ;;
        tftp) zephyr_install_tftp ;;
        esac
    done
}

role_start() {
    local part
    guest_need_bed_host
    zephyr_load
    zephyr_start_checks
    for part in "${PARTS[@]}"; do
        case $part in
        guests) zephyr_start_guests ;;
        relays) zephyr_start_relays ;;
        tftp) zephyr_start_tftp ;;
        esac
    done
    guest_finish
}

zephyr_args "$@"
set -- "$VERB"
bed_dispatch "$@"
