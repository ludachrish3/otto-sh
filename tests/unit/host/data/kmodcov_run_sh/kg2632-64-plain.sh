#!/bin/sh
# Boot kmodcov guest kg2632-64-plain on TAP kgeth-22 (telnet 203.0.113.210:23, console 127.0.0.1:2481).
echo "=== kmodcov-guest kg2632-64-plain boot $(date -u +%Y-%m-%dT%H:%M:%SZ) ===" >> /var/log/kmodcov-guests/kg2632-64-plain.serial
exec qemu-system-x86_64 \
    -m 256 \
    -smp 2,sockets=2,cores=1,threads=1 \
    -nographic \
    -no-reboot \
    -kernel /home/vagrant/kmodcov-guests/kg2632-64-plain/bzImage \
    -initrd /home/vagrant/kmodcov-guests/kg2632-64-plain/initramfs \
    -append "console=ttyS0 panic=1 otto.ip=203.0.113.210 otto.mask=255.255.255.252 otto.gw=203.0.113.209 otto.host=kg2632-64-plain" \
    -netdev tap,id=n0,ifname=kgeth-22,script=no,downscript=no \
    -device e1000,netdev=n0 \
    -chardev socket,id=con0,host=127.0.0.1,port=2481,server=on,wait=off,telnet=on,logfile=/var/log/kmodcov-guests/kg2632-64-plain.serial,logappend=on \
    -serial chardev:con0 \
    -monitor unix:/run/kmodcov-guests/kg2632-64-plain.mon,server,nowait
