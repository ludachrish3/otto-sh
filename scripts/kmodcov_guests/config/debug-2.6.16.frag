# 2.6.16: every lock and memory check the version offers to x86. List, sg,
# rt-mutex, notifier and object debugging, lock-order proving, the hung-task
# detector and the leak detector all arrived later. DEBUG_KOBJECT is left off:
# it adds kobject log lines and no check.
CONFIG_DEBUG_KERNEL=y
CONFIG_DEBUG_FS=y
CONFIG_DETECT_SOFTLOCKUP=y
CONFIG_DEBUG_SLAB=y
CONFIG_DEBUG_MUTEXES=y
CONFIG_DEBUG_SPINLOCK=y
CONFIG_DEBUG_SPINLOCK_SLEEP=y
CONFIG_DEBUG_VM=y
