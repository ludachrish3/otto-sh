# 5.15, shared by the x86_64 and the i386 guest: the 5.4 checks plus page
# table, W^X, IRQ flag and cross-CPU call lock checks. DEBUG_STACKOVERFLOW is
# selectable on i386 only and CSD_LOCK_WAIT_DEBUG on 64-bit only: oldconfig
# drops each on the other arch, which the build reports and ignores because
# that entry does not list it as a check. DEBUG_PAGEALLOC is on at boot through
# DEBUG_PAGEALLOC_ENABLE_DEFAULT; pci=noacpi (the checked kernel is too slow
# under emulation for the 30 s AML loop limit on the routing table of QEMU
# before 9.2), page_poison=1 and (x86_64) csdlock_debug=1 come from the
# recipe's command line. Off on purpose (see recipe.json check_notes):
# DEBUG_KOBJECT, self-tests, statistics, HARDLOCKUP_DETECTOR,
# PROVE_RAW_LOCK_NESTING. DEBUG_WX is inert on the i386 entry (no NX without
# PAE) and is not counted as a check there.
CONFIG_DEBUG_KERNEL=y
CONFIG_DEBUG_FS=y
CONFIG_SLUB_DEBUG=y
CONFIG_SLUB_DEBUG_ON=y
CONFIG_DEBUG_OBJECTS=y
CONFIG_DEBUG_OBJECTS_FREE=y
CONFIG_DEBUG_OBJECTS_TIMERS=y
CONFIG_DEBUG_OBJECTS_WORK=y
CONFIG_DEBUG_OBJECTS_RCU_HEAD=y
CONFIG_DEBUG_OBJECTS_PERCPU_COUNTER=y
CONFIG_DEBUG_KMEMLEAK=y
CONFIG_DEBUG_VM=y
CONFIG_DEBUG_VM_RB=y
CONFIG_DEBUG_VIRTUAL=y
CONFIG_DEBUG_MEMORY_INIT=y
CONFIG_DEBUG_PER_CPU_MAPS=y
CONFIG_DEBUG_SHIRQ=y
CONFIG_DETECT_HUNG_TASK=y
CONFIG_DEBUG_PREEMPT=y
CONFIG_DEBUG_RT_MUTEXES=y
CONFIG_DEBUG_SPINLOCK=y
CONFIG_DEBUG_MUTEXES=y
CONFIG_PROVE_LOCKING=y
CONFIG_DEBUG_ATOMIC_SLEEP=y
CONFIG_DEBUG_LIST=y
CONFIG_DEBUG_SG=y
CONFIG_DEBUG_NOTIFIERS=y
CONFIG_DEBUG_PAGEALLOC=y
CONFIG_DEBUG_STACKOVERFLOW=y
CONFIG_DEBUG_CREDENTIALS=y
CONFIG_SOFTLOCKUP_DETECTOR=y
CONFIG_SCHED_STACK_END_CHECK=y
CONFIG_DEBUG_VM_VMACACHE=y
CONFIG_DEBUG_VM_PGFLAGS=y
CONFIG_DEBUG_VM_PGTABLE=y
CONFIG_DEBUG_PLIST=y
CONFIG_WQ_WATCHDOG=y
CONFIG_PAGE_POISONING=y
CONFIG_DEBUG_WX=y
CONFIG_DEBUG_IRQFLAGS=y
CONFIG_CSD_LOCK_WAIT_DEBUG=y
CONFIG_RCU_EQS_DEBUG=y
CONFIG_DEBUG_PAGEALLOC_ENABLE_DEFAULT=y
# Module versions off, so a module built against the published tree loads.
# CONFIG_MODVERSIONS is not set
# EXPERT selects DEBUG_KERNEL on these kernels: it lives with the debug options.
CONFIG_EXPERT=y
