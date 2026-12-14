# 32-bit x86 guests: a Pentium Pro class CPU, the same as the spike's build,
# and high memory support so DEBUG_HIGHMEM (32-bit only) can be on.
CONFIG_M686=y
# CONFIG_NOHIGHMEM is not set
CONFIG_HIGHMEM4G=y
CONFIG_DEBUG_HIGHMEM=y
