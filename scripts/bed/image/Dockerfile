# The images of the lab bed's hosts on a runner: systemd containers that are whichever host the
# run file mounted at /etc/otto-bed/run names (scripts/bed/runner_bed.py). Each host's container
# is made from the target that fits it, and `target_of` there chooses it from the host's roles in
# hosts.json and its guest scripts. Every job that needs them builds them from the checkout
# (`docker build --file scripts/bed/image/Dockerfile --target NAME .`) unless a ready-made one
# is there: `main` publishes them, each under a key that is a hash of this file and of what it
# copies (scripts/bed/ready_images.py), so a ready-made image is always that of the checkout:
#
#   base     what every host has: systemd, the tools, base.sh's packages, the login, the units,
#            boot.sh and the start of systemd without CAP_SYS_MODULE, so that nothing it starts
#            can load a kernel module. It serves no host by itself.
#   host     base and every role's packages: test1 to test3 as they are.
#   busybox  host and the BusyBox guest script's files and packages: test1 when it runs them.
#   modules  busybox and the kernel-module guest script's files and packages (the Ubuntu guest's
#            QEMU, its seed tools and the launcher): test1 and test2 when a view names a module
#            guest. BusyBox is beside it so that test1 can run both. No view that names none
#            builds it.
#   kmodcov  host and the old-kernel guest script's files and packages (Ubuntu's own QEMU): test1
#            when it holds those guests, and no other guest.
#   chaos    base and the Zephyr and reboot guest scripts' files and packages, without the
#            SDK's qemu: test4 in a view that has no Zephyr guest, so no firmware directory.
#            It has no role, so none of a role's packages (the bed reap reads a host with the
#            docker command as a docker host).
#   zephyr   chaos and the SDK's qemu, installed from the firmware job's directory (the build
#            context `firmware`, which `docker build` is given): test4 when it runs the Zephyr
#            guests. The tarball is only mounted while it is read, so no layer keeps it, and
#            nothing is downloaded.
#
# The base is named by its multi-platform index digest (amd64 and arm64: the runner builds
# one, the local bed the other), so the same text gives the same base on both.
FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09 AS base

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

# base.sh's packages (`packages` needs no host and no systemd). The ssh host keys the ssh
# package makes go in this same step, so no layer holds one; each container makes its own at boot
# (ssh-host-keys.conf).
RUN set -e; \
    bash /opt/otto-bed/scripts/bed/provision/base.sh packages; \
    rm -f /etc/ssh/ssh_host_*

# The `vagrant` login, with the password and passwordless sudo the Vagrant box gave it: otto
# authenticates as it, and the scripts ask for it. Ubuntu's own `ubuntu` login holds uid 1000
# and goes, so `vagrant` has it as on the box. The boot unit is enabled, and so is ssh.
#
# Ubuntu's image ships /usr/sbin/policy-rc.d, which keeps a package from starting its service.
# It stays in this stage and goes at the end of each target that is made from it, after that
# target's packages install, where no service should start: a package apt fetches in a running
# container (a script finds one missing) must start its service.
RUN if getent passwd ubuntu >/dev/null; then userdel -r ubuntu; fi \
 && useradd -m -s /bin/bash vagrant \
 && echo 'vagrant ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/vagrant \
 && chmod 0440 /etc/sudoers.d/vagrant \
 && systemctl enable ssh otto-bed.service

STOPSIGNAL SIGRTMIN+3
# systemd starts without CAP_SYS_MODULE, so the kernel refuses a module load by it and by everything
# it starts (a login, a service, a nested container). Not systemd's own CapabilityBoundingSet=: that
# one also takes the capability from the kernel's module loader (kernel.usermodehelper.bset), which
# is the whole machine's, and no module a netem or an ifb device needs would load by itself again.
CMD ["setpriv", "--bounding-set=-sys_module", "--inh-caps=-sys_module", "/sbin/init"]


FROM base AS host

# Every role's packages, by the scripts that name them. The last RUN of every target empties the
# machine id, so that systemd makes one per container at its first boot.
RUN set -e; \
    for script in /opt/otto-bed/scripts/bed/provision/[!_]*.sh; do bash "$script" packages; done; \
    rm -f /etc/ssh/ssh_host_* /usr/sbin/policy-rc.d; \
    : > /etc/machine-id


FROM host AS busybox

# The BusyBox guest script and what it reads from the checkout (the Vagrantfile's `reads` of that
# provisioner): the builder with its pins.
COPY scripts/bed/guests/_lib.sh scripts/bed/guests/_seed.sh scripts/bed/guests/_kvm.sh \
     scripts/bed/guests/busybox.sh /opt/otto-bed/scripts/bed/guests/
