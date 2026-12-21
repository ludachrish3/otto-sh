#!/bin/sh
# Boot kmodcov guest kg515-32-plain on TAP kgeth-27 (telnet 203.0.113.230:23, console 127.0.0.1:2486).
echo "=== kmodcov-guest kg515-32-plain boot $(date -u +%Y-%m-%dT%H:%M:%SZ) ===" >> /var/log/kmodcov-guests/kg515-32-plain.serial
exec qemu-system-i386 \
    -m 512 \
    -smp 2,sockets=2,cores=1,threads=1 \
    -nographic \
    -no-reboot \
    -kernel /home/vagrant/kmodcov-guests/kg515-32-plain/bzImage \
    -initrd /home/vagrant/kmodcov-guests/kg515-32-plain/initramfs \
    -append "console=ttyS0 panic=1 otto.ip=203.0.113.230 otto.mask=255.255.255.252 otto.gw=203.0.113.229 otto.host=kg515-32-plain" \
    -netdev tap,id=n0,ifname=kgeth-27,script=no,downscript=no \
    -device e1000,netdev=n0 \
    -chardev socket,id=con0,host=127.0.0.1,port=2486,server=on,wait=off,telnet=on,logfile=/var/log/kmodcov-guests/kg515-32-plain.serial,logappend=on \
    -serial chardev:con0 \
    -monitor unix:/run/kmodcov-guests/kg515-32-plain.mon,server,nowait
