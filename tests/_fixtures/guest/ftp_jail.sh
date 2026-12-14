#!/bin/bash
# A second vsftpd on this guest whose logins are chrooted, beside the one on
# port 21, which this script leaves untouched. Each login's ftp root is
# JAIL_ROOT/<login> (root-owned: vsftpd refuses a writable chroot root), and
# WRITABLE inside it is the login's own. Idempotent; run as root. The
# Vagrantfile runs it on test3, and it can be run by hand on a running guest.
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

for login in $LOGINS; do
    if grep -qx "$login" /etc/ftpusers 2>/dev/null; then
        echo "ftp_jail.sh: $login is listed in /etc/ftpusers, so vsftpd refuses it" >&2
        exit 1
    fi
    install -d -o root -g root -m 0755 "$JAIL_ROOT" "$JAIL_ROOT/$login"
    install -d -o "$login" -g "$(id -gn "$login")" -m 0755 "$JAIL_ROOT/$login/$WRITABLE"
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
} >"$CONF"

cat >"$UNIT" <<'UNIT'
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

systemctl daemon-reload
systemctl enable vsftpd-jail
systemctl restart vsftpd-jail
