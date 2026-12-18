# TCP/IP and the e1000 card built in, so one initramfs serves every kernel of
# a word size. From 3.13 the driver sits under the ETHERNET and
# NET_VENDOR_INTEL menus (NETDEV_1000 is gone).
CONFIG_NET=y
CONFIG_INET=y
CONFIG_UNIX=y
CONFIG_PACKET=y
CONFIG_NETDEVICES=y
CONFIG_ETHERNET=y
CONFIG_NET_VENDOR_INTEL=y
CONFIG_E1000=y
