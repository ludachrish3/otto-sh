#!/bin/bash
# What every Unix host of the lab bed is: SSH, telnet and FTP servers, the `vagrant` and `test`
# logins, the `nocred` account, the `test` login's sudo policy and the data-plane address check.
# `base.sh install|start HOST`; the Zephyr VM (test4) runs it too and adds nothing. Per-host
# values (the sudo policy and the data-plane address) come from scripts/bed/hosts.json; see
# _lib.sh for what install and start are and for the rerun rules.
set -euo pipefail
# shellcheck source=_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"

SUDOERS=/etc/sudoers.d/otto-test-password

role_packages() {
    # install SSH and Telnet server, plus socat + python3 for the
    # `otto link` tunnel e2e (tests/e2e/test_link_tunnels_e2e.py): socat is
    # the tunnel data plane (the host-resident ingress/egress bridge otto
    # spawns), and python3 is the e2e harness's UDP listener + datagram-send
    # helper (a test-bed convenience only: never an otto host requirement).
    # openssh-server and sudo are on a VM already; a container image has neither.
    #
    # rsyslog is on a VM already too, and has to be in this same install: without it apt brings
    # inetutils-syslogd with the inetd. That one reads the kernel's log and /dev/log in one loop,
    # and in containers, which share one kernel log with each other and with the runner, a message
    # another reader took first leaves it waiting for the next: /dev/log fills, and every login on
    # the host hangs for good.
    bed_apt_install net-tools telnetd vsftpd socat python3 openssh-server sudo rsyslog
    # What the Vagrant box has and a container image lacks: the timezone and locale data, make and
    # tree (the global provisioner installs them on a VM), and `nc`, which the netcat transfer
    # tests run on every host (the box has it through ubuntu-minimal; a container gets it from
    # this line alone).
    bed_apt_install tzdata locales make tree netcat-openbsd
}

role_install() {
    bed_need_host
    role_packages

    # Uncomment telnet from the inetd config file, then enable inetd
    if grep -q '#<off>#' "$BED_SYSROOT/etc/inetd.conf"; then
        sed -i 's/#<off># *//' "$BED_SYSROOT/etc/inetd.conf"
        bed_mark inetutils-inetd.service
    fi
    bed_enable inetutils-inetd.service

    # Enable FTP write access (needed for uploads) and disable the seccomp
    # sandbox (vsftpd 3.0.5+ on Ubuntu 24.04 blocks writes by default). The
    # package installer starts the service with the unedited default config,
    # and a start alone leaves a running service as it is, so a change marks
    # vsftpd for a restart: without it the conf edits don't take effect and FTP
    # uploads return 550 Permission denied.
    if grep -q '#write_enable=YES' "$BED_SYSROOT/etc/vsftpd.conf"; then
        sed -i 's/#write_enable=YES/write_enable=YES/' "$BED_SYSROOT/etc/vsftpd.conf"
        bed_mark vsftpd
    fi
    bed_append_line /etc/vsftpd.conf seccomp_sandbox 'seccomp_sandbox=NO' vsftpd
    bed_enable vsftpd

    # Set the vagrant user's password to 'vagrant' for SSH/telnet access
    bed_password vagrant vagrant

    # What the Vagrant box and its global provisioner give every test VM, stated here so that a
    # container has the same. Each step looks first, so on a VM that has it none changes anything.
    # Timezone: America/Chicago. /etc/localtime decides it; a VM's /etc/timezone still names the
    # box's own zone, because timedatectl leaves that file alone.
    if [[ $(readlink "$BED_SYSROOT/etc/localtime" || true) != */zoneinfo/America/Chicago ]]; then
        ln -sf /usr/share/zoneinfo/America/Chicago "$BED_SYSROOT/etc/localtime"
    fi
    # Locale: the box's en_US.UTF-8, which a login reads from /etc/default/locale.
    if ! grep -qs '^LANG=en_US.UTF-8' "$BED_SYSROOT/etc/default/locale"; then
        locale-gen en_US.UTF-8
        update-locale LANG=en_US.UTF-8
    fi
    # `python` is python3.
    if [ ! -e "$BED_SYSROOT/usr/bin/python" ] && [ ! -L "$BED_SYSROOT/usr/bin/python" ]; then
        mkdir -p "$BED_SYSROOT/usr/bin"
        ln -s python3 "$BED_SYSROOT/usr/bin/python"
    fi
    # vi editing mode in the `vagrant` login's shells (the product's line editing is tested in it).
    bed_append_line /home/vagrant/.bashrc '^set -o vi' 'set -o vi'
    # The box puts `vagrant` in adm (read the journal) and sudo.
    local group have_groups missing_groups=""
    have_groups=" $(id -nG vagrant) "
    for group in adm sudo; do
        [[ $have_groups == *" $group "* ]] || missing_groups+=",$group"
    done
    if [ -n "$missing_groups" ]; then
        usermod -aG "${missing_groups#,}" vagrant
    fi

    # Create an additional user 'test' for SSH and telnet access.
    id test >/dev/null 2>&1 || useradd -m -s /bin/bash test
    bed_password test Password1

    # The account the lab declares as a key login the server refuses: a real shell and home, and
    # no password, locked again where it is found with one. No key is ever installed for it. It
    # is in no supplementary group and no sudoers file, so a call that runs as it can only have
    # gone through root.
    id nocred >/dev/null 2>&1 || useradd -m -s /bin/bash nocred
    bed_lock_password nocred

    # Password sudo for 'test' on some hosts (`sudo` in hosts.json):
    # 'vagrant' keeps sudo without a password everywhere, because
    # Vagrant itself needs it. Checked by visudo before it is installed,
    # so a bad line can never lock sudo; removed where no policy is set.
    local policy tmp
    policy=$(bed_get "host.$BED_HOST.sudo")
    if [ -z "$policy" ]; then
        rm -f "$BED_SYSROOT$SUDOERS"
    else
        tmp=$(mktemp)
        printf '%s\n' "$policy" >"$tmp"
        chmod 0440 "$tmp"
        visudo -cf "$tmp" || {
            rm -f "$tmp"
            bed_fail "the sudo policy of $BED_HOST is not valid sudoers text"
        }
        bed_put "$SUDOERS" 0440 <"$tmp"
        rm -f "$tmp"
    fi
}

