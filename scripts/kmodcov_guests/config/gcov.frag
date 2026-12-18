# The kernel's own gcov (debugfs gcov), for coverage = "kernel". Only the
# files a test build marks are profiled: profiling the whole kernel is left
# off. GCOV_KERNEL needs DEBUG_FS, which every debug fragment sets.
CONFIG_GCOV_KERNEL=y
# CONFIG_GCOV_PROFILE_ALL is not set
