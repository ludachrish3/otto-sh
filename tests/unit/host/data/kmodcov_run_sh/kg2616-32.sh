#!/bin/sh
# Boot kmodcov guest kg2616-32 on TAP kgeth-2 (telnet 203.0.113.70:23, console 127.0.0.1:2461).
echo "=== kmodcov-guest kg2616-32 boot $(date -u +%Y-%m-%dT%H:%M:%SZ) ===" >> /var/log/kmodcov-guests/kg2616-32.serial
exec qemu-system-i386 \
    -m 256 \
    -smp 2,sockets=2,cores=1,threads=1 \
    -nographic \
    -no-reboot \
    -kernel /home/vagrant/kmodcov-guests/kg2616-32/bzImage \
    -initrd /home/vagrant/kmodcov-guests/kg2616-32/initramfs \
    -append "console=ttyS0 panic=1 otto.ip=203.0.113.70 otto.mask=255.255.255.252 otto.gw=203.0.113.69 otto.host=kg2616-32" \
    -netdev tap,id=n0,ifname=kgeth-2,script=no,downscript=no \
    -device e1000,netdev=n0 \
    -chardev socket,id=con0,host=127.0.0.1,port=2461,server=on,wait=off,telnet=on,logfile=/var/log/kmodcov-guests/kg2616-32.serial,logappend=on \
    -serial chardev:con0 \
    -monitor unix:/run/kmodcov-guests/kg2616-32.mon,server,nowait
