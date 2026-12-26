# Kernel-module coverage

*How-to guide.*

Measure a kernel module's coverage, with the `kernel` method or with the
`module` method and its `otto_kmodcov` library. To load and unload a module
without measuring it, see [The `kmod` kind](../../../configuration/declared-products-tools.md#the-kmod-kind).

A `kind: 'kmod'` product is a Linux kernel module, loaded and unloaded with
`insmod`/`rmmod` instead of staged and run; the product entry alone is enough
to manage one. Coverage is optional. Only the `module` method uses `otto_kmodcov`, the library
most of this page sets up; its rules are in {doc}`kmodcov-reference`, and why
it exists in {doc}`../../../architecture/subsystems/coverage/kernel-modules`.

## Choosing a method

The product's `coverage` field names the method:

| `coverage` | When to use it | What you build and declare |
|---|---|---|
| `"none"` (the default) | you do not measure the module | nothing beyond the product entry |
| `"kernel"` | the host's kernel has its own gcov: it was built with `CONFIG_GCOV_KERNEL` and has debugfs mounted, as development and debug kernels often are | the module compiled with the kernel's gcov profiling, and the product's `gcov_path`. No `otto_kmodcov` ([The `kernel` method](#the-kernel-method)) |
| `"module"` | the host's kernel has no gcov of its own, which is most production and distribution kernels | `otto_kmodcov` built for that kernel and declared as a dev tool, and the module instrumented for it ([The `module` method](#the-module-method-otto_kmodcov)) |

`otto_kmodcov` is a convenience: otto ships it so that a module can be
measured on any kernel, including one you cannot rebuild. When the kernel
already has gcov, prefer the `kernel` method and skip the library entirely.
To check a host, look for the tree the kernel's gcov creates:

```bash
otto host <id> exec --sudo 'sh -c "test -d /sys/kernel/debug/gcov && echo kernel-gcov || echo no-kernel-gcov"'
```

It prints `kernel-gcov` when the tree is there. `no-kernel-gcov` has two
causes: the kernel was built without `CONFIG_GCOV_KERNEL`, which calls for the
`module` method, or it was built with it and debugfs is not mounted, in which
case mount it (`mount -t debugfs none /sys/kernel/debug`) and use the `kernel`
method.

One rule holds for both methods: a module's init routine counts only when the
module is loaded after the counters are reset, and its exit routine only when
the module is unloaded before they are fetched. {ref}`kmod-init-coverage` and
[what the report shows](kmodcov-reference.md#what-the-report-shows) explain it in the `module`
method's terms.

The `.ko` crosses to the host before the `insmod` whatever the method, and
where it lands is the entry's `stage_dir` — one field, one rule, on every kind
that places a file: see {doc}`../../../configuration/declared-products-tools`.
The staged copy is removed once the module is resident.

## The `kernel` method

When the kernel itself has `CONFIG_GCOV_KERNEL`, the kernel maintains
counters for every compiled-in and loaded object that was built with
profiling, under its own `/sys/kernel/debug/gcov/` tree, keyed by the absolute
path the object was built at. There is no library to build, no sentinel
files and no macros in the module's source. Compile the module with the
kernel's own profiling switch, `GCOV_PROFILE := y` in the module's `Kbuild`
(the kernel's gcov documentation, `Documentation/dev-tools/gcov.rst`, covers
it), and declare the product with `coverage: 'kernel'` and its `gcov_path`:

```jsonnet
{
  name: 'mymod',
  kind: 'kmod',
  artifact: 'module/mymod.ko',
  coverage: 'kernel',
  // The module's build directory, under the kernel's gcov tree.
  gcov_path: '/sys/kernel/debug/gcov/home/me/project/module',
  match: { id: 'dut' },
}
```

`gcov_path` is `/sys/kernel/debug/gcov` followed by the absolute path of the
directory the module was built in, on the machine that built it: a module
built in `/home/me/project/module` has its counters under
`/sys/kernel/debug/gcov/home/me/project/module`. It points the product at its
own subtree of that tree, and otto
copies the `.gcda` entries under it into `cov_dir` — debugfs entries report
size 0, so `scp` cannot fetch them directly, and this copy is the materialize
step. Resetting writes each entry under `gcov_path` individually while the
module is loaded, and also after it is unloaded on kernels older than 4.7.
From 4.7 the kernel offers no safe way to clear an unloaded module's kept
counters alone: writing its entry never returns. There otto writes the tree's
own global reset instead, which clears every gcov counter on the host, the
kernel's own and every other module's, and logs a warning that says so.
`otto test --cov` resets before the run and after each fetch, so on such a
kernel a run that unloads the module clears all gcov counters on that host.
When the gcov tree is there but `gcov_path` is not (the module was never
loaded, or a global reset removed an unloaded module's entries), there is
nothing to clear and the reset succeeds without writing anything; with no
gcov tree at all (no `CONFIG_GCOV_KERNEL`, or debugfs not mounted) it fails.
See {doc}`../../../configuration/declared-products-tools` for the parameter
table.

(kmod-kernel-reset-limits)=
### What the `kernel` reset touches

- The per-file reset writes every `.gcda` under `gcov_path`, so `gcov_path`
  must hold only this module's objects. A second module built in the same
  directory is written too, and if it is unloaded on 4.7 or later that write
  never returns.
- A module that something else unloads between otto's `lsmod` read and the
  write has the same effect: otto writes it as a loaded module.
- The global reset clears every gcov counter on the host, including the kept
  counters of another `kernel`-method product that has not been fetched yet.
  So when one product fails to capture and keeps its counters for a later
  `otto cov get`, cleaning another unloaded product on the same 4.7+ host
  loses them.
- A dry run that cannot read the module's residency announces the per-file
  writes.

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
is about this method only: how to get and build the library, and how to
instrument a module for it. What the library does is in
[The library](kmodcov-reference.md#the-library). The
{doc}`kernel-module track <../../../setup/tracks/kmod>` walks the same steps
on an example.

## Getting the library

- **Setting up or refreshing a project's kmodcov area: `otto init --kmodcov`.**
  It vendors the library into `third_party/otto_kmodcov` (`--kmodcov-dir`
  names another directory), and writes a consumer starter beside it,
  `third_party/otto_kmodcov-consumer/`: the two sentinel files, a
  `Kbuild.example` and a `README.md`. Copy the sentinels and the Kbuild
  fragment beside your module. When the project declares no `kmodcov`
  entry yet, it also appends a comment to `.otto/settings.toml` showing the
  entry to add to `.otto/dev_tools.jsonnet`. Re-run it after upgrading otto: it refreshes the vendored library
  and keeps the starter and your settings as they are. See {doc}`../../init`
  for the area's full detect/validate/scaffold contract.
- **The library sources alone: `otto cov kmodcov export <dir>`.** It writes
  the same sources with none of the rest of that scaffolding, which suits a
  tree otto did not scaffold, a CI job that vendors the library itself, or
  a re-export after an upgrade into a project that deleted the starter once
  its sentinels were copied, where `otto init --kmodcov` would write the
  missing starter files again.
  Commit the directory. A machine that only builds the module needs no otto
  at all. See {doc}`../index`.
- **Staying current**: `otto cov kmodcov check <dir>` exits 0 when the
  directory is current, 1 when it differs (naming the files and the otto
  that exported them), or 2 when it is absent; run it in CI. A file differs
  when its content does or when it has lost or gained an execute bit, so a
  copy of `build.sh` that can no longer run directly is named too; `export`
  puts the bit back. `otto init`
  reports the same drift as a warning for every declared kmodcov `source`.
  Neither command notices a file that a later otto no longer ships — both
  walk only the list of files this otto currently ships — so a re-export
  after an upgrade can leave such a file behind, for the project's own diff to
  catch.
- **Kernel differences**: the library builds from 2.6.16 on (below 2.6.32
  otto's conformance suite loads it on 2.6.16.62 and 2.6.25.20, x86_64 and
  i386, built by gcc 4.7 through kbuild and by clang 21 without it); the 2.6.39 to
  3.5 window builds from arms no kernel in the proof set has run, marked
  untested in the header, and a `kmodcov_local.h` beside the sources replaces
  one kernel-facing name at a time. `Kbuild` force-includes that file with
  `-include` whenever it exists, ahead of `kmodcov_compat.h`'s own `#ifndef`
  defaults, so a rebuild is all that is needed. See
  [Kernel versions](kmodcov-reference.md#kernel-versions) for the range, the names and the
  contract. `check` ignores the file and `export` never overwrites it.
- **Your own makefiles, no kbuild**: the library and a consumer build with
  plain compiler and linker commands too. What such a build must do, with a
  worked clang example, is in
  [Building without kbuild](kmodcov-reference.md#building-without-kbuild).
- **What otto checks**: the built `.ko`'s `MODULE_VERSION`
  (`<otto version>+kmodcov<n>`, read directly off the file, no host tool)
  must carry this otto's interface number — checked at lab load when the
  file already exists, and checked again, unconditionally, at every
  `install` — the load driven by the dev-tool entry of
  [Declaring the module and its library](#declaring-the-module-and-its-library)
  below — before the library is loaded. `vermagic` and the compiler are
  what the module itself already reports: see [Building](#building) for the
  `vermagic` rule and
  [Another kernel, ISA or compiler](kmodcov-reference.md#another-kernel-isa-or-compiler) for the
  compiler-family one.

## Instrumenting a module

The worked example on this page is `qs_wordcount`, the module of the example
project of the {doc}`kernel-module track <../../../setup/tracks/kmod>`: a word
counter driven through two module parameters, under `module/`. A project that
reports coverage for a module must own that module's sources and build them
in place: coverage capture anchors every measured file to a committed git blob
under the project root. The library's own `README.md` — the copy you hold,
e.g. `third_party/otto_kmodcov/README.md` (`src/otto/kmodcov/README.md` in
otto's own source tree) — documents the same three steps that follow, in more
general terms, for any consumer.

A consumer becomes coverage-instrumented in three steps:

**1. Sentinels.** Link two tiny objects — one built from a file containing
only `KMODCOV_SENTINEL_BEGIN;`, one from a file containing only
`KMODCOV_SENTINEL_END;` — first and last in the object list, so `ld -r`'s
input-order guarantee (and the module linker script's `SORT(.init_array.*)`
then `.init_array` layout) keeps them, and only them, outside the
constructors every instrumented object contributes — `KMODCOV_INIT()` calls
what lies between. That is every constructor, not only gcov's: a module of
your own with `__attribute__((constructor))` functions linked between the
sentinels has those run by `KMODCOV_INIT()` too, which is what a
`CONFIG_CONSTRUCTORS` kernel would have done for them. The same Kbuild also
applies the flags step below to each instrumented object:

```{literalinclude} ../../../examples/quickstart-kmod/module/Kbuild
:language: make
:caption: module/Kbuild
```

The two sentinel files are the ones `otto init --kmodcov` writes into its
consumer starter, copied beside the module ([Getting the
library](#getting-the-library)).

The module's `Makefile` hands kbuild the library's build directory as
`KMODCOV` and its `Module.symvers` as `KBUILD_EXTRA_SYMBOLS`, so the
module's references to the library's exports resolve:

```{literalinclude} ../../../examples/quickstart-kmod/module/Makefile
:language: make
:caption: module/Makefile
```

**2. Flags.** Compile every instrumented object with `$(KMODCOV_CFLAGS)`,
defined by the library's own Kbuild fragment:

```{literalinclude} ../../../../src/otto/kmodcov/consumer.mk
:language: make
```

**3. Macros.** Call `KMODCOV_DECLARE()` at file scope, `KMODCOV_INIT()` first in
the module's init routine, and `KMODCOV_EXIT()` last in its exit routine — and
first on every error return of the init routine after `KMODCOV_INIT()` has
succeeded. The registration holds the module's own sysfs directory; a module
that leaves it held cannot be freed, and `insmod` or `rmmod` waits forever:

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

Registering, first in the init routine, failing the module load if it
fails:

```{literalinclude} ../../../examples/quickstart-kmod/module/qs_main.c
:language: c
:start-at: "int err = KMODCOV_INIT();"
:end-at: "return err;"
```

And unregistering, as the last statement of the exit routine — so the exit
dump `kmodcov_unregister` performs sees everything the exit routine did
before it:

```{literalinclude} ../../../examples/quickstart-kmod/module/qs_main.c
:language: c
:start-at: "static void __exit qs_exit(void)"
:end-at: "KMODCOV_EXIT();"
```

## Building

Build against the headers of the kernel release the module will **load
into** — a `.ko`'s `vermagic` string must match that release exactly, and a
mismatch fails `insmod` with a message only the kernel log explains, which
`otto host exec --sudo` ({doc}`../../host/exec`) reads:

```bash
otto host <id> exec --sudo dmesg
```

The vendored copy's own `build.sh <build-dir> [<release>]`
(`third_party/otto_kmodcov/build.sh` in a user's project; `src/otto/kmodcov/build.sh`
in otto's own tree — the same script, copied verbatim by `export`) takes
the release as its second, optional argument, defaulting to the build
machine's own running kernel when none is given, and checks the resulting
`.ko`'s `vermagic` against it — `KDIR` names a different
kernel tree to build against instead, and the release then comes from that
tree ([Another kernel, ISA or compiler](kmodcov-reference.md#another-kernel-isa-or-compiler)). The library builds **out of tree**: it is never itself a
measured product, so `build.sh` copies its sources into a scratch directory
and builds them there against `/lib/modules/<release>/build`. The consumer
builds **in place**, next to its own committed sources, for the reason
given above. The example builds both, library first, from its project root:

```bash
third_party/otto_kmodcov/build.sh build/kmodcov
make -C module
```

For a host running another release, pass it to both:
`third_party/otto_kmodcov/build.sh build/kmodcov <release>` and
`make -C module KDIR=/lib/modules/<release>/build`. A kernel built by another
compiler, gcc 12 and later among them, also needs that compiler's flags:
[Another kernel, ISA or compiler](kmodcov-reference.md#another-kernel-isa-or-compiler).

Check the module's own `vermagic` the same way before it ships anywhere:
`modinfo -F vermagic module/qs_wordcount.ko` names the release it was built
for. Only the library's `.ko` carries `modinfo -F version`:
`<otto version>+kmodcov<n>`, naming the otto that exported the sources and the
interface they implement — the consumer's own `.ko` carries no such stamp, and
otto never looks for one there, only on the kmodcov dev tool's own artifact
(see [Getting the library](#getting-the-library) above for what otto checks).

## Declaring the module and its library

The two live in different seams. The consumer is an ordinary `kmod` product
with `coverage: 'module'`:

```{literalinclude} ../../../examples/quickstart-kmod/.otto/products.jsonnet
:language: jsonnet
:caption: .otto/products.jsonnet
```

The library is a dev-tool entry of kind `kmodcov` — project tooling
nothing measures, one entry per kernel, pointed at the hosts running it by its
`match` table. A project declares it only when one of its modules sets
`coverage: 'module'`:

```{literalinclude} ../../../examples/quickstart-kmod/.otto/dev_tools.jsonnet
:language: jsonnet
:caption: .otto/dev_tools.jsonnet
```

otto loads the library on demand, at the consumer's own `install`, when it
is not already resident — so an `install-tools` before the run costs
nothing, and nothing depends on declaration order. Both halves of the
binding are checked at lab load: a host carrying a `coverage: 'module'`
product with no matching `kmodcov` entry is refused, naming the products, the
host and the kind, and so is a host matching two of them. What each
teardown verb does to the library:

| Verb | The library |
|---|---|
| `otto run uninstall` | stays loaded; only the products come off |
| `otto run cleanup` | unloaded after the products, the order dev tools always come down in |
| `otto run uninstall-tools` | unloaded on its own, products left in place; the kernel refuses while a loaded module still uses it |

`qs_wordcount` sets `coverage: 'module'` and keeps the default `cov_dir`,
`/tmp/qs_wordcount`, for `otto_kmodcov` to write under. A module built with
the sentinel/macro snippet above refuses to load without that `cov_dir=`
argument — `KMODCOV_INIT()` returns `-EINVAL` — so `coverage: 'none'` on
such a module, or a manual `insmod`, fails with a message only the kernel log
shows ([Building](#building) reads it). See
{doc}`../../../configuration/declared-products-tools` for every parameter
these kinds take — this page only walks the build the params point at.

(kmod-teardown-ensure)=
### Unloading in a test, and putting it back

A test that unloads its module in its own teardown — which is how the exit
routine's counters reach the run ({ref}`kmod-init-coverage`) — leaves the
module uninstalled after the run; the library stays loaded
([above](#declaring-the-module-and-its-library)). Two things put the module
back, and a coverage run wants the second. `otto run install --ensure`
({doc}`../../run/defaults`) installs it again, for work outside a coverage
run: before `otto test --cov`, a loaded module loses its init routine
({ref}`kmod-init-coverage`). For a coverage run, leave the module unloaded
and mark the test `@pytest.mark.ensure("installed")`
([Declaring lab state](../../../setup/test-reference.md#declaring-lab-state-the-ensure-marker)):
it converges the lab after the pre-run reset. Either one loads the library
on demand, at the module's own `install`. The
{doc}`kernel-module track <../../../setup/tracks/kmod>` runs both halves.

A module that is still resident is skipped by every install
(`<name>: skipped — already installed`): nothing is loaded again, so its init
routine does not run again. To rerun the init routine, unload the module
first (`otto run uninstall`, or the test's own teardown), then install.

## Collecting and reporting

Run the tests with coverage on, then report the run:

```bash
otto --lab <lab> test --cov
otto --lab <lab> cov report <run dir>
```

[What the report shows](kmodcov-reference.md#what-the-report-shows) explains
the module's report, and {doc}`../../../setup/tracks/kmod` reports one module
across all three tiers.
