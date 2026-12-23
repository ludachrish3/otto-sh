# Failures on request for the debug images from 2.6.25 on: FAILSLAB and
# FAIL_PAGE_ALLOC make chosen kmalloc and page allocations fail, set up through
# debugfs (FAULT_INJECTION_DEBUG_FS), and MAGIC_SYSRQ lists every task when a
# guest stops. They check nothing, so the recipe requires them and does not list
# them as checks. All they depend on (DEBUG_KERNEL, DEBUG_FS, SYSFS and the SLAB
# or SLUB allocator) comes from the base and debug fragments. 2.6.16 has no
# fault injection: it arrived in 2.6.20.
CONFIG_FAULT_INJECTION=y
CONFIG_FAULT_INJECTION_DEBUG_FS=y
CONFIG_FAILSLAB=y
CONFIG_FAIL_PAGE_ALLOC=y
CONFIG_MAGIC_SYSRQ=y
