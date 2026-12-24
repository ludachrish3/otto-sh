#!/bin/bash
# A second vsftpd on this guest whose logins are chrooted, beside the one on
# port 21, which this script leaves untouched. Each login's ftp root is
# JAIL_ROOT/<login> (root-owned: vsftpd refuses a writable chroot root), and
# WRITABLE inside it is the login's own. Run as root; `install`, `start`, or
# neither, which does both. A run that changes nothing writes no file and
# restarts no unit (scripts/bed/provision/_lib.sh says how). The ftp_jail role
# of scripts/bed/provision/ runs it on test3. It sources that library, so by hand it
# needs the checkout's scripts/bed/ beside it (the tests/ and scripts/ trees as they
# are in the checkout), not the file alone.
#
# The three assignments below are the only place these values are stated:
# tests/_fixtures/ftp_jail.py reads them off this text.
set -eu

PORT=2121
JAIL_ROOT=/srv/otto-ftp-jail
WRITABLE=w

LOGINS="vagrant test"
CONF=/etc/vsftpd-jail.conf
UNIT=/etc/systemd/system/vsftpd-jail.service

# shellcheck source=../../../scripts/bed/provision/_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/../../../scripts/bed/provision/_lib.sh"

install_jail() {
    local login
    for login in $LOGINS; do
        if grep -qx "$login" "$BED_SYSROOT/etc/ftpusers" 2>/dev/null; then
            echo "ftp_jail.sh: $login is listed in /etc/ftpusers, so vsftpd refuses it" >&2
            exit 1
        fi
        install -d -o root -g root -m 0755 "$BED_SYSROOT$JAIL_ROOT" "$BED_SYSROOT$JAIL_ROOT/$login"
        install -d -o "$login" -g "$(id -gn "$login")" -m 0755 "$BED_SYSROOT$JAIL_ROOT/$login/$WRITABLE"
    done

    {
        cat <<'CONF'
listen=YES
listen_ipv6=NO
background=NO
anonymous_enable=NO
local_enable=YES
write_enable=YES
chroot_local_user=YES
user_sub_token=$USER
seccomp_sandbox=NO
pam_service_name=vsftpd
secure_chroot_dir=/run/vsftpd-jail/empty
CONF
        printf 'listen_port=%s\n' "$PORT"
        # shellcheck disable=SC2016 # $USER is vsftpd's token, not the shell's
        printf 'local_root=%s/$USER\n' "$JAIL_ROOT"
    } | bed_put "$CONF" 0644 vsftpd-jail.service

    bed_put "$UNIT" 0644 daemon-reload vsftpd-jail.service <<'UNIT'
[Unit]
Description=vsftpd with chrooted logins, for the conformance bed
After=network.target

[Service]
Type=simple
ExecStartPre=/bin/mkdir -p -m 0755 /run/vsftpd-jail/empty
ExecStart=/usr/sbin/vsftpd /etc/vsftpd-jail.conf
Restart=on-failure

[Install]
WantedBy=multi-user.target
UNIT

    bed_enable vsftpd-jail
}

start_jail() {
    bed_up vsftpd-jail.service
}

case "${1:-all}" in
install) install_jail ;;
start) start_jail ;;
all)
    install_jail
    start_jail
    ;;
*)
    echo "usage: ftp_jail.sh [install|start]" >&2
    exit 2
    ;;
esac
