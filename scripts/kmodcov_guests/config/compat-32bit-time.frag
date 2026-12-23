# The system calls that take a 32-bit time, for the 5.15 i386 guests. Their
# userland is BusyBox 1.21.1, which sleeps only through these calls: without them
# `sleep` returns at once. The kernel offers the option by default on 32-bit x86,
# but allnoconfig turns it off.
CONFIG_COMPAT_32BIT_TIME=y
