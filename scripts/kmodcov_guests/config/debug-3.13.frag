# 3.13: every lock, memory, object and list check the version offers on
# SLUB, with SLUB_DEBUG_ON so slab debugging is on without a boot parameter.
# DEBUG_PAGEALLOC has no switch in 3.13 and is active whenever built. The leak
# detector's early log is raised from its default, which overflows during boot
# and switches the detector off. Off on purpose (see recipe.json check_notes):
# DEBUG_KOBJECT (log lines), self-tests and fault injectors, and statistics.
# HARDLOCKUP_DETECTOR has no prompt here: it is built in with LOCKUP_DETECTOR
# on x86, but is not counted as a check, since it needs a perf NMI that QEMU
# TCG does not provide. No KASAN: x86_64 has it from 4.0.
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
CONFIG_LOCKUP_DETECTOR=y
CONFIG_PROVE_RCU=y
CONFIG_DEBUG_PI_LIST=y
CONFIG_DEBUG_WRITECOUNT=y
CONFIG_DEBUG_KMEMLEAK_EARLY_LOG_SIZE=4000
# Module versions off, so a module built against the published tree loads.
# CONFIG_MODVERSIONS is not set
# EXPERT selects DEBUG_KERNEL on these kernels: it lives with the debug options.
CONFIG_EXPERT=y
