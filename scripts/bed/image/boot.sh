#!/bin/bash
# What a container of the bed image does at boot: be the host the run file names, and start the
# guests that host runs. The unit otto-bed.service runs it once; the unit is `active` when every
# role and guest script is done, `activating` while one runs and `failed` when one did not, and
# the journal names each step as it starts (`otto-bed: <role> <install|start>`), so a wait that
# ends names the step it stopped at.
#
# The run file is /etc/otto-bed/run, which scripts/bed/runner_bed.py mounts. Its first line is the
# host's id (test1 to test4, a row of hosts.json) and then the guest scripts of scripts/bed/guests/
# the host runs, in order. An optional second line, `accel=kvm|tcg`, is the accelerator the runner
# asks of the guests, and is exported as BED_ACCEL. An optional line after it,
# `copies=<element=N>`, asks for copies of a guest and is exported as BED_COPIES
# (scripts/bed/guest_copies.py). An optional `kmodcov_kernel=<id>` names the one kernel whose guests
# kmodcov.sh installs, and is exported as BED_KMODCOV_KERNEL. An optional `kmodcov_no_pull=1` after it
# says that kmodcov.sh's files are mounted here, and is exported as OTTO_KMODCOV_NO_PULL. The hostname
# is no key: test4's is `zephyr`.
# The runner works the lines out from the lab file; the image has no otto.
#
# The image (a target of the Dockerfile here, chosen by what the host runs) carries the packages
# of the host's roles and guest scripts: the build ran `<script> packages`. So `install` fetches
# no package. It writes the host's files, enables its units and takes what a guest boots from (the
# BusyBox kernel, the Ubuntu guests' image) from the guest-files directory, which must be mounted
# (only kmodcov.sh may download here, its guests' images, and not with kmodcov_no_pull=1). Then
# `start` brings them up, or, for guests that are started on demand, checks that they are there: base
# first, then the roles of hosts.json in its order, and last the guest scripts of the line, as the
# Vagrantfile runs them on a VM.
set -euo pipefail

bed=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
hosts=$bed/scripts/bed/hosts.py
run_file=${BED_SYSROOT:-}/etc/otto-bed/run

[ -r "$run_file" ] || {
    echo "otto-bed: the run file $run_file is missing" >&2
    exit 1
}
read -r key guests <"$run_file" || [ -n "$key" ]
accel_line=
copies_line=
kernel_line=
no_pull_line=
line=
# The lines after the first are each optional, and are told apart by their names: accel=kvm|tcg, the
# accelerator the runner asks of the guests, copies=<element=N>, kmodcov_kernel=<id> and
# kmodcov_no_pull=1. A run file without one exports nothing for it, and a guest script then takes its
# own.
{
    read -r _ || true
    while read -r line || [ -n "$line" ]; do
        case $line in
        accel=*) accel_line=$line ;;
        copies=*) copies_line=$line ;;
        kmodcov_kernel=*) kernel_line=$line ;;
        kmodcov_no_pull=*) no_pull_line=$line ;;
        esac
    done
} <"$run_file"
roles=$(python3 "$hosts" get "host.$key.roles")

for role in base $roles; do
    for verb in install start; do
        echo "otto-bed: $role $verb"
        bash "$bed/scripts/bed/provision/$role.sh" "$verb" "$key"
    done
done

# The reboot guest needs KVM (a reboot under TCG is slower than its own limit): a container asks
# for it, and chaos.sh joins the device's group or fails naming /dev/kvm. The other scripts
# ignore it.
export BED_KVM=1
# The host's key in hosts.json: the guest scripts that serve one guest per host find theirs by it
# (ubuntu_modules.sh asks the renderer which guest runs on this hop). The hostname is no key:
# test4's is `zephyr`.
export BED_KEY=$key
case $accel_line in
accel=*) export BED_ACCEL=${accel_line#accel=} ;;
esac
case $copies_line in
copies=*) export BED_COPIES=${copies_line#copies=} ;;
esac
case $kernel_line in
kmodcov_kernel=*) export BED_KMODCOV_KERNEL=${kernel_line#kmodcov_kernel=} ;;
esac
case $no_pull_line in
kmodcov_no_pull=*) export OTTO_KMODCOV_NO_PULL=${no_pull_line#kmodcov_no_pull=} ;;
esac
# systemd gives a system service no HOME, which a login on a VM always has.
export HOME=${HOME:-/root}
for script in $guests; do
    for verb in install start; do
        echo "otto-bed: $script $verb"
        bash "$bed/scripts/bed/guests/$script.sh" "$verb"
    done
done
echo "otto-bed: $key done"
