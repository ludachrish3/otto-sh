# Kernel-module coverage

*How-to guide.*

Measure a Linux kernel module's coverage, either with the kernel's own gcov
(the `kernel` method) or with otto's `otto_kmodcov` library (the `module`
method). To load and unload a module without measuring it, see
[The `kmod` kind](../../../configuration/declared-products-tools.md#the-kmod-kind).

A `kind = "kmod"` product is a Linux kernel module. otto loads it with
`insmod` and unloads it with `rmmod` instead of staging and running it, and the
product entry alone is enough to manage one. Coverage is optional. Only the
`module` method uses `otto_kmodcov`, the library most of this page sets up; its
rules are in {doc}`kmodcov-reference`, and its design in
{doc}`../../../architecture/subsystems/coverage/kernel-modules`.

## Choosing a method

The product's `coverage` field names the method:

| `coverage` | When to use it | What you build and declare |
|---|---|---|
| `"none"` (the default) | You do not measure the module. | Nothing beyond the product entry. |
| `"kernel"` | The host's kernel has its own gcov: it was built with `CONFIG_GCOV_KERNEL` and has debugfs mounted, as development and debug kernels often are. | The module compiled with the kernel's gcov profiling, and the product's `gcov_path`. No `otto_kmodcov` ([The `kernel` method](#the-kernel-method)). |
| `"module"` | The host's kernel has no gcov of its own, which is true of most production and distribution kernels. | `otto_kmodcov` built for that kernel and declared as a dev tool, and the module instrumented for it ([The `module` method](#the-module-method-otto_kmodcov)). |

`otto_kmodcov` is a convenience: otto ships it so that a module can be
measured on any kernel, including one you cannot rebuild. When the kernel
already has gcov, prefer the `kernel` method and skip the library. To check a
host, look for the tree the kernel's gcov creates:

```console
$ otto --lab mylab host dut exec --sudo 'sh -c "test -d /sys/kernel/debug/gcov && echo kernel-gcov || echo no-kernel-gcov"'
```

It prints `kernel-gcov` when the tree is there. `no-kernel-gcov` has two
causes:

- The kernel was built without `CONFIG_GCOV_KERNEL`. Use the `module` method.
- The kernel was built with it, but debugfs is not mounted. Mount it and use
  the `kernel` method:

  ```console
  $ otto --lab mylab host dut exec --sudo 'mount -t debugfs none /sys/kernel/debug'
  ```

Whichever method you use:

- A module's init routine counts only when the module is loaded after the
  counters are reset, and its exit routine only when the module is unloaded
  before they are fetched. {ref}`kmod-init-coverage` and
  [what the report shows](kmodcov-reference.md#what-the-report-shows) explain
  this in the `module` method's terms.
- The `.ko` file is copied to the host before the `insmod`, to the entry's
  `stage_dir`; see {doc}`../../../configuration/declared-products-tools`. The
  staged copy is removed once the module is loaded.
- The counters land under the product's `cov_dir` (default `/tmp/<name>`) at
  the object's full build path, with no `GCOV_PREFIX_STRIP`. A kmod entry has
  no `build_root`, and `{gcov_prefix_strip}` is refused in its `params`.
- The kernel writes the counters as root, so otto deletes them through `sudo`.

## The `kernel` method

When the kernel itself has `CONFIG_GCOV_KERNEL`, it keeps counters for every
compiled-in and loaded object built with profiling, under its own
`/sys/kernel/debug/gcov/` tree, keyed by the absolute path the object was built
at. There is no library to build, no sentinel files and no macros in the
module's source.

Compile the module with the kernel's own profiling switch, `GCOV_PROFILE := y`
in the module's `Kbuild` (the kernel's gcov documentation,
`Documentation/dev-tools/gcov.rst`, covers it):

::::{md-tab-set}
:::{md-tab-item} Kbuild
```make
obj-m := mymod.o
mymod-y := main.o util.o

# Profile every object of this module with the kernel's own gcov.
GCOV_PROFILE := y
```
:::
:::{md-tab-item} Makefile
```make
KDIR ?= /lib/modules/$(shell uname -r)/build

all:
	$(MAKE) -C $(KDIR) M=$(CURDIR) modules

clean:
	$(MAKE) -C $(KDIR) M=$(CURDIR) clean
```
:::
::::

```console
$ make -C module
```

kbuild writes a notes file beside each object, `module/main.gcno` and
`module/util.gcno` here; keep them for the report.

Then declare the product with `coverage = "kernel"` and its `gcov_path`:

```toml
[[products]]
name = "mymod"
kind = "kmod"
artifact = "module/mymod.ko"
coverage = "kernel"
# The module's build directory, under the kernel's gcov tree.
gcov_path = "/sys/kernel/debug/gcov/home/me/project/module"
match = { id = "dut" }
```

`gcov_path` is `/sys/kernel/debug/gcov` followed by the absolute path of the
directory the module was built in, on the machine that built it. A module
built in `/home/me/project/module` has its counters under
`/sys/kernel/debug/gcov/home/me/project/module`. It is required with
`coverage = "kernel"`, must lie under `/sys/kernel/debug/gcov/`, and is refused
with any other method.

At collection otto copies the `.gcda` entries under `gcov_path` into
`cov_dir`, keeping their path below the gcov tree. debugfs entries report a
size of 0, so `scp` cannot fetch them directly; this copy is what makes them
fetchable. For `mymod` above:

| On the host | Copied to |
|---|---|
| `/sys/kernel/debug/gcov/home/me/project/module/main.gcda` | `/tmp/mymod/home/me/project/module/main.gcda` |

A counter reset writes to each entry under `gcov_path` individually, never to
the tree's global `reset` file, which would zero every other loaded module's
counters along with this one's. See
{doc}`../../../configuration/declared-products-tools` for the parameter table.

## The `module` method: `otto_kmodcov`

```{admonition} Optional
:class: note

`otto_kmodcov` is optional. You need it only when you want coverage for a
module **and** the host's kernel cannot provide a gcov tree in debugfs
(`/sys/kernel/debug/gcov`). A module with no coverage, or on a kernel that has
that tree, needs none of it.
```

Use this method when the host's kernel has no gcov of its own. Everything from
here to [Declaring the module and its library](#declaring-the-module-and-its-library)
is about this method only:

1. [Get the library](#getting-the-library) into your project.
2. [Instrument the module](#instrumenting-a-module): sentinels, flags and
   macros.
3. [Build](#building) the library and the module for the host's kernel.
4. [Declare](#declaring-the-module-and-its-library) the module and the library.

What the library does is in
[The library](kmodcov-reference.md#the-library). The
{doc}`kernel-module track <../../../setup/tracks/kmod>` walks the same steps on
an example.

## Getting the library

### Set up the project with `otto init --kmodcov`

```console
$ otto init --kmodcov
```

It writes:

| Path | What it is |
|---|---|
| `third_party/otto_kmodcov/` | the library's sources, vendored (`--kmodcov-dir` names another directory) |
| `third_party/otto_kmodcov-consumer/kmodcov_begin.c`, `kmodcov_end.c` | the two sentinel files to copy beside your module |
| `third_party/otto_kmodcov-consumer/Kbuild.example` | a Kbuild fragment to adapt |
| `third_party/otto_kmodcov-consumer/README.md` | the starter's own notes |
| a commented `[[dev_tools]]` entry in `.otto/settings.toml` | only when no `kmodcov` entry is declared yet |

Re-run it after upgrading otto: it refreshes the vendored library and keeps the
starter and your settings as they are. See {doc}`../../init` for the area's full
contract.

### Export the sources alone with `otto cov kmodcov`

`otto cov kmodcov export` writes the same library sources with none of the rest
of that scaffolding. It suits a tree otto did not scaffold, a CI job that
vendors the library itself, or a re-export after an upgrade in a project that
deleted the starter once its sentinels were copied, where `otto init --kmodcov`
would write the missing starter files again. `otto cov kmodcov check` tells you
whether a copy is current. Neither command needs a lab.

```text
Usage: otto cov kmodcov [OPTIONS] COMMAND [ARGS]...

Commands:
  export  Write the otto_kmodcov sources this otto ships into DIRECTORY.
  check   Compare DIRECTORY with the library this otto ships; exit 0 current, 1 differs, 2 absent.
```

| Command | Argument | Exit codes |
|---|---|---|
| `otto cov kmodcov export DIRECTORY` | where the vendored copy lives; created if absent | `0` |
| `otto cov kmodcov check DIRECTORY` | the vendored copy to compare | `0` current, `1` differs, `2` absent |

`export` overwrites, so commit the directory and review the diff after each
upgrade. A machine that only builds the module needs no otto at all.

```console
$ otto cov kmodcov export third_party/otto_kmodcov
third_party/otto_kmodcov: 14 file(s) written (otto %OTTO_VERSION%): Kbuild, Makefile, build.sh, consumer.mk, kmodcov.lds, kmodcov.c, kmodcov.h, kmodcov_compat.h, kmodcov_gcov.h, kmodcov_gcc.c, kmodcov_gcc_abi.c, kmodcov_clang.c, README.md, kmodcov_version.h
```

`check` compares byte for byte. Run it in CI:

```console
$ otto cov kmodcov check third_party/otto_kmodcov
third_party/otto_kmodcov: current, exported by otto %OTTO_VERSION%
$ otto cov kmodcov check third_party/otto_kmodcov
third_party/otto_kmodcov: not this otto's library (exported by otto %OTTO_VERSION%) — differs: kmodcov.c. Re-export with `otto cov kmodcov export third_party/otto_kmodcov` and review the diff.
$ otto cov kmodcov check vendor/kmodcov
vendor/kmodcov: no otto_kmodcov there (no kmodcov.h)
```

`otto init` reports the same drift as a warning for every declared kmodcov
`source`. Neither command notices a file that a later otto no longer ships,
because both walk only the list of files this otto ships; a re-export after an
upgrade can leave such a file behind, for the project's own diff to catch.

### Kernel differences

The library builds from kernel 2.6.32 on. The 2.6.39 to 3.5 window builds from
code paths no kernel in otto's test set has run, marked untested in the header.
A `kmodcov_local.h` beside the sources replaces one kernel-facing name at a
time: `Kbuild` force-includes it with `-include` whenever it exists, ahead of
`kmodcov_compat.h`'s own `#ifndef` defaults, so a rebuild is all that is
needed. See [Kernel versions](kmodcov-reference.md#kernel-versions) for the
range, the names and the contract. `check` ignores the file and `export` never
overwrites it.

### What otto checks

The built library's `MODULE_VERSION`, `<otto version>+kmodcov<n>`, must carry
an interface number this otto reads. otto reads it directly off the `.ko`
file, with no host tool, at lab load when the file already exists, and again,
unconditionally, at every `install` of the library, before the library is
loaded. The `vermagic` and the compiler are what the module itself already
reports: see [Building](#building) for the `vermagic` rule and
[Another kernel, ISA or compiler](kmodcov-reference.md#another-kernel-isa-or-compiler)
for the compiler-family rule.

## Instrumenting a module

The worked example on this page is `qs_wordcount`, the module of the
{doc}`kernel-module track <../../../setup/tracks/kmod>`'s example project: a
word counter driven through two module parameters, under `module/`. A project
that reports coverage for a module must own that module's sources and build
them in place, because coverage capture anchors every measured file to a
committed git blob under the project root. The library's own `README.md`, in
the copy you hold (for example `third_party/otto_kmodcov/README.md`), describes
the same three steps in more general terms.

### Step 1: link the sentinels

Link two tiny objects, one built from a file containing only
`KMODCOV_SENTINEL_BEGIN;` and one from a file containing only
`KMODCOV_SENTINEL_END;`, first and last in the object list. `ld -r` keeps its
inputs in order, and the module linker script lays out `SORT(.init_array.*)`
then `.init_array`, so the two sentinels, and only they, sit outside the
constructors every instrumented object contributes. `KMODCOV_INIT()` calls
everything between them.

That is every constructor, not only gcov's: a function of your own with
`__attribute__((constructor))` linked between the sentinels is run by
`KMODCOV_INIT()` too, which is what a `CONFIG_CONSTRUCTORS` kernel would have
done for it. The same Kbuild also applies the flags from step 2 to each
instrumented object:

```{literalinclude} ../../../examples/quickstart-kmod/module/Kbuild
:language: make
:caption: module/Kbuild
```

The two sentinel files are the ones `otto init --kmodcov` writes into its
consumer starter, copied beside the module:

```console
$ cp third_party/otto_kmodcov-consumer/kmodcov_begin.c third_party/otto_kmodcov-consumer/kmodcov_end.c module/
$ cat module/kmodcov_begin.c
#include "kmodcov.h"
KMODCOV_SENTINEL_BEGIN;
```

The module's `Makefile` hands kbuild the library's build directory as
`KMODCOV`, and its `Module.symvers` as `KBUILD_EXTRA_SYMBOLS`, so the module's
references to the library's exports resolve:

```{literalinclude} ../../../examples/quickstart-kmod/module/Makefile
:language: make
:caption: module/Makefile
```

### Step 2: compile with `$(KMODCOV_CFLAGS)`

Compile every instrumented object with `$(KMODCOV_CFLAGS)`, defined by the
library's own Kbuild fragment. It is plain gcov instrumentation, the same for
GCC and clang:

```{literalinclude} ../../../../src/otto/kmodcov/consumer.mk
:language: make
```

### Step 3: call the macros

Call `KMODCOV_DECLARE()` at file scope, `KMODCOV_INIT()` first in the module's
init routine, and `KMODCOV_EXIT()` last in its exit routine. Also call
`KMODCOV_EXIT()` first on every error return of the init routine after
`KMODCOV_INIT()` has succeeded: the registration holds the module's own sysfs
directory, and a module that leaves it held cannot be freed, so `insmod` or
`rmmod` waits forever.

```{literalinclude} ../../../../src/otto/kmodcov/kmodcov.h
:language: c
:start-at: "/* File scope, once per consumer"
:end-at: "#define KMODCOV_EXIT() kmodcov_unregister(THIS_MODULE)"
```

The example applies all three at the call sites they describe. Declaring the
parameter, at file scope:

```{literalinclude} ../../../examples/quickstart-kmod/module/qs_main.c
:language: c
:start-at: "KMODCOV_DECLARE();"
:end-at: "KMODCOV_DECLARE();"
```

Registering, first in the init routine, and failing the module load if that
fails:

```{literalinclude} ../../../examples/quickstart-kmod/module/qs_main.c
:language: c
:start-at: "int err = KMODCOV_INIT();"
:end-at: "return err;"
```

Unregistering, as the last statement of the exit routine, so the exit dump
`kmodcov_unregister` performs sees everything the exit routine did before it:

```{literalinclude} ../../../examples/quickstart-kmod/module/qs_main.c
:language: c
:start-at: "static void __exit qs_exit(void)"
:end-at: "KMODCOV_EXIT();"
```

## Building

Build against the headers of the kernel release the module will **load
into**. A `.ko` file's `vermagic` string must match that release exactly, and
a mismatch fails `insmod` with a message only the kernel log explains, which
`otto host exec --sudo` ({doc}`../../host/exec`) reads:

```console
$ otto --lab mylab host dut exec --sudo dmesg
```

The library builds **out of tree**: it is never itself a measured product. The
vendored copy's `build.sh` copies the sources into `<build-dir>/lib` and builds
them there, so the source tree stays clean:

```text
build.sh <build-dir> [<kernel-release>]
```

- The kernel tree is `KDIR` when set, else `/lib/modules/<release>/build`.
- `<release>` defaults to the build machine's running kernel (`uname -r`).
  With `KDIR` set and no `<release>`, it is read from the tree's
  `include/config/kernel.release`.
- The script checks the built `.ko` file's `vermagic` against `<release>`.

The module builds **in place**, next to its own committed sources, for the
reason given above. The example builds both, library first, from its project
root:

```console
$ third_party/otto_kmodcov/build.sh build/kmodcov
$ make -C module
```

`build.sh` ends with a line of the form
`built: <build-dir>/lib/otto_kmodcov.ko (for <release>)`.

The outputs:

| File | What it is |
|---|---|
| `build/kmodcov/lib/otto_kmodcov.ko` | the library, declared as the `kmodcov` dev tool |
| `build/kmodcov/lib/Module.symvers` | the library's exports, which the module links against |
| `module/qs_wordcount.ko` | the module under test |
| `module/qs_main.gcno`, `module/wordcount.gcno` | the notes files the report decodes against |

For a host running another release, pass it to both:

```console
$ third_party/otto_kmodcov/build.sh build/kmodcov 5.15.0-91-generic
$ make -C module KDIR=/lib/modules/5.15.0-91-generic/build
```

A kernel built by another compiler, GCC 12 and later among them, also needs
that compiler's flags; see
[Another kernel, ISA or compiler](kmodcov-reference.md#another-kernel-isa-or-compiler),
which also covers `ARCH`, `CROSS_COMPILE`, `LLVM=1`, `CC` and `KMAKEFLAGS`.

Check the module's own `vermagic` the same way before it ships anywhere:

```console
$ modinfo -F vermagic module/qs_wordcount.ko
```

The first word it prints is the release the module was built for.

Only the library's `.ko` file carries a version stamp: `modinfo -F version`
prints `<otto version>+kmodcov<n>`, naming the otto that exported the sources
and the interface they implement. The module's own `.ko` file carries no such
stamp, and otto never looks for one there; it checks only the `kmodcov` dev
tool's artifact ([What otto checks](#what-otto-checks)).

## Declaring the module and its library

The module and the library are declared in different places. The module is an
ordinary `kmod` product with `coverage = "module"`:

```{literalinclude} ../../../examples/quickstart-kmod/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin product"
:end-before: "# doc: end product"
```

For a module of your own, with the plain `kmod` kind:

```toml
[[products]]
name = "mymod"
kind = "kmod"
artifact = "module/mymod.ko"
stage_dir = "/tmp"
params = "debug=1"            # passed to insmod; otto adds cov_dir=<cov_dir> itself
coverage = "module"
match = { id = "dut" }
```

otto passes `cov_dir=<cov_dir>` to `insmod` itself, so `params` must not set
`cov_dir`; the lab refuses to load if it does.

The library is a `[[dev_tools]]` entry of kind `kmodcov`: project tooling
nothing measures, one entry per kernel, pointed at the hosts running that
kernel by its `match` table. A project declares it only when one of its modules
sets `coverage = "module"`:

```{literalinclude} ../../../examples/quickstart-kmod/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin library"
:end-before: "# doc: end library"
```

A `kmodcov` entry takes `artifact`, `stage_dir`, `install_dir`, `params` and
`source` (the vendored copy `otto init` checks for drift); its module name is
always `otto_kmodcov`.

otto loads the library on demand, at the module's own `install`, when it is not
already loaded. So an `install-tools` before the run costs nothing, and nothing
depends on declaration order. Both halves of the binding are checked at lab
load: a host carrying a `coverage = "module"` product with no matching
`kmodcov` entry is refused, naming the products, the host and the kind, and so
is a host matching two `kmodcov` entries.

What each teardown command does to the library:

| Command | The library |
|---|---|
| `otto run uninstall` | stays loaded; only the products come off |
| `otto run cleanup` | unloaded after the products, the order dev tools always come down in |
| `otto run uninstall-tools` | unloaded on its own, products left in place; the kernel refuses while a loaded module still uses it |

`qs_wordcount` keeps the default `cov_dir`, `/tmp/qs_wordcount`, for
`otto_kmodcov` to write under. A module built with the sentinels and macros
above refuses to load without that `cov_dir=` argument: `KMODCOV_INIT()`
returns `-EINVAL`. So `coverage = "none"` on such a module, or a manual
`insmod`, fails with a message only the kernel log shows ([Building](#building)
reads it).

### Where the counters land

`otto_kmodcov` writes each object's counters as
`<cov_dir>/<absolute object path>.gcda`. For the example project at
`/home/me/quickstart-kmod`:

```text
/tmp/qs_wordcount/home/me/quickstart-kmod/module/qs_main.gcda
/tmp/qs_wordcount/home/me/quickstart-kmod/module/wordcount.gcda
```

They are written when the module unloads, and whenever otto asks a loaded
module to dump through its sysfs `dump` file. See
{doc}`../../../configuration/declared-products-tools` for every parameter these
kinds take; this page only walks through the build the parameters point at.

(kmod-teardown-ensure)=
### Unloading in a test, and putting it back

A test that unloads its module in its own teardown, which is how the exit
routine's counters reach the run ({ref}`kmod-init-coverage`), leaves the module
uninstalled after the run; the library stays loaded
([above](#declaring-the-module-and-its-library)). Two things put the module
back, and a coverage run wants the second:

- `otto run install --ensure` ({doc}`../../run/defaults`) installs it again,
  for work outside a coverage run. Before `otto test --cov`, a loaded module
  loses its init routine's counts ({ref}`kmod-init-coverage`).
- For a coverage run, leave the module unloaded and mark the test
  `@pytest.mark.ensure("installed")`
  ([Declaring lab state](../../../setup/test-reference.md#declaring-lab-state-the-ensure-marker)).
  It brings the lab to that state after the pre-run reset.

Either one loads the library on demand, at the module's own `install`. The
{doc}`kernel-module track <../../../setup/tracks/kmod>` runs both halves.

```python
import pytest


@pytest.mark.ensure("installed")
class TestWordcount: ...
```

A module that is still loaded is skipped by every install
(`<name>: skipped — already installed`): nothing is loaded again, so its init
routine does not run again. To rerun the init routine, unload the module first
(`otto run uninstall`, or the test's own teardown), then install.

## Collecting and reporting

Unload the module, run the tests with coverage on, then report the run:

```console
$ otto --lab mylab run uninstall
$ otto --lab mylab test --cov
$ otto --lab mylab cov report <run dir>
```

[What the report shows](kmodcov-reference.md#what-the-report-shows) explains
the module's report, and {doc}`../../../setup/tracks/kmod` reports one module
across all three tiers.

## See also

- {doc}`kmodcov-reference`: the library's behaviour, kernels and compilers.
- {doc}`kmodcov-matrix`: what each compiler and kernel was last measured to do.
- {doc}`../../../configuration/declared-products-tools`: every `kmod` and
  `kmodcov` parameter.
