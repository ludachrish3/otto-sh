#!/bin/sh
# Boot kmodcov guest kg2616-64 on TAP kgeth-1 (telnet 203.0.113.66:23, console 127.0.0.1:2460).
echo "=== kmodcov-guest kg2616-64 boot $(date -u +%Y-%m-%dT%H:%M:%SZ) ===" >> /var/log/kmodcov-guests/kg2616-64.serial
exec qemu-system-x86_64 \
    -m 256 \
    -smp 2,sockets=2,cores=1,threads=1 \
    -nographic \
    -no-reboot \
    -kernel /home/vagrant/kmodcov-guests/kg2616-64/bzImage \
    -initrd /home/vagrant/kmodcov-guests/kg2616-64/initramfs \
    -append "console=ttyS0 panic=1 otto.ip=203.0.113.66 otto.mask=255.255.255.252 otto.gw=203.0.113.65 otto.host=kg2616-64" \
    -netdev tap,id=n0,ifname=kgeth-1,script=no,downscript=no \
    -device e1000,netdev=n0 \
    -chardev socket,id=con0,host=127.0.0.1,port=2460,server=on,wait=off,telnet=on,logfile=/var/log/kmodcov-guests/kg2616-64.serial,logappend=on \
    -serial chardev:con0 \
    -monitor unix:/run/kmodcov-guests/kg2616-64.mon,server,nowait
