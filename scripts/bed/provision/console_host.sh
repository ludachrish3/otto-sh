#!/bin/bash
# test2's serial console, as a virtual null-modem built inside the guests: the console HOST
# end. `console_host.sh install|start test2`; console_server.sh is the other end.
# On an arm64 host VirtualBox exposes no UART to the aarch64 guests (its UART is an x86 16550A
# at I/O 0x3f8, and the guests have no ISA bus), so the "cable" is socat over the lab network,
# and the lab is built the same way on an x86_64 host so it has one shape: test2 (the console
# HOST) holds a pty at /dev/ttyV0 with a getty on it and listens for its far end on its lab
# address, port link_port of the `console` table of hosts.json; test1 (the console SERVER)
# dials that listener, holds its own /dev/ttyV0, and serves it with ser2net on port 4001.
# otto sees exactly what a real UART behind a console server looks like: the lab data says
# `console_options: {"server": "test1", "port": 4001}`.
#
# The listener binds the lab address only, never the NAT or data-plane NICs. No `fork`: a
# serial line has one peer. (With `fork` the pty is opened once in the parent and each
# connection's child unlinks /dev/ttyV0 on exit, so the next getty respawn waits for a link
# that never comes back.) Without it socat exits when test1 disconnects, its unit restarts and
# makes a new pty and link, and the getty follows. A logged-in console session dies with the
# link; that is acceptable here.
#
# Both TCP ends carry keepalives. An idle console sends nothing, so a hard-stopped peer (an
# aborted VM, `vagrant halt -f`) never produces a RST: the surviving socat would hold a dead
# socket forever and the console would go silent. With keepidle=10/keepintvl=5/keepcnt=3 the
# peer is declared dead ~25 s into the silence, socat exits, and its unit's restart recovers.
#
# The getty is a full instance unit, not the serial-getty@ template: the template BindsTo
# dev-%i.device, and a socat pty link is no udev device, so dev-ttyV0.device would never
# appear and the getty would never start. It survives socat restarts by a Restart= policy
# rather than BindsTo: a socat restart replaces the pty, agetty exits on the hangup, and
# Restart=always brings it back once ExecStartPre sees the new link. (BindsTo would stop the
# getty with socat, and nothing would restart it after socat's own automatic restart.)
set -euo pipefail
# shellcheck source=_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"

role_packages() {
    bed_apt_install socat
}

role_install() {
    bed_need_host
    local console_host server host_ip link_port
    console_host=$(bed_get console.host)
    [ "$BED_HOST" = "$console_host" ] || bed_fail "$BED_HOST is not the console host ($console_host)"
    server=$(bed_get console.server)
    host_ip=$(bed_get "host.$BED_HOST.mgmt_ip")
    link_port=$(bed_get console.link_port)

    role_packages

    bed_put /etc/systemd/system/console-link.service 0644 daemon-reload console-link.service <<EOF_UNIT
[Unit]
Description=$BED_HOST serial console: pty /dev/ttyV0 listening for $server on $host_ip:$link_port
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
ExecStartPre=-/bin/rm -f /dev/ttyV0
ExecStart=/usr/bin/socat -d -d pty,raw,echo=0,link=/dev/ttyV0 tcp-listen:$link_port,bind=$host_ip,reuseaddr,keepalive,keepidle=10,keepintvl=5,keepcnt=3
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF_UNIT

    bed_put /etc/systemd/system/serial-getty@ttyV0.service 0644 daemon-reload serial-getty@ttyV0.service <<'EOF_UNIT'
[Unit]
Description=Serial getty on the socat console pty /dev/ttyV0
Wants=console-link.service
After=console-link.service
After=systemd-user-sessions.service
Before=getty.target
Conflicts=rescue.service
Before=rescue.service
StartLimitIntervalSec=0

[Service]
ExecStartPre=/usr/bin/timeout 10 /bin/sh -c 'until [ -e /dev/ttyV0 ]; do sleep 0.2; done'
ExecStart=-/sbin/agetty -L 115200 ttyV0 vt220
Type=idle
Restart=always
RestartSec=1
UtmpIdentifier=ttyV0
KillMode=process
IgnoreSIGPIPE=no
SendSIGHUP=yes

[Install]
WantedBy=multi-user.target
EOF_UNIT

    bed_enable console-link.service serial-getty@ttyV0.service
}

role_start() {
    bed_up console-link.service serial-getty@ttyV0.service
}

bed_dispatch "$@"
