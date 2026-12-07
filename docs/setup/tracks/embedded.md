# Embedded track: a Zephyr extension

*Tutorial.*

Build, load and test a loadable extension on a Zephyr board over its console,
ending with one coverage report. For a program on a Linux host instead, see
{doc}`shell`.

## What you will build

This {term}`track` takes a small loadable extension for a Zephyr board from
source to a coverage report. The extension, `mathops`, is a clamp-and-divide
library compiled with coverage. Zephyr's LLEXT subsystem loads it into a
running image, and its shell lets you call the extension's exported
functions.

By the end you will have:

- built the extension with its own coverage runtime;
- loaded it onto the board over the board's console with `otto run install`;
- run end-to-end tests on the board, and unit tests of its logic on your
  build machine;
- called a function by hand and recorded that session;
- produced one coverage report that combines all three
  {term}`tiers <coverage tier>`: the end-to-end tests, the unit tests and the
  call made by hand;
- driven the extension with command-line flags of your own.

The track takes these steps, in this order:

1. [Get the example](#get-the-example).
2. [Point the example at your board](#point-the-example-at-your-board).
3. [Add the coverage runtime](#add-the-coverage-runtime).
4. [Build the extension](#build-the-extension).
5. [Declare the extension](#declare-the-extension) and install it.
6. [Review the end-to-end tests](#review-the-end-to-end-tests).
7. [Run the unit tests](#run-the-unit-tests).
8. [Collect coverage](#coverage) from all three tiers and report it.
9. [Drive the extension with your own flags](#options).
10. [Clean up](#clean-up).

## What you need

- **A Zephyr 3.7 west workspace and the Zephyr SDK 0.16.8**, which carries
  GCC 12.2: this track's captures were recorded on that pair. On another
  Zephyr or SDK version, the report's `gcov` must come from the same GCC as
  the build ({ref}`Toolchain for embedded coverage
  <coverage-embedded-toolchain>`).
- **A base image you can build and flash**, with LLEXT and its shell loader
  enabled, and with the shell buffer and heap sized for the extension
  ({ref}`Operational notes <coverage-embedded-operational-notes>`). The
  captures' board has `CONFIG_SHELL_CMD_BUFF_SIZE=81920`,
  `CONFIG_LLEXT_SHELL_MAX_SIZE=65536` and `CONFIG_LLEXT_HEAP_SIZE=128` (that
  last one in KB): room for a stripped extension of about 32 KB, whose
  `load_hex` line is twice that.
- **In that image, the kernel symbols the extension links against.** This
  extension's only undefined symbol is `printk`.
- **A console otto can reach:** a telnet server in front of the board's UART,
  such as `ser2net`, a console appliance or QEMU's `-serial telnet:`. The
  example's lab is written for that. A board that serves its own shell over
  telnet is reached at its `ip` with the `telnet` term instead
  ({doc}`../../configuration/host-options`).
- **On the build machine:** git, and CMake 3.24 or newer, and g++ for the
  unit tests and the report. [Coverage's
  prerequisites](../../cli/cov/index.md#prerequisites) list what the coverage
  commands need there.
- **GoogleTest**, installed (`libgtest-dev` on Debian and Ubuntu) or
  downloaded by the build. If the build machine is offline, install it first;
  {doc}`../../installation` covers installing otto itself offline.
- **The shared setup done:** {doc}`../shared-setup`.

Building the toolchain, the workspace and the base image is out of scope for
this track; it starts from a board that already runs one.

## Get the example

Download {download}`quickstart-embedded.tar.gz </_static/generated/examples/quickstart-embedded.tar.gz>`
and unpack it:

```console
$ tar xzf quickstart-embedded.tar.gz && cd quickstart-embedded
```

Make the project a git repository and tell your shell where it is. If git
asks who you are, set `git config user.name` and `git config user.email`
first:

```console
$ git init && git add -A && git commit -m "quickstart-embedded"
$ export OTTOPATH=$PWD
$ export OTTO_XDIR=~/otto-runs
```

The project is a git repository because coverage records the commit each run
measured. `OTTOPATH` tells otto where the project is, and `OTTO_XDIR` is
where each otto command writes its output directory
({ref}`invocation-output-directory`).

## Point the example at your board

`lab_data/lab.json` declares two placeholder hosts: the board, `dut`, and the
console server in front of its UART, `console`:

```{literalinclude} ../../examples/quickstart-embedded/lab_data/lab.json
:language: json
:caption: lab_data/lab.json
```

`filesystem` and `loader` are the {doc}`embedded-only fields
<../../configuration/lab/hops-and-embedded>`. `console_options` belongs to the
{ref}`console term <console-term>`, and `toolchain` to the
{doc}`coverage toolchain <../../configuration/lab/coverage-toolchain>`. The
others are {doc}`host fields <../../configuration/lab/host-fields>`.

Replace these fields with your own:

- **On `console`, `ip` and `creds`:** the server's address, and a login otto
  can open SSH with. otto reaches the console port from inside the server, so
  a port that only listens on the server's loopback works. For a console
  server with no SSH (a console appliance, or ser2net or QEMU on a machine
  without sshd), drop the `creds` and set the board's `console_options.dial`
  to `"direct"`; otto then connects to the port over TCP ({ref}`console-term`).
- **On `dut`, `console_options.server` and `console_options.port`:** `server`
  names that server's host, `console`, and `port` is the board's telnet port
  on it. The example declares no login, which suits a shell with none; a
  console that asks for one has the `login` options on the same page.
- **On `dut`, `ip`:** the board's own address. Over a console, otto does not
  use it to reach the board, but it still addresses the board for anything
  that reaches it over its own network
  ({doc}`../../configuration/lab/host-fields`).
- **On `dut`, `toolchain.sysroot` and `toolchain.gcov`:** the SDK's
  cross-`gcov` that the report decodes counters with
  ({doc}`../../configuration/lab/coverage-toolchain` lists the fields; {ref}`Toolchain for embedded coverage
  <coverage-embedded-toolchain>` names them for a board).

`write_chunk_size` and `write_chunk_delay` pace a long line for the UART.
They are board tuning, so leave them alone until a load overruns the console
([Host options](../../configuration/host-options.md)).

The captures on this page were made through a {term}`hop`, so their log
lines show a connection to a local address. Your lab may need none; a console
otto reaches directly is declared without one, and
{doc}`../../configuration/lab/hops-and-embedded` covers the case that does.
In the captures' lab, `test4` is both the hop and the console server, so it is
the second host the dry run below lists, where yours lists `console`.

### Check that otto reaches the board

Before the long build, check that otto reaches your board's shell. The shared
setup's {ref}`first success <shared-setup-first-success>` does this for a
Unix host; on a Zephyr console, ask the LLEXT shell for its loaded extensions
instead:

```console
$ otto --lab example_lab host dut exec 'llext list'
```

On a freshly booted board the answer is the list's `| Name | Size |` header
with no rows under it.

```{important}
**When otto logs in to `console`, the Unix console server, over SSH, probe it
and paste the pin it prints into its entry in `lab_data/lab.json`:**
`otto --lab example_lab host console probe`. Unpinned, each otto command that
needs its userland probes it again. The board, `dut`, needs no userland pin.
{doc}`../../configuration/lab/probing-hosts` shows what the pin looks like and
where it goes. Then commit the change: `git commit -am "pin console"`.
```

## Add the coverage runtime

A Zephyr extension has no operating system underneath it to collect
coverage, so it carries its own coverage runtime: NASA's embedded-gcov, which
the extension's source includes.

### Clone embedded-gcov

Clone it at the commit otto's patch applies to:

```console
$ git clone https://github.com/nasa-jpl/embedded-gcov ~/embedded-gcov
$ git -C ~/embedded-gcov checkout 7cc670697d0b9fa23f7d22ed5f6776164d7732e2
```

### Scaffold otto's patch and the entry points

```console
$ otto init --embedded-gcov --path .
```

```{literalinclude} ../../examples/captures/qs-embedded-init.txt
:language: text
```

`init` wrote two things under `third_party/`: otto's patch for embedded-gcov,
and a starter for the entry points otto calls. The captures' paths are the
docs build's, under `/tmp/otto-gs`; yours are your own. The example already
declares `[coverage.embedded]` in `.otto/settings.toml`, so `init` adds
nothing there. To write the patch alone, or to refresh it from a newer otto,
use `otto cov embedded-gcov export DIR`.

### Apply the patch

```console
$ git -C ~/embedded-gcov apply "$PWD/third_party/embedded-gcov-patch/embedded-gcov-zephyr-gcc12plus.patch"
```

The stock runtime was written for GCC 11 and earlier and misbehaves on
GCC 12 and later, which is what Zephyr's SDK ships. Why, and what the patch
changes, is in {ref}`Vendoring embedded-gcov, and the modern-GCC patch
<coverage-embedded-vendoring>`.

### Keep generated files out of git

The example's `.gitignore` lists `third_party/`, because `init` writes there,
and the build's `build/`. `otto init` writes no `.gitignore`, so in a project
of your own add the example's lines:

```{literalinclude} ../../examples/quickstart-embedded/.gitignore
:language: text
:caption: .gitignore
```

The starter that `init` wrote under `third_party/` is a pristine copy to
restore from. The one you edit is the committed `ext/src/cov_entry.c`, which
holds the three entry points otto calls.

## Build the extension

One script builds the extension, reading its inputs from the environment:

```{literalinclude} ../../examples/quickstart-embedded/ext/build.sh
:language: bash
:caption: ext/build.sh
```

Set its inputs and run it:

- `BOARD` is the board your base image runs on, which the extension is built
  for. It defaults to `mps2_an385`, the board the captures were made on.
- `ZEPHYR_VENV`, if `west` lives in a Python virtual environment as Zephyr's
  getting-started guide sets it up, names it, and the script activates it.
- `OTTO` is optional and defaults to the `otto` on your `PATH`.

```console
$ export ZEPHYR_WORKSPACE=~/zephyrproject
$ export ZEPHYR_SDK_INSTALL_DIR=~/zephyr-sdk-0.16.8
$ export EMBEDDED_GCOV_DIR=~/embedded-gcov
$ export ZEPHYR_VENV=~/zephyrproject/.venv
$ export BOARD=mps2_an385
$ ext/build.sh
```

The extension is one translation unit: `ext.c` includes the entry-point
starter and the logic, and adds the wrappers that call it:

```{literalinclude} ../../examples/quickstart-embedded/ext/src/cov_entry.c
:language: c
:caption: ext/src/cov_entry.c
```

```{literalinclude} ../../examples/quickstart-embedded/ext/src/ext.c
:language: c
:caption: ext/src/ext.c
```

```{literalinclude} ../../examples/quickstart-embedded/ext/CMakeLists.txt
:language: cmake
:caption: ext/CMakeLists.txt
```

What the build does:

- It instruments only the extension, and the paths it records are absolute,
  which is all {ref}`the one build requirement <coverage-build-requirement>`
  asks.
- Its last step, `otto cov embedded-gcov finish`, strips the extension, since
  Zephyr's loader refuses the instrumented object as built. It also checks
  that the extension's gcov stamp matches the `.gcno` files under
  `--gcno-dir`, the extension's own object directory
  (`build/ext/CMakeFiles/mathops_llext_lib.dir`, named after the extension's
  CMake target). Without that check, a stale extension would report 0%
  minutes later. Why, and what to point `--gcno-dir` at for an extension of
  your own, is in {ref}`Post-build: strip, and guard the .gcno stamp
  <coverage-embedded-stamp-guard>`.

The build is incremental. West records the project's absolute path in
`build/ext`, so if you move the project directory, delete `build/ext` and
build again. The build writes only under `build/`, which the `.gitignore`
above lists, so the git repository stays clean.

## Declare the extension

The extension is a product of {term}`kind` `embedded`:

```{literalinclude} ../../examples/quickstart-embedded/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin declare"
:end-before: "# doc: end declare"
```

- `artifact` is the stripped extension the build produced.
- `call_after_load` names the functions otto calls right after loading it,
  here `cov_init`.
- `match` puts the product on the host whose id is `dut`
  ([Matching](../../configuration/declared-products-tools.md#matching)).

An extension that needs a step of its own (a call before the unload, say)
subclasses `EmbeddedProduct`; {ref}`customize-embedded-product` is a worked
example.

### Preview the install

The dry run contacts no board:

```console
$ otto --lab example_lab -n run install
```

```{literalinclude} ../../examples/captures/qs-embedded-install-dry.txt
:language: text
```

The `fleet of interest` line counts the hosts of the lab the captures were
made on. Yours counts your own, and leaves out otto's {ref}`built-in local
host <overview-local-host>`.

### Load the extension

```console
$ otto --lab example_lab run install
```

```{literalinclude} ../../examples/captures/qs-embedded-install.txt
:language: text
```

The install ran in three phases:

1. It asked the board which extensions are loaded (`llext list`). A loaded
   one is passed over as `skipped — already installed`; here the list was
   empty.
2. It loaded the extension over the console (`staged`).
3. It ran `cov_init`, which registers the extension's counters with the
   runtime, and reported the product `installed`.

{doc}`../../configuration/declared-products-tools` documents every field of
the entry.

:::{admonition} Check your work
:class: tip

Run `otto --lab example_lab host dut exec 'llext list'` again. The list now
has a row for `mathops`.
:::

## Review the end-to-end tests

The tests call the extension's exported functions through one helper,
`call_fn`:

```{literalinclude} ../../examples/quickstart-embedded/pylib/quickstart_embedded/__init__.py
:language: python
:caption: pylib/quickstart_embedded/\_\_init\_\_.py
:end-before: "# doc: begin option-registrations"
```

The package is also the project's init module (`init` in
`.otto/settings.toml`): the rest of it registers the project's options
classes and defines two instructions ([Options](#options)).

```{literalinclude} ../../examples/quickstart-embedded/tests/test_mathops.py
:language: python
:caption: tests/test_mathops.py
```

- `ensure("installed")` loads the extension before the first test when it is
  not loaded ([the `ensure`
  marker](../test-reference.md#declaring-lab-state-the-ensure-marker)).
- Each exported `op_*` function in `ext/src/ext.c` runs one path of the logic
  and prints its result for the test to read.
- The last test walks the lab's hosts by kind and finds only the board, not
  the console server ({doc}`../selecting-hosts`).

You run these tests, with coverage on, in the [Coverage](#coverage) step.

## Run the unit tests

`logic/mathops.c` includes no C library or Zephyr header, so the same file
builds into the extension and into a GoogleTest binary on the build machine.
Keeping the logic in files like it is what lets it be unit tested:

```{literalinclude} ../../examples/quickstart-embedded/logic/mathops.c
:language: c
:caption: logic/mathops.c
```

```{literalinclude} ../../examples/quickstart-embedded/tests/unit/test_mathops.cpp
:language: cpp
:caption: tests/unit/test_mathops.cpp
```

```{literalinclude} ../../examples/quickstart-embedded/tests/unit/CMakeLists.txt
:language: cmake
:caption: tests/unit/CMakeLists.txt
```

Build and run them:

```console
$ cmake -S . -B build && cmake --build build
$ ./build/tests/unit/unit_tests
```

```{literalinclude} ../../examples/captures/qs-embedded-unit.txt
:language: text
```

The first line names the GoogleTest the build used, so its path can differ
from yours. The counters stay in `build/tests`, where the report reads them
as the unit tier.

The unit binary compiles `logic/mathops.c` only. The `op_*` wrappers in
`ext/src/ext.c` run on the board alone, so only the end-to-end and manual
tiers reach them; the logic is the part all three tiers share.

## Coverage

The project declares three tiers:

```{literalinclude} ../../examples/quickstart-embedded/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin coverage"
:end-before: "# doc: end coverage"
```

- `system`, of kind `e2e`, holds what the end-to-end tests exercised.
- `manual`, of kind `manual`, holds what someone exercised by hand.
- `unit`, of kind `unit`, reads the unit tests' counters from `build/tests`
  only, never the extension's build.
- `[coverage.embedded] build_dir` says where the extension's `.gcno` files
  are.

`hosts` selects the lab hosts coverage walks, here the board ({ref}`[coverage]
hosts <coverage-configuration>`).

Collect the tiers in the order below. {doc}`../../cli/cov/three-tiers`
explains the order, and {doc}`../../cli/cov/report` the rules the report
applies.

### Zero the counters

Zero the extension's counters on the board ({doc}`../../cli/cov/clean`):

```console
$ otto --lab example_lab cov clean
```

### Call a function by hand

Call one function, as someone testing by hand would:

```console
$ otto --lab example_lab host dut exec 'llext call_fn mathops op_clamp_in'
```

```{literalinclude} ../../examples/captures/qs-embedded-manual-run.txt
:language: text
```

The function printed `op_clamp_in=7`, and its counters are now set in the
extension's memory on the board.

### Record the session as the manual tier

Fetch the counters and record them under a ticket. otto asks the loaded
extension to dump its counters over the console, then decodes them:

```console
$ otto --lab example_lab cov get --tier manual --ticket QS-1 --tester-name docs --tester-email docs@example.invalid
```

```{literalinclude} ../../examples/captures/qs-embedded-cov-get-manual.txt
:language: text
```

The `skipped` line counts the three embedded-gcov runtime sources the
extension includes, which are not the project's own.

`--tester-name` and `--tester-email` record who did the testing. Leave them
out to record your own login and git email ({doc}`../../cli/cov/get`).

The `capture.json` the output names is the run's own copy. A manual-tier
capture is also stored in the project, under `.otto/coverage/manual/`, which
the output does not print and `git status` now shows. That copy is the one
the report reads, so commit it:

```console
$ git add .otto/coverage/manual && git commit -m "manual coverage QS-1"
```

This commit comes before the end-to-end run because a report only takes an
end-to-end capture taken at `HEAD` ({ref}`the report's commit rule
<coverage-capture-commit>`).

### Unload the extension

The end-to-end run zeroes the counters before its first test. An extension
still loaded from the install would lose its `cov_init` line there, so unload
it first; the test's `ensure("installed")` then loads it again after the
zeroing:

```console
$ otto --lab example_lab run uninstall
```

```{literalinclude} ../../examples/captures/qs-embedded-uninstall.txt
:language: text
```

`uninstall` ({doc}`../../cli/run/defaults`) unloads until the board answers
"No such extension". It is safe to run when nothing is loaded, which is why
the second `llext unload` line is there.

Commit any other change now, your edits to `lab_data/lab.json` and
`.otto/settings.toml` included: a commit after the end-to-end run moves
`HEAD`, and the report then refuses its capture ({ref}`the report's commit
rule <coverage-capture-commit>`).

### Run the end-to-end tests with coverage

Run the tests with coverage on, into a directory of your choosing.
`--no-random` keeps the test order stable, so your log reads like this one:

```console
$ otto --lab example_lab test --cov --cov-dir ~/otto-runs/quickstart-embedded/e2e --no-random TestMathops
```

```{literalinclude} ../../examples/captures/qs-embedded-test-cov.txt
:language: text
```

The summary reads `5 passed`. The `No such extension mathops` line near the
top is the pre-run reset (`llext call_fn mathops cov_reset`) finding nothing
loaded. An extension that is not loaded has nothing to clear, so otto counts
that answer as a successful reset ({ref}`coverage-embedded-reset`). Then
`ensure("installed")` loaded the extension, the tests ran, and otto dumped
and collected the counters.

`--cov-dir` refuses a run whose `cov/` is not empty, so a second run adds
`--overwrite-cov-dir` or names a new directory ({ref}`coverage-cov-dir`).

### Report all three tiers

The unit run's counters are already in `build/`. Report all three tiers
({doc}`../../cli/cov/report`):

```console
$ otto --lab example_lab cov report ~/otto-runs/quickstart-embedded/e2e --dir ~/otto-runs/quickstart-embedded/report
```

```{literalinclude} ../../examples/captures/qs-embedded-report.txt
:language: text
```

The log names only the unit tier, the one the report captures itself from
the counters in `build/`. The end-to-end and manual captures are already
made, and the report loads them without a line each; the `Sources:` line and
the report's tier columns show all three.

The report reads below 100% because it includes `ext/src/cov_entry.c`, the
committed starter compiled into the extension, along with `logic/mathops.c`
and `ext/src/ext.c`. The unit tier keeps only the product's own sources,
`mathops.c` here ({ref}`what the unit report counts <coverage-unit-filter>`).

:::{admonition} Check your work
:class: tip

The report ends with `Coverage: 96.2% overall (3 files)`. Open
`~/otto-runs/quickstart-embedded/report/index.html` to see all three tiers,
and which one covered each line of `logic/mathops.c` and `ext/src/ext.c`.
:::

## Monitoring

This track has no monitoring step: the example's board declares no SNMP agent
and has no Unix shell, so `otto monitor` has nothing to read. For a board
that does run an agent, SNMP is how otto reads its metrics:
{doc}`../../configuration/lab/snmp` configures it, and
{doc}`../../cli/monitor/metrics` covers what the monitor does with the
readings.

## Options

A project adds command-line flags of its own to otto's commands by declaring
options classes. This project declares four, one of each kind
([Options](../shared-setup.md#options)), and each one drives the extension
on `dut`:

```{literalinclude} ../../examples/quickstart-embedded/pylib/quickstart_embedded/options.py
:language: python
:caption: pylib/quickstart_embedded/options.py
:start-after: "# doc: begin option-kinds"
:end-before: "# doc: end option-kinds"
```

| Class                  | Flag                 | Offered by                     |
|------------------------|----------------------|--------------------------------|
| `EmbeddedOptions`      | `--embedded-timeout` | every otto command             |
| `EmbeddedSuiteOptions` | `--embedded-rounds`  | `otto test`                    |
| `EmbeddedRunOptions`   | `--embedded-json`    | every `otto run` instruction   |
| `EmbeddedCallOptions`  | `--embedded-fn`      | `otto run embedded-call` only  |

`--embedded-timeout` is read by `call_fn`, the helper in [Review the
end-to-end tests](#review-the-end-to-end-tests), which passes it to
`dut.exec`. The class is registered for every command, but only `otto test`
and `otto run` reach the helper; other commands accept the flag and ignore
it. [Which commands run which
hook](../options-advanced.md#which-commands-run-which-hook) shows how a flag
reaches every command for real.

The init module registers the classes by name, and defines two instructions
that call the extension. Both read `--embedded-json`; only `embedded-call`
takes `--embedded-fn`:

```{literalinclude} ../../examples/quickstart-embedded/pylib/quickstart_embedded/__init__.py
:language: python
:caption: pylib/quickstart_embedded/\_\_init\_\_.py
:start-after: "# doc: begin option-registrations"
:end-before: "# doc: end option-registrations"
```

### Give an instruction its own flag

Call one exported function:

```console
$ otto --lab example_lab run embedded-call --embedded-fn op_div_zero
```

```{literalinclude} ../../examples/captures/qs-embedded-options-call.txt
:language: text
```

### Combine flags of different kinds

Check all four functions, with the result as JSON and a longer timeout:

```console
$ otto --lab example_lab run embedded-check --embedded-json --embedded-timeout 60
```

```{literalinclude} ../../examples/captures/qs-embedded-options-check.txt
:language: text
```

`--embedded-fn` belongs to `embedded-call` alone: `otto run embedded-check
--embedded-fn x` stops with `No such option`.

### Read a flag in a test

A test reads the `otto test` class:

```{literalinclude} ../../examples/quickstart-embedded/tests/test_option_kinds.py
:language: python
:caption: tests/test_option_kinds.py
```

```console
$ otto --lab example_lab test --no-cov --no-random --embedded-rounds 2 TestOptionKinds
```

```{literalinclude} ../../examples/captures/qs-embedded-options-test.txt
:language: text
```

{doc}`../options-classes` explains each way to read a value.

## Clean up

The end-to-end run left the extension loaded. `cleanup` unloads it and takes
the rest of what otto put on the lab off with it ([what `cleanup` takes off
the lab](../../cli/run/defaults.md#what-cleanup-takes-off-the-lab)):

```console
$ otto --lab example_lab run cleanup
```

:::{warning}
`cleanup` acts on the whole lab, not only this project: it also resets every
impairment and removes every otto {term}`tunnel` in it. On a lab you share,
add the flags {ref}`the teardown recipe <teardown-recipe>` gives.
:::

## Next steps

- {doc}`../../cli/cov/instrumenting/embedded`: instrumenting an extension of
  your own, and the toolchain behind this track.
- {doc}`../../cli/cov/instrumenting/embedded-reference`: the board's limits,
  and what install, collection and a reset do.
- {doc}`kmod`: the kernel-module track.
- {doc}`../writing-tests`: tests of your own.
