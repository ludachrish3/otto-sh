# One image for the lab bed's Unix hosts test1, test2 and test3 on a runner: a systemd
# container that is whichever of them its hostname says. It is built from the checkout by
# every job that needs it (`docker build --file scripts/bed/image/Dockerfile .`, in
# scripts/bed/runner_bed.py) and published nowhere, so it is always the image of that checkout.
#
# The base is named by its multi-platform index digest (amd64 and arm64: the runner builds
# one, the local bed the other), so the same text gives the same base on both.
FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09

# Nothing here sets net.ipv4.ip_forward: a container starts with forwarding off, so that
# Docker, which turns it on when its daemon starts, sets its own FORWARD policy.
#
# What the Vagrant box has and base.sh does not give: systemd as PID 1, the tools the scripts
# and tests call (ip, iptables, kmod, ping, curl). What every test host has, VM or container (timezone,
# locale, `python`, make, tree, netcat, shell mode, groups), is base.sh's.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      systemd systemd-sysv dbus dbus-user-session libpam-systemd \
      iproute2 iptables iputils-ping kmod ca-certificates procps curl

COPY scripts/bed/hosts.json scripts/bed/hosts.py /opt/otto-bed/scripts/bed/
COPY scripts/bed/provision/ /opt/otto-bed/scripts/bed/provision/
COPY tests/_fixtures/guest/ftp_jail.sh /opt/otto-bed/tests/_fixtures/guest/ftp_jail.sh
COPY scripts/bed/image/boot.sh /opt/otto-bed/scripts/bed/image/boot.sh
COPY scripts/bed/image/otto-bed.service /etc/systemd/system/otto-bed.service
COPY scripts/bed/image/ssh-host-keys.conf /etc/systemd/system/ssh.service.d/host-keys.conf

# Every role's packages, by the scripts that name them (`packages` needs no host and no
# systemd). The ssh host keys the ssh package makes go in this same step, so no layer holds
# one; each container makes its own at boot (ssh-host-keys.conf).
RUN set -e; \
    for script in /opt/otto-bed/scripts/bed/provision/[!_]*.sh; do bash "$script" packages; done; \
    rm -f /etc/ssh/ssh_host_*

# The `vagrant` login, with the password and passwordless sudo the Vagrant box gave it: otto
# authenticates as it, and the scripts ask for it. Ubuntu's own `ubuntu` login holds uid 1000
# and goes, so `vagrant` has it as on the box. The boot unit is enabled, and so is ssh. The
# machine id is emptied, so that systemd makes one per container at its first boot.
#
# Ubuntu's image ships /usr/sbin/policy-rc.d, which keeps a package from starting its
# service. It stays while the packages above install, where no service should start, and goes
# last: a package apt fetches in a running container (a script finds one missing) must start
# its service.
RUN if getent passwd ubuntu >/dev/null; then userdel -r ubuntu; fi \
 && useradd -m -s /bin/bash vagrant \
 && echo 'vagrant ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/vagrant \
 && chmod 0440 /etc/sudoers.d/vagrant \
 && systemctl enable ssh otto-bed.service \
 && : > /etc/machine-id \
 && rm -f /usr/sbin/policy-rc.d

STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
