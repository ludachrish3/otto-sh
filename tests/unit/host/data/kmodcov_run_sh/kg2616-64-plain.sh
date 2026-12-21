#!/bin/sh
# Boot kmodcov guest kg2616-64-plain on TAP kgeth-18 (telnet 203.0.113.194:23, console 127.0.0.1:2477).
echo "=== kmodcov-guest kg2616-64-plain boot $(date -u +%Y-%m-%dT%H:%M:%SZ) ===" >> /var/log/kmodcov-guests/kg2616-64-plain.serial
exec qemu-system-x86_64 \
    -m 256 \
    -smp 2,sockets=2,cores=1,threads=1 \
    -nographic \
    -no-reboot \
    -kernel /home/vagrant/kmodcov-guests/kg2616-64-plain/bzImage \
    -initrd /home/vagrant/kmodcov-guests/kg2616-64-plain/initramfs \
    -append "console=ttyS0 panic=1 otto.ip=203.0.113.194 otto.mask=255.255.255.252 otto.gw=203.0.113.193 otto.host=kg2616-64-plain" \
    -netdev tap,id=n0,ifname=kgeth-18,script=no,downscript=no \
    -device e1000,netdev=n0 \
    -chardev socket,id=con0,host=127.0.0.1,port=2477,server=on,wait=off,telnet=on,logfile=/var/log/kmodcov-guests/kg2616-64-plain.serial,logappend=on \
    -serial chardev:con0 \
    -monitor unix:/run/kmodcov-guests/kg2616-64-plain.mon,server,nowait
