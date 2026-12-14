# 2.6.25: the 2.6.16 checks plus list, scatterlist and rt-mutex debugging and
# lock-order proving. DEBUG_KOBJECT is left off (log lines, no check).
CONFIG_DEBUG_KERNEL=y
CONFIG_DEBUG_FS=y
CONFIG_DETECT_SOFTLOCKUP=y
CONFIG_DEBUG_SLAB=y
CONFIG_DEBUG_MUTEXES=y
CONFIG_DEBUG_SPINLOCK=y
CONFIG_DEBUG_SPINLOCK_SLEEP=y
CONFIG_DEBUG_VM=y
CONFIG_DEBUG_LIST=y
CONFIG_DEBUG_SG=y
CONFIG_DEBUG_RT_MUTEXES=y
CONFIG_PROVE_LOCKING=y
# Page unmapping on free: measured on kg2625-64, login 2.0 s with and without it.
CONFIG_DEBUG_PAGEALLOC=y
