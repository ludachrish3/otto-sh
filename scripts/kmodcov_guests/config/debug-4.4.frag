# 4.4: the 3.13 checks with DEBUG_WRITECOUNT gone and PROVE_RCU now set by
# PROVE_LOCKING, plus the stack-end, VMA cache and RCU idle checks.
# DEBUG_PAGEALLOC is off at boot unless asked, so the recipe's command line
# carries debug_pagealloc=on; it also carries pci=noacpi, since this kernel
# takes minutes over the routing table loop of QEMU before 9.2. The leak
# detector's early log keeps its default (16000 here, unlike 3.13's 400).
# KASAN comes from kasan.frag; 4.4 offers it on x86_64 only with
# SPARSEMEM_VMEMMAP, a prompt allnoconfig leaves off, so sparse memory with a
# virtual memmap is chosen here (the last two lines).
# Off on purpose (see recipe.json check_notes): DEBUG_KOBJECT, self-tests and
# fault injectors, and statistics. HARDLOCKUP_DETECTOR has no prompt here: it
# is built in with LOCKUP_DETECTOR on x86, but is not counted as a check, since
# it needs a perf NMI that QEMU TCG does not provide.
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
CONFIG_DEBUG_PI_LIST=y
CONFIG_SCHED_STACK_END_CHECK=y
CONFIG_DEBUG_VM_VMACACHE=y
CONFIG_RCU_EQS_DEBUG=y
CONFIG_SPARSEMEM_MANUAL=y
CONFIG_SPARSEMEM_VMEMMAP=y
# Module versions off, so a module built against the published tree loads.
# CONFIG_MODVERSIONS is not set
# EXPERT selects DEBUG_KERNEL on these kernels: it lives with the debug options.
CONFIG_EXPERT=y
