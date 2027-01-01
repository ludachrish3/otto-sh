#!/bin/bash
# The BusyBox bed guests on test1: five QEMU guests, one per pinned BusyBox milestone, each a tiny
# x86 initramfs whose userland is the pinned artifact. `busybox.sh install|start|packages`, run as
# root, and safe to run again; _lib.sh (provision/) says what the verbs and the rerun rules are.
#
# Each guest has a real NIC: its own TAP on this host, its own /30 out of TEST-NET-2, and telnetd
# on port 23. The TAP is made and removed by the guest's unit, because it needs root and the qemu
# process runs as vagrant. No default route is configured inside a guest, so it reaches its /30
# peer and nothing else. Guests run under TCG, the same on an x86_64 and an arm64 host, unless
# BED_ACCEL=kvm asks for KVM (_kvm.sh), which needs an x86_64 host. The guest kernel is Ubuntu's amd64 generic vmlinuz
# (through foreign-arch apt on an arm64 host), with its e1000.ko decompressed here because BusyBox
# insmod cannot read .ko.zst.
#
# BED_COPIES (boot.sh, from the run file) asks for copies of a guest (scripts/bed/guest_copies.py):
# the builder's table then has a row per copy, and each has its own unit, wrapper and record,
# named by the row's key. The copies of a guest boot one image.
#
# The guest table and the dropbear pin are read from scripts/build_busybox_guest_images.py
# (`--table`, `--dropbear-pin`), and nowhere else; this script restates neither.
#
# On a runner the files this script downloads (the kernel and its modules, dropbear's tarball and the
# libcrypt debs, the BusyBox binaries) come from the guest-files directory instead, and nothing is
# downloaded (_seed.sh says how). `fetch DIR` makes the directory's debs and tarball with the same
# downloads `install` makes; `build_busybox_guest_images.py --fetch DIR` makes its BusyBox binaries.
#
# Whether a guest restarts is decided from what the guest was last started with (_lib.sh): `start`
# hashes the guest's kernel, image, wrapper and unit file, and restarts the guest when that differs
# from the record it left after its last start.
set -euo pipefail
# shellcheck source=../provision/_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/../provision/_lib.sh"
# shellcheck source=_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"
# shellcheck source=_seed.sh
. "$(dirname "${BASH_SOURCE[0]}")/_seed.sh"
# shellcheck source=_kvm.sh
. "$(dirname "${BASH_SOURCE[0]}")/_kvm.sh"

BUILDER=$BED_ROOT/scripts/build_busybox_guest_images.py
GUEST_HOME=/home/vagrant
BED_DIR=$GUEST_HOME/busybox-bed
BED=$BED_SYSROOT$BED_DIR
GUEST_RECORDS=$BED_DIR
APT_SOURCES=/etc/apt/sources.list.d
GUESTS=()
PIN_VERSION=
PIN_SHA256=
PIN_URL=
LISTS_FRESH=

# busybox_read_table: fill GUESTS with the builder's rows. A table that is empty, or has a row
# that is not eight non-empty fields, is refused before anything is written.
busybox_read_table() {
    local table row fields
    table=$(python3 -B "$BUILDER" --table --copies "${BED_COPIES:-}") || bed_fail "the builder cannot print its guest table"
    GUESTS=()
    while IFS= read -r row; do
        [ -n "$row" ] || continue
        IFS=$'\t' read -r -a fields <<<"$row"
        [ "${#fields[@]}" -eq 8 ] || bed_fail "a row of the builder's guest table is not eight fields: $row"
        GUESTS+=("$row")
    done <<<"$table"
    [ "${#GUESTS[@]}" -gt 0 ] || bed_fail "the builder's guest table is empty"
}

# busybox_read_pin: fill PIN_* from the builder. An absent or malformed pin is refused: a download
# with no checksum to hold it to is never made.
busybox_read_pin() {
    local pin
    pin=$(python3 -B "$BUILDER" --dropbear-pin) || bed_fail "the builder cannot print the dropbear pin"
    IFS=$'\t' read -r PIN_VERSION PIN_SHA256 PIN_URL <<<"$pin"
    if [ -z "$PIN_VERSION" ] || [ -z "$PIN_URL" ]; then
        bed_fail "the dropbear pin has no version or no url: '$pin'"
    fi
    [[ $PIN_SHA256 =~ ^[0-9a-f]{64}$ ]] || bed_fail "the dropbear pin has no sha256 checksum: '$pin'"
}

