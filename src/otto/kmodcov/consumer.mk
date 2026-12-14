# Kbuild fragment for an otto_kmodcov consumer. The consumer's Makefile passes
# KMODCOV=<the library's build tree> and KBUILD_EXTRA_SYMBOLS=$(KMODCOV)/Module.symvers
# (CONFIG_MODVERSIONS needs the library's symbol versions at modpost time).
# Before 2.6.26 kbuild has no KBUILD_EXTRA_SYMBOLS: copy the library's
# Module.symvers beside the consumer instead.
# Plain gcov instrumentation, the same flags for gcc and clang: the
# constructor each compiler emits is what otto_kmodcov runs at KMODCOV_INIT().
KMODCOV_CFLAGS := -fprofile-arcs -ftest-coverage

# One linker script for every consumer, at the intermediate link: folds
# .init_array.*, .ctors.* and .ctors into the one .init_array the sentinels
# bracket, on kernels whose module linker script orders none of them
# (before 4.0; .ctors before 5.15) and for toolchains that emit .ctors.
# Harmless for an uninstrumented module in the same directory.
# kbuild before 2.6.24 reads only EXTRA_CFLAGS/EXTRA_LDFLAGS; ccflags-y and
# ldflags-y arrived in 2.6.24 (which still honours the EXTRA_ names). Every
# later kernel keeps the ccflags-y/ldflags-y arm unchanged.
ifeq ($(VERSION).$(PATCHLEVEL),2.6)
KMODCOV_OLD_KBUILD := $(shell test $(SUBLEVEL) -lt 24 && echo old)
endif
ifeq ($(KMODCOV_OLD_KBUILD),old)
EXTRA_CFLAGS += -I$(KMODCOV)
EXTRA_LDFLAGS += -T $(KMODCOV)/kmodcov.lds
else
ccflags-y += -I$(KMODCOV)
ldflags-y += -T $(KMODCOV)/kmodcov.lds
endif
