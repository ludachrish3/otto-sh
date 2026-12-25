#!/bin/bash
# The BusyBox bed guests on test1: five QEMU guests, one per pinned BusyBox milestone, each a tiny
# x86 initramfs whose userland is the pinned artifact. `busybox.sh install|start|packages`, run as
# root, and safe to run again; _lib.sh (provision/) says what the verbs and the rerun rules are.
#
# Each guest has a real NIC: its own TAP on this host, its own /30 out of TEST-NET-2, and telnetd
# on port 23. The TAP is made and removed by the guest's unit, because it needs root and the qemu
# process runs as vagrant. No default route is configured inside a guest, so it reaches its /30
# peer and nothing else. Guests run under TCG, so they run the same on an x86_64 and an arm64
# host. The guest kernel is Ubuntu's amd64 generic vmlinuz (through foreign-arch apt on an arm64
# host), with its e1000.ko decompressed here because BusyBox insmod cannot read .ko.zst.
#
# The guest table and the dropbear pin are read from scripts/build_busybox_guest_images.py
# (`--table`, `--dropbear-pin`), and nowhere else; this script restates neither.
#
# Whether a guest restarts is decided from what the guest was last started with, not from a mark
# of what changed: `start` hashes the guest's kernel, image, wrapper and unit file, restarts the
# guest when that differs from the hash it recorded after its last start (or when its unit is not
# running), and records the hash once the unit is active. A run cut off after a file was replaced
# and before the restart therefore leaves the old record behind, and the next run restarts that
# guest; a mark written beside the file would be lost in that gap.
set -euo pipefail
# shellcheck source=../provision/_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/../provision/_lib.sh"

BUILDER=$BED_ROOT/scripts/build_busybox_guest_images.py
GUEST_HOME=/home/vagrant
BED_DIR=$GUEST_HOME/busybox-bed
BED=$BED_SYSROOT$BED_DIR
APT_SOURCES=/etc/apt/sources.list.d
GUESTS=()
PIN_VERSION=
PIN_SHA256=
PIN_URL=
LISTS_FRESH=

# busybox_read_table: fill GUESTS with the builder's rows. A table that is empty, or has a row
# that is not seven non-empty fields, is refused before anything is written.
busybox_read_table() {
    local table row fields
    table=$(python3 -B "$BUILDER" --table) || bed_fail "the builder cannot print its guest table"
    GUESTS=()
    while IFS= read -r row; do
        [ -n "$row" ] || continue
        IFS=$'\t' read -r -a fields <<<"$row"
        [ "${#fields[@]}" -eq 7 ] || bed_fail "a row of the builder's guest table is not seven fields: $row"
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

    IFS=$'\t' read -r ver element gip hip tap sshd cport <<<"$1"
    unit=busybox-qemu-$ver.service
    wrapper=$GUEST_HOME/run-busybox-qemu-$ver.sh
}

# busybox_apt_update: refresh the package lists once per run, when something has to be fetched.
busybox_apt_update() {
    if [ -z "$LISTS_FRESH" ]; then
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
        # `[^ :]*`, not `[^ ]*`: apt-cache qualifies every non-native package, so the line reads
        # `Depends: linux-image-6.8.0-51-generic:amd64` on an arm64 host and the qualifier is not
        # part of the version. Kernel package names carry no colon of their own.
        deps=$(apt-cache depends linux-image-virtual:amd64)
        kdep=$(sed -n 's/.*Depends: \(linux-image-[0-9][^ :]*\).*/\1/p' <<<"$deps")
        kdep=${kdep%%$'\n'*}
        kver=${kdep#linux-image-}
        echo "=== fetching amd64 guest kernel ${kver} ==="
        apt-get download "linux-image-${kver}:amd64" "linux-modules-${kver}:amd64"
        dpkg-deb --fsys-tarfile linux-image-"${kver}"_*.deb |
            tar -xO ./boot/vmlinuz-"${kver}" >"$BED/vmlinuz.part"
        dpkg-deb --fsys-tarfile linux-modules-"${kver}"_*.deb |
            tar -xO ./lib/modules/"${kver}"/kernel/drivers/net/ethernet/intel/e1000/e1000.ko.zst \
                >e1000.ko.zst
        zstd -d -f e1000.ko.zst -o "$BED/e1000.ko.part"
        mv "$BED/vmlinuz.part" "$BED/vmlinuz"
        mv "$BED/e1000.ko.part" "$BED/e1000.ko"
    )
}

