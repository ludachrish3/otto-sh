#!/bin/sh
# Boot kmodcov guest kg515-32 on TAP kgeth-14 (telnet 203.0.113.162:23, console 127.0.0.1:2473).
echo "=== kmodcov-guest kg515-32 boot $(date -u +%Y-%m-%dT%H:%M:%SZ) ===" >> /var/log/kmodcov-guests/kg515-32.serial
exec qemu-system-i386 \
    -m 512 \
    -smp 2,sockets=2,cores=1,threads=1 \
    -nographic \
    -no-reboot \
    -kernel /home/vagrant/kmodcov-guests/kg515-32/bzImage \
    -initrd /home/vagrant/kmodcov-guests/kg515-32/initramfs \
    -append "console=ttyS0 panic=1 otto.ip=203.0.113.162 otto.mask=255.255.255.252 otto.gw=203.0.113.161 otto.host=kg515-32 pci=noacpi page_poison=1" \
    -netdev tap,id=n0,ifname=kgeth-14,script=no,downscript=no \
    -device e1000,netdev=n0 \
    -chardev socket,id=con0,host=127.0.0.1,port=2473,server=on,wait=off,telnet=on,logfile=/var/log/kmodcov-guests/kg515-32.serial,logappend=on \
    -serial chardev:con0 \
    -monitor unix:/run/kmodcov-guests/kg515-32.mon,server,nowait