# busybox_guest ROW: split a table row into the caller's locals (`element` is the lab's name for
# the guest and is read by the builder, not here).
busybox_guest() {
    # shellcheck disable=SC2034

    IFS=$'\t' read -r ver element gip hip tap sshd cport key <<<"$1"
    unit=busybox-qemu-$key.service
    wrapper=$GUEST_HOME/run-busybox-qemu-$key.sh
}

# busybox_choose: fill ACCEL from BED_ACCEL (unset: tcg), and with kvm check the device.
busybox_choose() {
    case "${BED_ACCEL:-tcg}" in
    kvm) kvm_use "BED_ACCEL=kvm" ;;
    tcg) ACCEL=tcg ;;
    *) bed_fail "BED_ACCEL is '${BED_ACCEL}'; it is unset (tcg), kvm or tcg" ;;
    esac
}

# busybox_apt_update: refresh the package lists once per run, when something has to be fetched. With
# the guest-files directory nothing is fetched, so no list is needed.
busybox_apt_update() {
    if [ -z "$LISTS_FRESH" ] && [ -z "$GUEST_SEED" ]; then
        apt-get -o DPkg::Lock::Timeout=600 update
        LISTS_FRESH=1
    fi
}

# busybox_arch_sources: the kernel and the dropbear libcrypt debs are amd64 packages. An x86_64 host
# already serves them, and an earlier arm64 setup is undone (an archive pinned to arm64 makes every
# index fetch 404); an arm64 host needs amd64 as a foreign arch, from its own source, with the ports
# source pinned to arm64 first or `apt-get update` 404s chasing amd64 indexes on ports.ubuntu.com.
busybox_arch_sources() {
    local sources=$BED_SYSROOT$APT_SOURCES/ubuntu.sources foreign
    if [ "$(dpkg --print-architecture)" = amd64 ]; then
        if grep -q '^Architectures: arm64$' "$sources"; then
            sed -i '/^Architectures: arm64$/d' "$sources"
        fi
        rm -f "$BED_SYSROOT$APT_SOURCES/amd64-archive.sources"
        return 0
    fi
    if ! grep -q '^Architectures:' "$sources"; then
        sed -i '/^Components:/a Architectures: arm64' "$sources"
    fi
    foreign=$(dpkg --print-foreign-architectures)
    if ! grep -qx amd64 <<<"$foreign"; then
        dpkg --add-architecture amd64
    fi
    bed_put "$APT_SOURCES/amd64-archive.sources" 0644 <<'EOF'
Types: deb
URIs: http://archive.ubuntu.com/ubuntu
Suites: noble noble-updates noble-security
Components: main universe
Architectures: amd64
EOF
}

