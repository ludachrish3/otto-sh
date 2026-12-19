#!/bin/sh
# Boot kmodcov guest kg515-32-gcov on TAP kgeth-15 (telnet 203.0.113.166:23, console 127.0.0.1:2474).
echo "=== kmodcov-guest kg515-32-gcov boot $(date -u +%Y-%m-%dT%H:%M:%SZ) ===" >> /var/log/kmodcov-guests/kg515-32-gcov.serial
exec qemu-system-i386 \
    -m 512 \
    -smp 2,sockets=2,cores=1,threads=1 \
    -nographic \
    -no-reboot \
    -kernel /home/vagrant/kmodcov-guests/kg515-32-gcov/bzImage \
    -initrd /home/vagrant/kmodcov-guests/kg515-32-gcov/initramfs \
    -append "console=ttyS0 panic=1 otto.ip=203.0.113.166 otto.mask=255.255.255.252 otto.gw=203.0.113.165 otto.host=kg515-32-gcov pci=noacpi page_poison=1" \
    -netdev tap,id=n0,ifname=kgeth-15,script=no,downscript=no \
    -device e1000,netdev=n0 \
    -chardev socket,id=con0,host=127.0.0.1,port=2474,server=on,wait=off,telnet=on,logfile=/var/log/kmodcov-guests/kg515-32-gcov.serial,logappend=on \
    -serial chardev:con0 \
    -monitor unix:/run/kmodcov-guests/kg515-32-gcov.mon,server,nowait
