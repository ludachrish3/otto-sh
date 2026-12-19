#!/bin/sh
# Boot kmodcov guest kg515-64 on TAP kgeth-12 (telnet 203.0.113.154:23, console 127.0.0.1:2471).
echo "=== kmodcov-guest kg515-64 boot $(date -u +%Y-%m-%dT%H:%M:%SZ) ===" >> /var/log/kmodcov-guests/kg515-64.serial
exec qemu-system-x86_64 \
    -m 512 \
    -smp 2,sockets=2,cores=1,threads=1 \
    -nographic \
    -no-reboot \
    -kernel /home/vagrant/kmodcov-guests/kg515-64/bzImage \
    -initrd /home/vagrant/kmodcov-guests/kg515-64/initramfs \
    -append "console=ttyS0 panic=1 otto.ip=203.0.113.154 otto.mask=255.255.255.252 otto.gw=203.0.113.153 otto.host=kg515-64 pci=noacpi page_poison=1 csdlock_debug=1" \
    -netdev tap,id=n0,ifname=kgeth-12,script=no,downscript=no \
    -device e1000,netdev=n0 \
    -chardev socket,id=con0,host=127.0.0.1,port=2471,server=on,wait=off,telnet=on,logfile=/var/log/kmodcov-guests/kg515-64.serial,logappend=on \
    -serial chardev:con0 \
    -monitor unix:/run/kmodcov-guests/kg515-64.mon,server,nowait
