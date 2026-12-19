#!/bin/sh
# Boot kmodcov guest kg617-64 on TAP kgeth-16 (telnet 203.0.113.170:23, console 127.0.0.1:2475).
echo "=== kmodcov-guest kg617-64 boot $(date -u +%Y-%m-%dT%H:%M:%SZ) ===" >> /var/log/kmodcov-guests/kg617-64.serial
exec qemu-system-x86_64 \
    -m 512 \
    -smp 2,sockets=2,cores=1,threads=1 \
    -nographic \
    -no-reboot \
    -kernel /home/vagrant/kmodcov-guests/kg617-64/bzImage \
    -initrd /home/vagrant/kmodcov-guests/kg617-64/initramfs \
    -append "console=ttyS0 panic=1 otto.ip=203.0.113.170 otto.mask=255.255.255.252 otto.gw=203.0.113.169 otto.host=kg617-64 pci=noacpi page_poison=1" \
    -netdev tap,id=n0,ifname=kgeth-16,script=no,downscript=no \
    -device e1000,netdev=n0 \
    -chardev socket,id=con0,host=127.0.0.1,port=2475,server=on,wait=off,telnet=on,logfile=/var/log/kmodcov-guests/kg617-64.serial,logappend=on \
    -serial chardev:con0 \
    -monitor unix:/run/kmodcov-guests/kg617-64.mon,server,nowait
