# Build otto_kmod_demo2.ko against KDIR, linking against the library in KMODCOV.
# The second consumer builds in place beside the demo, against the same built
# library (tests/project5/build/lib, git-ignored); KMODCOV's default reaches it.
# ARCH, CROSS_COMPILE and LLVM reach kbuild from the environment untouched;
# CC only counts when the caller set it (kbuild assigns its own CC and only a
# command-line value overrides that); KMAKEFLAGS is appended verbatim.
KDIR ?= /lib/modules/$(shell uname -r)/build
KMODCOV ?= $(abspath $(CURDIR)/../../build/lib)
KBUILD_ARGS := $(KMAKEFLAGS)
ifneq ($(filter environment command line,$(origin CC)),)
KBUILD_ARGS += CC="$(CC)"
endif

all:
	$(MAKE) -C $(KDIR) M=$(CURDIR) KMODCOV=$(KMODCOV) KBUILD_EXTRA_SYMBOLS=$(KMODCOV)/Module.symvers $(KBUILD_ARGS) modules

clean:
	$(MAKE) -C $(KDIR) M=$(CURDIR) KMODCOV=$(KMODCOV) $(KBUILD_ARGS) clean