COPY scripts/bed/guest_copies.py /opt/otto-bed/scripts/bed/
COPY scripts/build_busybox_guest_images.py /opt/otto-bed/scripts/
COPY tests/_ambient_env.py /opt/otto-bed/tests/_ambient_env.py
COPY tests/_fixtures/busybox.py tests/_fixtures/busybox_pins.json /opt/otto-bed/tests/_fixtures/

# `policy-rc.d` is already gone (host removed it): this script's packages start no service.
RUN set -e; \
    bash /opt/otto-bed/scripts/bed/guests/busybox.sh packages; \
    : > /etc/machine-id


FROM busybox AS modules

# The kernel-module guest script, the library it shares with the reboot guest's script, the
# renderer that says what the guest is, and the launcher that runs it. The image is not in the
# image: it comes from the guest-files directory when the container boots.
COPY scripts/bed/guests/_ubuntu.sh scripts/bed/guests/ubuntu_modules.sh scripts/bed/guests/qemu_guest.py \
     /opt/otto-bed/scripts/bed/guests/
COPY scripts/render_chaos_guest_seed.py /opt/otto-bed/scripts/

# `policy-rc.d` is already gone (host removed it): this script's packages start no service.
RUN set -e; \
    bash /opt/otto-bed/scripts/bed/guests/ubuntu_modules.sh packages; \
    : > /etc/machine-id


FROM host AS kmodcov

# The old-kernel guest script, and the helper it asks what a guest is with the two files that one
# reads: the pins and the guests' build recipe. The guests' images are not in the image.
COPY scripts/bed/guests/_lib.sh scripts/bed/guests/_kvm.sh scripts/bed/guests/_seed.sh \
     scripts/bed/guests/kmodcov.sh \
     /opt/otto-bed/scripts/bed/guests/
COPY scripts/kmodcov_guests/recipe.json /opt/otto-bed/scripts/kmodcov_guests/
COPY tests/_fixtures/kmodcov_guests.py tests/_fixtures/kmodcov_guest_pins.json \
     /opt/otto-bed/tests/_fixtures/

# `policy-rc.d` is already gone (host removed it): this script's packages start no service.
RUN set -e; \
    bash /opt/otto-bed/scripts/bed/guests/kmodcov.sh packages; \
    : > /etc/machine-id


FROM base AS chaos

# The Zephyr and reboot guest scripts and what they read from the checkout: the reboot guest's
# renderer, the Zephyr table, the recipe and the firmware recipe's inputs, which `zephyr.sh
# install` has `zephyr_build.sh verify` hash again.
COPY scripts/bed/guests/_lib.sh scripts/bed/guests/_seed.sh scripts/bed/guests/_ubuntu.sh \
     scripts/bed/guests/_kvm.sh scripts/bed/guests/zephyr.sh scripts/bed/guests/zephyr_build.sh \
     scripts/bed/guests/chaos.sh /opt/otto-bed/scripts/bed/guests/
COPY scripts/bed/zephyr_guests.py scripts/bed/zephyr_guests.json /opt/otto-bed/scripts/bed/
COPY scripts/render_chaos_guest_seed.py /opt/otto-bed/scripts/
COPY tests/firmware/zephyr/ /opt/otto-bed/tests/firmware/zephyr/

# Each guest script's packages, and `xz-utils` and `file` for the qemu that the next stage unpacks
# (the tarball's relocation step calls `file`): they are installed here, while `policy-rc.d` is
# still in place. No role's package is installed here.
RUN set -e; \
    apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends file xz-utils; \
    bash /opt/otto-bed/scripts/bed/guests/zephyr.sh packages; \
    bash /opt/otto-bed/scripts/bed/guests/chaos.sh packages; \
    rm -f /usr/sbin/policy-rc.d; \
    : > /etc/machine-id


FROM chaos AS zephyr

# The SDK's qemu, by the recipe's own verb, from the host tools that `zephyr_build.sh build` left in
# the firmware directory (a build context of `docker build`, named `firmware`). The SDK's version
# and checksum are the table's: the verb holds the file to its pin, and nothing here restates them.
RUN --mount=type=bind,from=firmware,target=/mnt/firmware \
    set -e; \
    bash /opt/otto-bed/scripts/bed/guests/zephyr_build.sh qemu /mnt/firmware; \
    : > /etc/machine-id
