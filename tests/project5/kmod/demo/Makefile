# Build otto_kmod_demo.ko against KDIR, linking against the library in KMODCOV.
# The demo lives in the project (tests/project5) alongside its built library
# (tests/project5/build/lib, git-ignored); KMODCOV's default reaches it from here.
# ARCH, CROSS_COMPILE and LLVM reach kbuild from the environment untouched;
# CC only counts when the caller set it (kbuild assigns its own CC and only a
# command-line value overrides that); KMAKEFLAGS is appended verbatim.
KDIR ?= /lib/modules/$(shell uname -r)/build
KMODCOV ?= $(abspath $(CURDIR)/../../build/lib)
KBUILD_ARGS := $(KMAKEFLAGS)
# OTTO_KMOD_COVERAGE=kernel (see Kbuild) links no library: kbuild is told of none.
ifeq ($(OTTO_KMOD_COVERAGE),kernel)
LIB_ARGS :=
SYMBOLS_ARGS :=
else
LIB_ARGS := KMODCOV=$(KMODCOV)
SYMBOLS_ARGS := KBUILD_EXTRA_SYMBOLS=$(KMODCOV)/Module.symvers
endif
ifneq ($(filter environment command line,$(origin CC)),)
KBUILD_ARGS += CC="$(CC)"
endif

all:
	$(MAKE) -C $(KDIR) M=$(CURDIR) $(LIB_ARGS) $(SYMBOLS_ARGS) $(KBUILD_ARGS) modules

clean:
	$(MAKE) -C $(KDIR) M=$(CURDIR) $(LIB_ARGS) $(KBUILD_ARGS) clean
