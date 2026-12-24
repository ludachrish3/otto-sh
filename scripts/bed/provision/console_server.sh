#!/bin/bash
# test1 serves test2's serial console over telnet (see console_host.sh for the null-modem).
# `console_server.sh install|start test1`. The socat unit dials test2's listener; test2 may
# boot after test1 (or be halted), so a failed dial just exits and Restart=always tries again.
# ser2net serves the pty on the `console.port` of hosts.json, bound on every address so both
# console dial modes ("ssh" forwards localhost:4001 from inside test1, "direct" dials
# 10.10.200.11:4001) meet one listener. max-connections 1: a serial line is single-client.
set -euo pipefail
# shellcheck source=_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"

role_packages() {
    # force-conf* (in bed_apt_install): /etc/ser2net.yaml is a dpkg conffile we overwrite.
    bed_apt_install socat ser2net
}

role_install() {
    bed_need_host
    local server console_host host_ip link_port port
    server=$(bed_get console.server)
    [ "$BED_HOST" = "$server" ] || bed_fail "$BED_HOST is not the console server ($server)"
    console_host=$(bed_get console.host)
    host_ip=$(bed_get "host.$console_host.mgmt_ip")
    link_port=$(bed_get console.link_port)
    port=$(bed_get console.port)

    role_packages

    bed_put /etc/systemd/system/console-link.service 0644 daemon-reload console-link.service <<EOF_UNIT
[Unit]
Description=$console_host serial console, far end: pty /dev/ttyV0 dialled to $console_host at $host_ip:$link_port
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
ExecStartPre=-/bin/rm -f /dev/ttyV0
ExecStart=/usr/bin/socat pty,raw,echo=0,link=/dev/ttyV0 tcp:$host_ip:$link_port,keepalive,keepidle=10,keepintvl=5,keepcnt=3
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF_UNIT

    bed_put /etc/ser2net.yaml 0644 ser2net.service <<EOF_YAML
%YAML 1.1
---
connection: &${console_host}_console
    accepter: telnet(rfc2217),tcp,$port
    connector: serialdev,/dev/ttyV0,115200n81,local
    options:
      kickolduser: false
      max-connections: 1
EOF_YAML

    mkdir -p "$BED_SYSROOT/etc/systemd/system/ser2net.service.d"
    bed_put /etc/systemd/system/ser2net.service.d/console-link.conf 0644 daemon-reload ser2net.service <<'EOF_UNIT'
[Unit]
Wants=console-link.service
After=console-link.service
EOF_UNIT

    bed_enable console-link.service ser2net
}

role_start() {
    bed_up console-link.service ser2net.service
}

bed_dispatch "$@"
