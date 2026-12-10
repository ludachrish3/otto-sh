# Kernel-module track: a loadable module

*Tutorial.*

Build, load and test a Linux kernel module with otto, ending with one coverage
report and a custom metric. For user-space command-line tools instead, see
{doc}`shell`.

## What you will build

This {term}`track` takes a small kernel module, `qs_wordcount`, from source
to a coverage report. The module is a word counter: you write a line to its
`line` parameter and read the count back from its `words` parameter.

By the end you will have:

- built the module for one Linux host, and loaded it there with
  `otto run install`;
- run end-to-end tests against the loaded module, and unit tests of its logic
  on your build machine;
- written to the module by hand and recorded that session;
- produced one coverage report that combines three
  {term}`tiers <coverage tier>`: the end-to-end tests, the unit tests and the
  session by hand;
- charted a custom metric while the module runs, and driven the module with
  command-line flags of your own.

The track does two separate things, and only the first is needed to manage a
kernel module with otto:

1. **The module as a product.** One `[[products]]` entry lets otto load the
   module, unload it and run tests against it ([The module is a
   product](#the-module-is-a-product)). A module of your own declares it with
   `kind = "kmod"`. That needs no coverage and no library from otto.
2. **Coverage for the module, which is optional.** This track collects it with
   `otto_kmodcov`, a small helper module otto ships for hosts whose kernel has
   no gcov of its own, which is most production and distribution kernels. A
   module with no coverage never needs `otto_kmodcov`, and neither does one on
   a kernel that has its own gcov ([Optional: coverage with
   `otto_kmodcov`](#optional-coverage-with-otto_kmodcov)).

The steps that exist only for `otto_kmodcov` are marked as such, so you can
tell which ones a module of your own would skip.

The track takes these steps, in this order:

1. [Get the example](#get-the-example) and point it at your host.
2. [Declare the module as a product](#the-module-is-a-product).
3. [Add the coverage library](#optional-coverage-with-otto_kmodcov)
   (optional).
4. [Set up the project](#set-up-the-project).
5. [Build the module](#build-the-module).
6. [Install it](#install-the-module).
7. [Review the end-to-end tests](#review-the-end-to-end-tests).
8. [Run the unit tests](#run-the-unit-tests).
9. [Collect coverage](#coverage) from all three tiers and report it
   (optional).
10. [Chart a custom metric](#monitoring).
11. [Drive the module with your own flags](#options).
12. [Clean up](#clean-up).

## What you need

- **A Linux host you can reach over SSH, where your login can use `sudo`.**
  otto loads and unloads modules with `sudo insmod` and `sudo rmmod` unless
  the login is root, and answers `sudo`'s prompt with the login's password
  from `lab.json` ({doc}`../../cli/host/capabilities/privilege`).
- **On the build machine, the kernel headers for the release the host runs**
  (`uname -r` on the host): `linux-headers-<release>` on Debian and Ubuntu. A
  module loads only into the release it was built for. This track builds with
  the build machine's own toolchain, so the build machine and the host must
  also share an architecture; a cross build is on [Another kernel, ISA or
  compiler](../../cli/cov/instrumenting/kmodcov-reference.md#another-kernel-isa-or-compiler).
- **Build tools:** `make`, gcc and `modinfo` (the `kmod` package on Debian and
  Ubuntu) for the module, and CMake 3.24 or newer, g++ and git for the
  unit tests and the report. [Coverage's
  prerequisites](../../cli/cov/index.md#prerequisites) list what the coverage
  commands need there.
- **GoogleTest**, installed (`libgtest-dev` on Debian and Ubuntu) or
  downloaded by the build. If the build machine is offline, install it first;
  {doc}`../../installation` covers installing otto itself offline.
- **The shared setup done:** {doc}`../shared-setup`.

## Get the example

Download {download}`quickstart-kmod.tar.gz </_static/generated/examples/quickstart-kmod.tar.gz>`
and unpack it:

```console
$ tar xzf quickstart-kmod.tar.gz && cd quickstart-kmod
```

`lab_data/lab.json` declares one host, `dut`, with a placeholder address and
login. Replace them with your host's, the same edit as [one host, written
inline](../shared-setup.md#one-host-written-inline).

## The module is a product

A **product** is something your project builds and installs on a lab host. A
kernel module is a product of `kind = "kmod"`. The example's entry names a
class of its own instead, `QsWordcount`, which is the kmod kind with one
addition: a flag passed to `insmod` ([Options](#options)). A module of your
own declares `kind = "kmod"` in its place, and the rest of the entry is the
same:

```{literalinclude} ../../examples/quickstart-kmod/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin product"
:end-before: "# doc: end product"
```

- `artifact` is the `.ko` file your build produces.
- `match` puts the module on the host whose id is `dut`
  ([Matching](../../configuration/declared-products-tools.md#matching)).
- `stage_dir` is optional: it is the directory on the host the `.ko` is
  copied to before the `insmod`.

With those, `otto run install` loads the module with `insmod`,
`otto run uninstall` unloads it with `rmmod`, and tests run against it.
{doc}`../../configuration/declared-products-tools` documents every field. A
module whose install needs one more step (a file copied beside it, say)
subclasses `KmodProduct`; {ref}`customize-kmod-product` is a worked example.

Only the last line, `coverage`, is about coverage, and it is optional. A
module of your own that you do not measure leaves it out, and then nothing on
this page that names `otto_kmodcov` applies to it: no library to build, no
`[[dev_tools]]` entry, and no change to the module's sources. The example's
own module is different: its sources are instrumented for `otto_kmodcov`, so
it loads only with the coverage setup below.

## Optional: coverage with `otto_kmodcov`

```{admonition} Optional
:class: note

This section is optional. You need `otto_kmodcov` only when you want coverage
for the module **and** the host's kernel cannot provide a gcov tree in debugfs
(`/sys/kernel/debug/gcov`), as on most production and distribution kernels.
Managing a module with otto never needs it.
```

A `kmod` product's `coverage` field takes one of three values:

| Value      | Use it for                                                  |
|------------|-------------------------------------------------------------|
| `"none"`   | the default: a module you do not measure                    |
| `"kernel"` | a host whose kernel keeps the counters itself, with no `otto_kmodcov` |
| `"module"` | a host whose kernel does not, which is where `otto_kmodcov` comes in |

[Choosing a method](../../cli/cov/instrumenting/kernel-modules.md#choosing-a-method)
compares the three and shows how to check a host.

`otto_kmodcov` is a convenience otto ships so that coverage works on any
kernel. It is a small kernel module that does, for your module alone, what
the kernel's own gcov would have done. This track uses it because it works on
a stock host with no rebuilt kernel. The example's module is written for it,
so on this track you do the steps below. The rest of this section is needed
only for `coverage = "module"`.

### Scaffold the library

The example does not carry the library. Scaffold it into the project, then
copy the starter's two sentinel files beside the module:

```console
$ otto init --kmodcov --path .
$ cp third_party/otto_kmodcov-consumer/kmodcov_begin.c third_party/otto_kmodcov-consumer/kmodcov_end.c module/
```

```{literalinclude} ../../examples/captures/qs-kmod-init.txt
:language: text
```

The module's `Kbuild` links the two sentinels first and last, so the library
can find the module's coverage constructors between them ([The `module`
method](../../cli/cov/instrumenting/kernel-modules.md#the-module-method-otto_kmodcov)).
The captures' paths are the docs build's, under `/tmp/otto-gs`; yours are
your own. When to use `otto cov kmodcov export` instead, and how otto checks
that the library matches it, is on [Getting the
library](../../cli/cov/instrumenting/kernel-modules.md#getting-the-library).

### Declare the library

The library is declared as a {term}`dev tool`, which is project tooling that
nothing measures. The example already declares it, so `init` adds nothing to
the settings:

```{literalinclude} ../../examples/quickstart-kmod/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin library"
:end-before: "# doc: end library"
```

otto loads the library by itself when the module installs. [Declaring the
module and its
library](../../cli/cov/instrumenting/kernel-modules.md#declaring-the-module-and-its-library)
explains how the two bind.

## Set up the project

Make the project a git repository and tell your shell where it is. If git
asks who you are, set `git config user.name` and `git config user.email`
first:

```console
$ git init && git add -A && git commit -m "quickstart-kmod"
$ export OTTOPATH=$PWD
$ export OTTO_XDIR=~/otto-runs
```

The project is a git repository because coverage records the commit each run
measured. `OTTOPATH` tells otto where the project is, and `OTTO_XDIR` is
where each otto command writes its output directory
({ref}`invocation-output-directory`).

Check that otto reaches your host, as in {ref}`the shared setup's first
success <shared-setup-first-success>`.

```{important}
**Probe `dut` once and paste the pin it prints into its entry in
`lab_data/lab.json`:** `otto --lab example_lab host dut probe`. Unpinned, each
otto command that needs the host's userland probes it again.
{doc}`../../configuration/lab/probing-hosts` shows what the pin looks like and
where it goes. Then commit the change: `git commit -am "pin dut"`.
```

## Build the module

Build the coverage library, then the module against it:

```console
$ third_party/otto_kmodcov/build.sh build/kmodcov
$ make -C module
```

The first command, `build.sh`, exists only for `coverage = "module"`. A
module with no coverage, or with the kernel's own gcov, skips it and is built
by its own `make` alone.

Both commands build for the kernel the build machine runs. If your host runs
another release, install that release's headers and name it:
`third_party/otto_kmodcov/build.sh build/kmodcov <release>`, then
`make -C module KDIR=/lib/modules/<release>/build`.

The module is one file of kernel code and one of plain C:

```{literalinclude} ../../examples/quickstart-kmod/module/qs_main.c
:language: c
:caption: module/qs_main.c
```

A line written to the `line` parameter is counted by `qs_count_words`, and
the count is read back from `words`. The three `KMODCOV_` macros are the
module's coverage instrumentation for `otto_kmodcov`; a module with no
coverage has none of them. {doc}`../../cli/cov/instrumenting/kernel-modules`
explains the instrumentation: the `Kbuild` and `Makefile` beside these files,
the two sentinel objects, and the macros. kbuild builds the module in place
with absolute paths, which is all {ref}`the one build requirement
<coverage-build-requirement>` asks.

The build writes only files the example's `.gitignore` lists, so the git
repository stays clean. `otto init` writes no `.gitignore`, so in a project
of your own add the build's lines yourself:

```{literalinclude} ../../examples/quickstart-kmod/.gitignore
:language: text
:caption: .gitignore
```

## Install the module

### Preview the install

The dry run contacts no host:

```console
$ otto --lab example_lab -n run install
```

```{literalinclude} ../../examples/captures/qs-kmod-install-dry.txt
:language: text
```

The lab-wide commands log `fleet of interest: 1 of 2 lab hosts`, although the
lab declares only `dut`. The second host is otto's {ref}`built-in local host
<overview-local-host>`, which lab-wide commands leave out.

### Load the module

```console
$ otto --lab example_lab run install
```

```{literalinclude} ../../examples/captures/qs-kmod-install.txt
:language: text
```

otto copied `qs_wordcount.ko` to the host, then copied and loaded
`otto_kmodcov` first, because the module sets `coverage = "module"`, and
finally loaded the module itself. A module with no coverage installs with the
one `insmod` of its own `.ko`.

:::{admonition} Check your work
:class: tip

Run `otto --lab example_lab run status`. It reports the project installed. A
second `otto run install` passes over the loaded module as already installed.
:::

## Review the end-to-end tests

The tests write to the module on `dut` through one helper:

```{literalinclude} ../../examples/quickstart-kmod/pylib/quickstart_kmod/wordcount.py
:language: python
:caption: pylib/quickstart_kmod/wordcount.py
```

```{literalinclude} ../../examples/quickstart-kmod/tests/test_wordcount.py
:language: python
:caption: tests/test_wordcount.py
```

- [`ensure("installed")`](../test-reference.md#declaring-lab-state-the-ensure-marker)
  loads the module before the first test when it is not loaded.
- The class's teardown unloads the module, so the counters of its exit
  routine reach the run. That leaves the module uninstalled, and the
  [Coverage](#coverage) step puts it back ({ref}`kmod-teardown-ensure`).

Both act on more than this module. `get_host("dut").uninstall()` takes every
product on `dut` off, and `ensure("installed")` on a partially installed lab
uninstalls every product in the lab before it installs ({ref}`--recover-partial
<recover-partial>`). Here the module is the only product, so the two are the
same. In a project with other products, see {ref}`several-products`.

## Run the unit tests

`wordcount.c` includes no kernel header and no C library header, so the same
file builds into the module and into a GoogleTest binary on the build
machine. Keeping a module's logic in files like it is what lets it be unit
tested:

```{literalinclude} ../../examples/quickstart-kmod/module/wordcount.c
:language: c
:caption: module/wordcount.c
```

```{literalinclude} ../../examples/quickstart-kmod/tests/unit/test_wordcount.cpp
:language: cpp
:caption: tests/unit/test_wordcount.cpp
```

```{literalinclude} ../../examples/quickstart-kmod/tests/unit/CMakeLists.txt
:language: cmake
:caption: tests/unit/CMakeLists.txt
```

Build and run them:

```console
$ cmake -S . -B build && cmake --build build
$ ./build/tests/unit/unit_tests
```

```{literalinclude} ../../examples/captures/qs-kmod-unit.txt
:language: text
```

The first line names the GoogleTest the build used, so its path can differ
from yours. The run's counters stay in `build/`, where the report reads them
as the unit tier.

## Coverage

This step is optional too: it collects and reports the coverage that the
setup above made possible. A module with no coverage skips it and goes on to
[Monitoring](#monitoring).

The project declares three tiers:

```{literalinclude} ../../examples/quickstart-kmod/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin coverage"
:end-before: "# doc: end coverage"
```

`hosts` selects the lab hosts coverage walks, here `dut` ({ref}`[coverage]
hosts <coverage-configuration>`).

Collect the tiers in the order below. {doc}`../../cli/cov/three-tiers`
explains the order, and {doc}`../../cli/cov/report` the rules the report
applies.

### Zero the counters

Zero the module's counters on the host ({doc}`../../cli/cov/clean`):

```console
$ otto --lab example_lab cov clean
```

### Write to the module by hand

Write two lines to the module. The write needs root, so `--sudo` runs it,
inside `sh -c` so that the redirection is root's too:

```console
$ otto --lab example_lab host dut exec --sudo 'sh -c "echo by hand > /sys/module/qs_wordcount/parameters/line; echo once more > /sys/module/qs_wordcount/parameters/line"'
```

```{literalinclude} ../../examples/captures/qs-kmod-manual-run.txt
:language: text
```

### Record the session as the manual tier

Fetch the counters and record them under a ticket. otto asks the loaded
module to dump its counters, then fetches them:

```console
$ otto --lab example_lab cov get --tier manual --ticket QS-1 --tester-name docs --tester-email docs@example.invalid
```

```{literalinclude} ../../examples/captures/qs-kmod-cov-get-manual.txt
:language: text
```

The `skipped` line counts a kernel header the module inlined, which is not
the project's source; only `qs_main.c` and `wordcount.c` are measured ([what
the report
shows](../../cli/cov/instrumenting/kmodcov-reference.md#what-the-report-shows)).

`--tester-name` and `--tester-email` record who did the testing. Leave them
out to record your own login and git email ({doc}`../../cli/cov/get`).

The module was loaded before `otto cov clean` zeroed it, so this tier shows
its init routine as not run ({ref}`kmod-init-coverage`). `otto cov get` wrote
the capture under `.otto/coverage/manual/`. Commit it:

```console
$ git add .otto/coverage/manual && git commit -m "manual coverage QS-1"
```

This commit comes before the end-to-end run because a report only takes an
end-to-end capture taken at `HEAD` ({ref}`the report's commit rule
<coverage-capture-commit>`). Commit any other change you want, settings
included, before the end-to-end run too: a commit after it makes `cov report`
refuse that run's capture.

### Unload the module

The end-to-end run zeroes every counter before its first test, the same way,
so a module still loaded from the install would lose its init routine there
too. Unload it first with [`otto run uninstall`](../../cli/run/defaults.md),
which takes off every product in the lab, here only the module:

```console
$ otto --lab example_lab run uninstall
```

```{literalinclude} ../../examples/captures/qs-kmod-uninstall.txt
:language: text
```

The test's `ensure("installed")` then loads the module after the zeroing. So
the module comes off twice, once for each of its two routines: here, before
the run, so its init routine counts, and after the last test, in the test
class's teardown, so its exit routine counts ({ref}`kmod-init-coverage`).

### Run the end-to-end tests with coverage

Run the tests with coverage on, into a directory of your choosing.
`--no-random` keeps the test order stable, so your log reads like this one:

```console
$ otto --lab example_lab test --cov --cov-dir ~/otto-runs/quickstart-kmod/e2e --no-random TestWordcount
```

```{literalinclude} ../../examples/captures/qs-kmod-test-cov.txt
:language: text
```

The summary reads `3 passed`. `--cov-dir` refuses a run whose `cov/` is not
empty, so a second run adds `--overwrite-cov-dir` or names a new directory
({ref}`coverage-cov-dir`).

### Put the module back

The teardown unloaded the module, so the lab is no longer installed
([Reading `status`](../../cli/run/defaults.md#reading-status)):

```console
$ otto --lab example_lab run status
```

```{literalinclude} ../../examples/captures/qs-kmod-status.txt
:language: text
```

Put it back, so the lab reads installed for whatever you do next. The report
below reads the module's local build and does not need it loaded. The lab is
uninstalled, so `--ensure` installs it; on a partially installed lab it would
first uninstall every product in the lab ({ref}`--recover-partial
<recover-partial>`):

```console
$ otto --lab example_lab run install --ensure
```

```{literalinclude} ../../examples/captures/qs-kmod-install-ensure.txt
:language: text
```

### Report all three tiers

The unit run's counters are already in `build/`. Report all three tiers
({doc}`../../cli/cov/report`):

```console
$ otto --lab example_lab cov report ~/otto-runs/quickstart-kmod/e2e --dir ~/otto-runs/quickstart-kmod/report
```

```{literalinclude} ../../examples/captures/qs-kmod-report.txt
:language: text
```

The unit tier keeps only the module's own sources, `wordcount.c` here
({ref}`what the unit report counts <coverage-unit-filter>`). The `Sources:`
line shows that the report also loaded the end-to-end and manual captures.

:::{admonition} Check your work
:class: tip

The report ends with `Coverage: 96.0% overall (2 files)`. Open
`~/otto-runs/quickstart-kmod/report/index.html` to see all three tiers, and
which one covered each line of `qs_main.c` and `wordcount.c`, the init and
exit routines included, from the end-to-end run.
:::

## Monitoring

otto's monitor charts metrics from lab hosts while your tests run. The
project's own code adds one metric to it: the module's size as
`/proc/modules` reports it.

Three settings keys make the project's Python code available
({doc}`../../configuration/settings`):

```{literalinclude} ../../examples/quickstart-kmod/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin libs"
:end-before: "# doc: end libs"
```

- `libs` puts `pylib` on the import path.
- `init` names the package otto imports at startup, the project's init
  module.
- `tests` is where `otto test` finds the project's tests.

The init module defines the metric as a parser:

```{literalinclude} ../../examples/quickstart-kmod/pylib/quickstart_kmod/__init__.py
:language: python
:caption: pylib/quickstart_kmod/\_\_init\_\_.py
:end-before: "# doc: begin option-registrations"
```

The rest of the init module registers the project's options classes and
defines two instructions; see [Options](#options).

```{literalinclude} ../../examples/quickstart-kmod/tests/test_monitoring.py
:language: python
:caption: tests/test_monitoring.py
```

The test monitors the lab's Unix hosts, here only `dut`
({doc}`../selecting-hosts`).

Run it. `--no-cov` keeps coverage out of this run, because plain `otto test`
turns coverage on by itself when it finds instrumented products
({ref}`coverage-tristate`):

```console
$ otto --lab example_lab test --no-cov --no-random TestMonitoring
```

```{literalinclude} ../../examples/captures/qs-kmod-monitor.txt
:language: text
```

{doc}`../../extend/custom-parsers` covers project-level parsers, and
{doc}`../../cli/monitor/live` covers watching a lab live.

## Options

A project adds command-line flags of its own to otto's commands by declaring
options classes. This project declares four, one of each kind
([Options](../shared-setup.md#options)), and each one drives the module on
`dut`:

```{literalinclude} ../../examples/quickstart-kmod/pylib/quickstart_kmod/options.py
:language: python
:caption: pylib/quickstart_kmod/options.py
:start-after: "# doc: begin option-kinds"
:end-before: "# doc: end option-kinds"
```

| Class              | Flag            | Offered by                 |
|--------------------|-----------------|----------------------------|
| `KmodOptions`      | `--kmod-line`   | every otto command         |
| `KmodSuiteOptions` | `--kmod-rounds` | `otto test`                |
| `KmodRunOptions`   | `--kmod-json`   | every `otto run` instruction |
| `KmodCountOptions` | `--kmod-text`   | `otto run kmod-count` only |

### Pass a flag to the module as it loads

`--kmod-line` is a line the module counts as it loads. Its `Field` pattern
refuses a double quote before anything runs ([Validating
fields](../options-classes.md#validating-fields)). The product's class passes
it to `insmod` as the module's `line` parameter:

```{literalinclude} ../../examples/quickstart-kmod/pylib/quickstart_kmod/products.py
:language: python
:caption: pylib/quickstart_kmod/products.py
:start-after: "# doc: begin product-class"
:end-before: "# doc: end product-class"
```

`QsWordcount` runs the kind's own `install` and `plan` on a copy of the
product whose `params` end with the line, so the kind still adds the
`cov_dir` parameter coverage needs. `KmodOptions` is registered for every
command because `install` runs under more than one ([Which commands run which
hook](../options-advanced.md#which-commands-run-which-hook)). The dry run
shows the parameter:

```console
$ otto --lab example_lab -n run install --kmod-line "one two three"
```

```{literalinclude} ../../examples/captures/qs-kmod-options-dry.txt
:language: text
```

`otto run install` skips a module that is already loaded, so a new
`--kmod-line` needs the module unloaded first:

```console
$ otto --lab example_lab run uninstall
$ otto --lab example_lab run install --kmod-line "one two three"
```

```{literalinclude} ../../examples/captures/qs-kmod-options-install.txt
:language: text
```

### Read and write the loaded module from instructions

The init module registers the classes by name, and defines two instructions
that drive the module. Both read `--kmod-json`; only `kmod-count` takes
`--kmod-text`:

```{literalinclude} ../../examples/quickstart-kmod/pylib/quickstart_kmod/__init__.py
:language: python
:caption: pylib/quickstart_kmod/\_\_init\_\_.py
:start-after: "# doc: begin option-registrations"
:end-before: "# doc: end option-registrations"
```

Read what the module counted when it loaded, as JSON:

```console
$ otto --lab example_lab run kmod-words --kmod-json
```

```{literalinclude} ../../examples/captures/qs-kmod-options-words.txt
:language: text
```

The module counted the three words of the `--kmod-line` it loaded with.

Write a line of your own to the loaded module:

```console
$ otto --lab example_lab run kmod-count --kmod-text "one two"
```

```{literalinclude} ../../examples/captures/qs-kmod-options-count.txt
:language: text
```

`--kmod-text` belongs to `kmod-count` alone: `otto run kmod-words --kmod-text
x` stops with `No such option`.

### Read a flag in a test

A test reads the `otto test` class:

```{literalinclude} ../../examples/quickstart-kmod/tests/test_option_kinds.py
:language: python
:caption: tests/test_option_kinds.py
```

```console
$ otto --lab example_lab test --no-cov --no-random --kmod-rounds 2 TestOptionKinds
```

```{literalinclude} ../../examples/captures/qs-kmod-options-test.txt
:language: text
```

Its `ensure("installed")` loads the module when it is not loaded, and that
load passes `--kmod-line` too. {doc}`../options-classes` explains each way to
read a value.

## Clean up

```console
$ otto --lab example_lab run cleanup
```

This project has no docker stack, so this one command is the whole
{ref}`teardown-recipe`. It unloads the module, then `otto_kmodcov`, which is
on the host only because this track's module uses it for coverage. What comes
off, and in which order, is in [Declaring the module and its
library](../../cli/cov/instrumenting/kernel-modules.md#declaring-the-module-and-its-library).

:::{warning}
`cleanup` acts on the whole lab, not only this project: it also resets every
impairment and removes every otto {term}`tunnel` in it. On a lab you share,
add the flags the recipe gives.
:::

## Next steps

- {doc}`../../cli/cov/instrumenting/kernel-modules`: instrumenting a module
  of your own, and building for another kernel or compiler.
- {doc}`shell`: the shell track, for command-line tools.
- {doc}`../writing-tests`: tests of your own.