# busybox_build_dropbear: the pinned dropbear for the one guest that carries it, from a checksum-held
# tarball. The last release with no elliptic-curve support makes that guest a SHA-1-only sshd, like a
# real 2012-era device. Two builds of one tarball: a native dropbearkey to mint the host key once, and
# a static cross-built x86_64 dropbear for the guest. The host key is kept, never reminted: a key
# that changed on every run would make the guest look like a different device.
busybox_build_dropbear() {
    local tarball=$BED/cache/dropbear-$PIN_VERSION.tar.bz2 workdir
    # Created here as root, but the builder writes into it as vagrant.
    install -d -o vagrant -g vagrant "$BED/cache"
    if [ ! -f "$tarball" ]; then
        curl -fsSL -o "$tarball.part" "$PIN_URL"
        mv "$tarball.part" "$tarball"
        chown vagrant:vagrant "$tarball"
    fi
    if ! echo "$PIN_SHA256  $tarball" | sha256sum -c - >/dev/null; then
        rm -f "$tarball"
        bed_fail "the dropbear tarball does not match its pinned checksum; it is removed"
    fi
    busybox_apt_update
    workdir=$(mktemp -d)
    (
        trap 'rm -rf "$workdir"' EXIT
        cd "$workdir"
        # glibc dropped crypt(), and no *-amd64-cross package carries libxcrypt, so the amd64
        # archive's own debs are unpacked into a sysroot. Deliberately unpinned: the archive moves
        # these debs.
        apt-get download libcrypt-dev:amd64 libcrypt1:amd64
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
    local ver element gip hip tap sshd cport unit wrapper console_serial="" ssh_note="" console_note=""
    busybox_guest "$1"
    if [ "$cport" != "-" ]; then
        console_serial="-serial telnet:127.0.0.1:${cport},server,nowait "
        console_note=", console 127.0.0.1:${cport}"
    fi
    if [ "$sshd" = dropbear ]; then
        ssh_note=", ssh ${gip}:22"
    fi

    bed_put "$wrapper" 0755 <<EOF
#!/usr/bin/env bash
# Launch the BusyBox ${ver} bed guest on TAP ${tap} (telnet ${gip}:23).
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
    -m 96 \\
    -display none \\
    -parallel none \\
    -no-reboot \\
    -serial mon:stdio \\
    ${console_serial}\\
    -kernel ${BED_DIR}/vmlinuz \\
    -initrd ${BED_DIR}/initramfs-${ver}.cpio.gz \\
    -append "console=ttyS0 rdinit=/init panic=-1" \\
    -nic tap,model=e1000,script=no,downscript=no,ifname=${tap}
EOF
    chown vagrant:vagrant "$BED_SYSROOT$wrapper"

    bed_put "/etc/systemd/system/$unit" 0644 <<EOF
[Unit]
Description=BusyBox ${ver} bed guest under QEMU on ${tap} (telnet ${gip}:23${ssh_note}${console_note})
After=network.target

[Service]
Type=simple
User=vagrant
ExecStartPre=+/bin/sh -c 'ip link del ${tap} 2>/dev/null; ip tuntap add ${tap} mode tap user vagrant && ip link set ${tap} up && ip addr add ${hip}/30 dev ${tap}'
ExecStart=${wrapper}
ExecStopPost=+/bin/sh -c 'ip link set ${tap} down 2>/dev/null; ip tuntap del ${tap} mode tap 2>/dev/null; true'
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
    bed_enable "$unit"
}

# busybox_inputs_present VERSION: stop, naming the file, when a file the guest is started from is
# missing: a hash of a missing file would be taken for a changed one and the guest restarted
# without it.
busybox_inputs_present() {
    local ver=$1 element gip hip tap sshd cport unit wrapper file
    busybox_guest "$(busybox_row "$ver")"
    for file in "$BED/vmlinuz" "$BED/initramfs-$ver.cpio.gz" "$BED_SYSROOT$wrapper" \
        "$BED_SYSROOT/etc/systemd/system/$unit"; do
        [ -f "$file" ] || bed_fail "$file is missing; run install first"
    done
}

# busybox_fingerprint VERSION: one hash of every file the guest is started from.
busybox_fingerprint() {
    local ver element gip hip tap sshd cport unit wrapper sum
    busybox_guest "$(busybox_row "$1")"
    sum=$(cat "$BED/vmlinuz" "$BED/initramfs-$1.cpio.gz" "$BED_SYSROOT$wrapper" \
        "$BED_SYSROOT/etc/systemd/system/$unit" | sha256sum)
    echo "${sum%% *}"
}

# busybox_row VERSION: the table row of that version.
busybox_row() {
    local row
    for row in "${GUESTS[@]}"; do
        if [ "${row%%$'\t'*}" = "$1" ]; then
            echo "$row"
            return 0
        fi
    done
    bed_fail "no guest $1 in the builder's table"
}

# busybox_recorded VERSION: the hash the guest was last started with, empty when it never was.
busybox_recorded() {
    cat "$BED/started-$1" 2>/dev/null || true
}

role_packages() {
    bed_apt_install python3 qemu-system-x86 zstd bzip2 curl \
        build-essential gcc-x86-64-linux-gnu libc6-dev-amd64-cross autotools-dev
}

role_install() {
    bed_apt_install python3
    busybox_read_table
    busybox_read_pin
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
        python3 "$BUILDER" --dest "$BED" --kernel-module "$BED/e1000.ko" \
        --dropbear "$BED/dropbear" --dropbear-host-key "$BED/dropbear_rsa_host_key"
    local row
    for row in "${GUESTS[@]}"; do
        busybox_write_guest "$row"
    done
}

role_start() {
    busybox_read_table
    # shellcheck disable=SC2034 # the fields busybox_guest fills in; this function reads some
    local row ver element gip hip tap sshd cport unit wrapper now reload=
    for row in "${GUESTS[@]}"; do
        busybox_guest "$row"
        busybox_inputs_present "$ver"
    done
    for row in "${GUESTS[@]}"; do
        busybox_guest "$row"
        if [ "$(busybox_fingerprint "$ver")" != "$(busybox_recorded "$ver")" ]; then
            # The record is withdrawn before anything is loaded or restarted: from here the guest
            # may run, or systemd may hold, files this record no longer describes, and a revert
            # of the files must not make the hash equal to it again.
            rm -f "$BED/started-$ver"
            reload=1
        elif ! systemctl is-active --quiet "$unit"; then
            # A stopped guest is restarted from a freshly loaded unit: what systemd holds may be
            # older than the file, as after a restart that failed.
            reload=1
        fi
    done
    if [ -n "$reload" ]; then
        systemctl daemon-reload
    fi
    for row in "${GUESTS[@]}"; do
        busybox_guest "$row"
        now=$(busybox_fingerprint "$ver")
        if [ "$now" != "$(busybox_recorded "$ver")" ] || ! systemctl is-active --quiet "$unit"; then
            systemctl restart "$unit"
        fi
        # Recorded only once the unit is up: a guest that did not come up is restarted by the next run.
        if systemctl is-active --quiet "$unit"; then
            bed_put "$BED_DIR/started-$ver" 0644 <<<"$now"
        fi
    done
}

bed_dispatch "$@"
