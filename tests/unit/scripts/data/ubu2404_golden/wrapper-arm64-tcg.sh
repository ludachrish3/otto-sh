#!/usr/bin/env bash
# There is no -no-reboot: a kernel reset is the reboot under test, and QEMU
# resets the machine in place. The firmware has no variable store because
# there is nothing to lose: the removable-media path boots the overlay every
# time. Restart=always in the unit still covers a QEMU process that dies.
set -euo pipefail
exec qemu-system-aarch64 -M virt -cpu cortex-a72 -accel tcg,thread=multi -smp 2 -m 1024 -display none -serial file:/home/vagrant/chaos-guest/console.log -monitor unix:/home/vagrant/chaos-guest/monitor.sock,server,nowait -drive if=pflash,format=raw,readonly=on,file=/usr/share/AAVMF/AAVMF_CODE.fd -drive if=virtio,format=qcow2,file=/home/vagrant/chaos-guest/ubu2404.qcow2 -drive if=virtio,format=raw,readonly=on,file=/home/vagrant/chaos-guest/seed.iso -nic user,model=virtio-net-pci,mac=52:54:00:c3:04:00 -nic tap,model=virtio-net-pci,script=no,downscript=no,ifname=ubeth-mgmt,mac=52:54:00:c3:04:01 -nic tap,model=virtio-net-pci,script=no,downscript=no,ifname=ubeth-data,mac=52:54:00:c3:04:02
