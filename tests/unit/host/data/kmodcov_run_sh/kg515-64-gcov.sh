#!/bin/sh
# Boot kmodcov guest kg515-64-gcov on TAP kgeth-13 (telnet 203.0.113.158:23, console 127.0.0.1:2472).
echo "=== kmodcov-guest kg515-64-gcov boot $(date -u +%Y-%m-%dT%H:%M:%SZ) ===" >> /var/log/kmodcov-guests/kg515-64-gcov.serial
exec qemu-system-x86_64 \
    -m 512 \
    -smp 2,sockets=2,cores=1,threads=1 \
    -nographic \
    -no-reboot \
    -kernel /home/vagrant/kmodcov-guests/kg515-64-gcov/bzImage \
    -initrd /home/vagrant/kmodcov-guests/kg515-64-gcov/initramfs \
    -append "console=ttyS0 panic=1 otto.ip=203.0.113.158 otto.mask=255.255.255.252 otto.gw=203.0.113.157 otto.host=kg515-64-gcov pci=noacpi page_poison=1 csdlock_debug=1" \
    -netdev tap,id=n0,ifname=kgeth-13,script=no,downscript=no \
    -device e1000,netdev=n0 \
    -chardev socket,id=con0,host=127.0.0.1,port=2472,server=on,wait=off,telnet=on,logfile=/var/log/kmodcov-guests/kg515-64-gcov.serial,logappend=on \
    -serial chardev:con0 \
    -monitor unix:/run/kmodcov-guests/kg515-64-gcov.mon,server,nowait