# busybox_download_kernel_debs: the debs of the amd64 guest kernel and its modules, in the working
# directory, and KVER, the kernel's version. Unpinned: whatever linux-image-virtual names now.
busybox_download_kernel_debs() {
    local deps kdep
    # `[^ :]*`, not `[^ ]*`: apt-cache qualifies every non-native package, so the line reads
    # `Depends: linux-image-6.8.0-51-generic:amd64` on an arm64 host and the qualifier is not
    # part of the version. Kernel package names carry no colon of their own.
    deps=$(apt-cache depends linux-image-virtual:amd64)
    kdep=$(sed -n 's/.*Depends: \(linux-image-[0-9][^ :]*\).*/\1/p' <<<"$deps")
    kdep=${kdep%%$'\n'*}
    KVER=${kdep#linux-image-}
    echo "=== fetching amd64 guest kernel ${KVER} ==="
    apt-get download "linux-image-${KVER}:amd64" "linux-modules-${KVER}:amd64"
}

# busybox_seed_kernel_debs: the same two debs and KVER, taken from the guest-files directory: the
# one kernel image deb in it names the version, and the modules deb must be that version's.
busybox_seed_kernel_debs() {
    local image
    guest_seed_find 'linux-image-*_amd64.deb'
    image=$GUEST_SEED_FOUND
    KVER=${image#linux-image-}
    KVER=${KVER%%_*}
    guest_seed_take "$image" "$image"
    guest_seed_find "linux-modules-${KVER}_*_amd64.deb"
    guest_seed_take "$GUEST_SEED_FOUND" "$GUEST_SEED_FOUND"
}

# busybox_fetch_kernel: the amd64 guest kernel and its e1000 module, each moved into place only
# once whole, so that a cut-off run never leaves a half-written file the next run would trust.
busybox_fetch_kernel() {
    busybox_apt_update
    local workdir
    workdir=$(mktemp -d)
    (
        # Trapped inside the subshell: a failure below aborts under `set -e`, which would skip a
        # trailing rm and strand the tree in /tmp.
        trap 'rm -rf "$workdir"' EXIT
        cd "$workdir"
        if [ -n "$GUEST_SEED" ]; then
            busybox_seed_kernel_debs
        else
            busybox_download_kernel_debs
        fi
        dpkg-deb --fsys-tarfile linux-image-"${KVER}"_*.deb |
            tar -xO ./boot/vmlinuz-"${KVER}" >"$BED/vmlinuz.part"
        dpkg-deb --fsys-tarfile linux-modules-"${KVER}"_*.deb |
            tar -xO ./lib/modules/"${KVER}"/kernel/drivers/net/ethernet/intel/e1000/e1000.ko.zst \
                >e1000.ko.zst
        zstd -d -f e1000.ko.zst -o "$BED/e1000.ko.part"
        # The pair is one publication: both old files go first, so that a run cut off between the
        # two moves leaves one missing and the next run fetches both, never a new kernel with the
        # module of another.
        rm -f "$BED/vmlinuz" "$BED/e1000.ko"
        mv "$BED/vmlinuz.part" "$BED/vmlinuz"
        mv "$BED/e1000.ko.part" "$BED/e1000.ko"
    )
}

# busybox_download_tarball DEST: the pinned dropbear tarball, moved to DEST once whole. Its name
# (the pin's URL's last part) is what the guest-files directory calls it.
busybox_download_tarball() {
    curl -fsSL -o "$1.part" "$PIN_URL"
    mv "$1.part" "$1"
}

# busybox_check_tarball FILE: FILE is the pinned tarball, or it is removed and the run refused.
busybox_check_tarball() {
    if ! echo "$PIN_SHA256  $1" | sha256sum -c - >/dev/null; then
        rm -f "$1"
        bed_fail "the dropbear tarball does not match its pinned checksum; it is removed"
    fi
}

# busybox_download_libcrypt_debs: the libcrypt debs of the amd64 archive, in the working directory.
# glibc dropped crypt(), and no *-amd64-cross package carries libxcrypt, so these debs are unpacked
# into a sysroot. Deliberately unpinned: the archive moves these debs.
busybox_download_libcrypt_debs() {
    apt-get download libcrypt-dev:amd64 libcrypt1:amd64
}

# busybox_seed_libcrypt_debs: the same two debs, taken from the guest-files directory.
busybox_seed_libcrypt_debs() {
    local pattern
    for pattern in 'libcrypt-dev_*_amd64.deb' 'libcrypt1_*_amd64.deb'; do
        guest_seed_find "$pattern"
        guest_seed_take "$GUEST_SEED_FOUND" "$GUEST_SEED_FOUND"
    done
}

# busybox_build_dropbear: the pinned dropbear for the one guest that carries it, from a checksum-held
# tarball. The last release with no elliptic-curve support makes that guest a SHA-1-only sshd, like a
# real 2012-era device. Two builds of one tarball: a native dropbearkey to mint the host key once, and
# a static cross-built x86_64 dropbear for the guest. The host key is kept, never reminted: a key
# that changed on every run would make the guest look like a different device.
busybox_build_dropbear() {
    local tarball=$BED/cache/${PIN_URL##*/} workdir
    # Created here as root, but the builder writes into it as vagrant.
    install -d -o vagrant -g vagrant "$BED/cache"
    if [ ! -f "$tarball" ]; then
        if [ -n "$GUEST_SEED" ]; then
            guest_seed_take "${PIN_URL##*/}" "$tarball.part"
            mv "$tarball.part" "$tarball"
        else
            busybox_download_tarball "$tarball"
        fi
        chown vagrant:vagrant "$tarball"
    fi
    busybox_check_tarball "$tarball"
    busybox_apt_update
    workdir=$(mktemp -d)
    (
        trap 'rm -rf "$workdir"' EXIT
        cd "$workdir"
        if [ -n "$GUEST_SEED" ]; then
            busybox_seed_libcrypt_debs
        else
            busybox_download_libcrypt_debs
        fi
        mkdir sysroot
        for deb in libcrypt*.deb; do dpkg-deb -x "$deb" sysroot; done
        mkdir native cross
        tar xjf "$tarball" -C native --strip-components=1
        tar xjf "$tarball" -C cross --strip-components=1
        # The packaged config.sub and config.guess are copied in because the 2012 tarball's own
        # predate aarch64. --build names the machine through that fresh config.guess; configure
        # cross-compiles either way, because x86_64-pc-linux-gnu differs from x86_64-linux-gnu.
        for d in native cross; do
            cp "$BED_SYSROOT"/usr/share/misc/config.sub "$BED_SYSROOT"/usr/share/misc/config.guess "$d/"
        done
        (cd native && ./configure --disable-zlib && make PROGRAMS=dropbearkey)
        (cd cross && ./configure --build="$(./config.guess)" --host=x86_64-linux-gnu --disable-zlib \
            LDFLAGS="-static -L$workdir/sysroot/usr/lib/x86_64-linux-gnu" &&
            make PROGRAMS=dropbear STATIC=1 && x86_64-linux-gnu-strip dropbear)
        install -m 0755 cross/dropbear "$BED/dropbear.part"
        mv "$BED/dropbear.part" "$BED/dropbear"
        if [ ! -f "$BED/dropbear_rsa_host_key" ]; then
            rm -f "$BED/dropbear_rsa_host_key.part"
            native/dropbearkey -t rsa -f "$BED/dropbear_rsa_host_key.part"
            mv "$BED/dropbear_rsa_host_key.part" "$BED/dropbear_rsa_host_key"
        fi
    )
    chown vagrant:vagrant "$BED/dropbear" "$BED/dropbear_rsa_host_key"
}

# busybox_write_guest ROW: the guest's wrapper and unit, each written only when it differs.
busybox_write_guest() {
    local ver element gip hip tap sshd cport key unit wrapper console_serial="" ssh_note="" console_note=""
    local accel_args="" address=""
    busybox_guest "$1"
    # The image has the first copy's address; a further copy is told its own.
    if [ "$key" != "$ver" ]; then
        address=" otto.guest_ip=$gip"
    fi
    if [ "$ACCEL" = kvm ]; then
        accel_args=$'    -accel kvm \\\n'
    fi
    if [ "$cport" != "-" ]; then
        console_serial="-serial telnet:127.0.0.1:${cport},server,nowait "
        console_note=", console 127.0.0.1:${cport}"
    fi
    if [ "$sshd" = dropbear ]; then
        ssh_note=", ssh ${gip}:22"
    fi

    bed_put "$wrapper" 0755 <<EOF
#!/usr/bin/env bash
# Launch the BusyBox ${key} bed guest on TAP ${tap} (telnet ${gip}:23).
# -no-reboot + panic=-1 turn a guest kernel panic, or any in-guest reboot, into a qemu exit instead
# of an endless in-place reset. That exit carries status 0 (qemu forces a failure status only for
# host errors), so the unit uses Restart=always: Restart=on-failure would leave a panicked guest
# down. A deliberate 'systemctl stop' still sticks, because systemd never restarts a stop it began.
#
# script=no,downscript=no: qemu must not run /etc/qemu-ifup. The unit's ExecStartPre and
# ExecStopPost make and remove the TAP (they need root; qemu runs as vagrant, so the TAP is made
# with 'user vagrant').
#
# -display none -parallel none, rather than -nographic, so that ttyS0 can be put explicitly on
# -serial mon:stdio and stays on the unit's journal, while ttyS1 is free for the one guest with a
# console port, which is bridged to a loopback telnet listener.
set -euo pipefail
exec qemu-system-x86_64 \\
${accel_args}    -m 96 \\
    -display none \\
    -parallel none \\
    -no-reboot \\
    -serial mon:stdio \\
    ${console_serial}\\
    -kernel ${BED_DIR}/vmlinuz \\
    -initrd ${BED_DIR}/initramfs-${ver}.cpio.gz \\
    -append "console=ttyS0 rdinit=/init panic=-1${address}" \\
    -nic tap,model=e1000,script=no,downscript=no,ifname=${tap}
EOF
    chown vagrant:vagrant "$BED_SYSROOT$wrapper"

    bed_put "/etc/systemd/system/$unit" 0644 <<EOF
[Unit]
Description=BusyBox ${key} bed guest under QEMU on ${tap} (telnet ${gip}:23${ssh_note}${console_note})
After=network.target

[Service]
Type=simple
User=vagrant
$(guest_tap_up "$tap" "$hip")
ExecStart=${wrapper}
$(guest_tap_down "$tap")
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
    bed_enable "$unit"
}

# busybox_row KEY: the table row of that key, its last field.
busybox_row() {
    local row
    for row in "${GUESTS[@]}"; do
        if [ "${row##*$'\t'}" = "$1" ]; then
            echo "$row"
            return 0
        fi
    done
    bed_fail "no guest $1 in the builder's table"
}

# The two functions _lib.sh asks of a guest script. A guest is named by its key.
guest_unit_of() {
    # shellcheck disable=SC2034 # the fields busybox_guest fills in; this function reads one
    local ver element gip hip tap sshd cport key unit wrapper
    busybox_guest "$(busybox_row "$1")"
    echo "$unit"
}

guest_files_of() {
    # shellcheck disable=SC2034 # the fields busybox_guest fills in; this function reads two
    local ver element gip hip tap sshd cport key unit wrapper
    busybox_guest "$(busybox_row "$1")"
    printf '%s\n' "$BED/vmlinuz" "$BED/initramfs-$ver.cpio.gz" "$BED_SYSROOT$wrapper" \
        "$BED_SYSROOT/etc/systemd/system/$unit"
}

role_packages() {
    bed_apt_install python3 qemu-system-x86 zstd bzip2 curl \
        build-essential gcc-x86-64-linux-gnu libc6-dev-amd64-cross autotools-dev
}

# fetch DIR: the files `install` downloads besides the BusyBox binaries (the builder's `--fetch`
# makes those), into DIR, by the same functions and held to the same pin. The kernel and the libcrypt
# debs are amd64 packages and an amd64 machine serves them as it is, so it refuses any other.
role_fetch() {
    local dir
    [ "$(dpkg --print-architecture)" = amd64 ] ||
        bed_fail "fetch runs on an amd64 machine: the guest kernel and libcrypt are amd64 debs"
    bed_apt_install python3
    busybox_read_pin
    mkdir -p "$1"
    dir=$(cd "$1" && pwd)
    busybox_apt_update
    busybox_download_tarball "$dir/${PIN_URL##*/}"
    busybox_check_tarball "$dir/${PIN_URL##*/}"
    (
        cd "$dir"
        busybox_download_kernel_debs
        busybox_download_libcrypt_debs
    )
}

role_install() {
    guest_need_bed_host
    guest_seed_resolve
    busybox_choose
    bed_apt_install python3
    busybox_read_table
    busybox_read_pin
    # Every release the images need must have a pin, before anything is changed.
    python3 -B "$BUILDER" --check-pins || bed_fail "a BusyBox release has no pin (tests/_fixtures/busybox_pins.json)"
    kvm_access join
    role_packages
    mkdir -p "$BED"
    busybox_arch_sources
    if [ ! -f "$BED/vmlinuz" ] || [ ! -f "$BED/e1000.ko" ]; then
        busybox_fetch_kernel
    fi
    chown -R vagrant:vagrant "$BED"
    if [ ! -x "$BED/dropbear" ] || [ ! -f "$BED/dropbear_rsa_host_key" ]; then
        busybox_build_dropbear
    fi
    # The images are built (or refreshed) from the pinned artifacts, as vagrant, which owns the cache.
    sudo -u vagrant env OTTO_BUSYBOX_CACHE="$BED/cache" \
        python3 -B "$BUILDER" --dest "$BED" --kernel-module "$BED/e1000.ko" \
        --dropbear "$BED/dropbear" --dropbear-host-key "$BED/dropbear_rsa_host_key" \
        --copies "${BED_COPIES:-}" ${GUEST_SEED:+--seed "$GUEST_SEED"}
    local row
    for row in "${GUESTS[@]}"; do
        busybox_write_guest "$row"
    done
}

role_start() {
    guest_need_bed_host
    busybox_choose
    kvm_access
    local row wrote names=()
    # shellcheck disable=SC2034 # the fields busybox_guest fills in; this function reads two
    local ver element gip hip tap sshd cport key unit wrapper
    busybox_read_table
    for row in "${GUESTS[@]}"; do
        busybox_guest "$row"
        names+=("$key")
        # A wrapper written for the other accelerator would run on it, and say nothing.
        if [ -f "$BED_SYSROOT$wrapper" ]; then
            wrote=tcg
            if grep -qxF "    -accel kvm \\" "$BED_SYSROOT$wrapper"; then wrote=kvm; fi
            [ "$wrote" = "$ACCEL" ] ||
                bed_fail "$wrapper was written for -accel $wrote, and BED_ACCEL asks for $ACCEL: run install with the same BED_ACCEL"
        fi
    done
    guest_start "${names[@]}"
    guest_finish
}

guest_fetch_verb "$@"
bed_dispatch "$@"
