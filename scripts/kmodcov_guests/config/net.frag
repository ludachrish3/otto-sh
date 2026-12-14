# TCP/IP and the e1000 card built in, so one initramfs serves every kernel
# of a word size. NETDEV_1000 is the menu the driver sits under from 2.6.18;
# 2.6.16 has no such menu.
CONFIG_NET=y
CONFIG_INET=y
CONFIG_UNIX=y
CONFIG_PACKET=y
CONFIG_NETDEVICES=y
CONFIG_NETDEV_1000=y
CONFIG_E1000=y