role_start() {
    bed_need_host
    bed_up inetutils-inetd.service vsftpd ssh

    # The data plane is a dedicated second NIC, declared by the Vagrantfile (vagrant writes its
    # netplan) or by the container's network. It used to be stacked onto eth1 alongside the
    # management address, which made the mgmt netdev and the data plane inseparable: `otto link
    # impair` refuses any placement on the netdev carrying the management ip (the self-lockout
    # guard in src/otto/link/placement.py), so the data plane could never be impaired. On its
    # own NIC it can. otto's lab data (tests/_fixtures/lab_data/tech1/lab.jsonnet) declares
    # eth2 = 192.168.1.x to match.
    #
    # Two things happen here. (a) The stacked-address era's netplan drop-in is removed:
    # netplan REPLACES, not merges, per-interface address lists across files, so a stale 60-
    # file would override vagrant's own eth1 entry and put 192.168.1.x on BOTH netdevs after
    # a `vagrant reload --provision`. (b) The run fails LOUDLY if the data-plane NIC did not
    # come up with the declared address: adding a NIC needs a full `vagrant reload` (halt +
    # up), not just re-provisioning a running VM.
    local legacy=$BED_SYSROOT/etc/netplan/60-otto-dataplane.yaml data_if data_ip prefix addrs
    if [ -f "$legacy" ]; then
        rm -f "$legacy"
        netplan apply
    fi
    data_if=$(bed_get bed.data_if)
    data_ip=$(bed_get "host.$BED_HOST.data_ip")
    prefix=$(bed_get bed.data_subnet)
    prefix=${prefix#*/}
    # The output is held in a variable and tested there: a pipe into `grep -q` or `head` makes
    # `ip` die of SIGPIPE at random under pipefail, which reported a missing address that was
    # there.
    addrs=$(ip -o addr show dev "$data_if" 2>/dev/null || true)
    if [[ $addrs != *" $data_ip/$prefix "* ]]; then
        echo "ERROR: $data_if is missing $data_ip/$prefix: the data-plane NIC" >&2
        echo "needs a full 'vagrant reload' (halt + up) to attach, not a bare" >&2
        echo "'vagrant provision'." >&2
        exit 1
    fi
    echo "${addrs%%$'\n'*}"
}

bed_dispatch "$@"
