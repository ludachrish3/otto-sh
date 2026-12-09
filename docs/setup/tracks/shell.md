# Shell track: command-line tools

*Tutorial.*

Build command-line tools compiled with coverage, install and test them on one
Linux host, and end with one coverage report. For a kernel module instead, see
{doc}`kmod`; for tools in containers, see {doc}`docker`.

This {term}`track` builds a small project from end to end: a text library and two
command-line tools that use it, all compiled with coverage. You install the
tools on one Linux host, test them there and on the build machine, and end
with one coverage report that combines three {term}`tiers <coverage tier>` — the end-to-end tests,
the unit tests and a session by hand — plus a custom metric charted while the
tools run.

## You need

- A Linux host you can reach over SSH, with the same CPU architecture and C
  library as the machine you build on. The tools are built here and copied
  there.
- CMake 3.24 or newer, g++ and git on the build machine. [Coverage's
  prerequisites](../../cli/cov/index.md#prerequisites) list what the coverage
  commands need there.
- GoogleTest, installed (`libgtest-dev` on Debian and Ubuntu) or downloaded by
  the build. Offline, install it first; {doc}`../../installation` covers
  installing otto itself offline.
- The shared setup done: {doc}`../shared-setup`.

## Get the example

Download {download}`quickstart-shell.tar.gz </_static/generated/examples/quickstart-shell.tar.gz>`
and unpack it:

```bash
tar xzf quickstart-shell.tar.gz && cd quickstart-shell
```

`lab_data/lab.json` holds a placeholder host. Edit its address and
credentials to your host's, the same edit as [one host, written
inline](../shared-setup.md#one-host-written-inline). Then make the project a
git repository and tell your shell where it is. If git asks who you are, set
`git config user.name` and `git config user.email` first:

```bash
git init && git add -A && git commit -m "quickstart-shell"
export OTTOPATH=$PWD
export OTTO_XDIR=~/otto-runs
```

The project is a git repository because coverage records the commit a run
measured. Check that otto reaches your host, as in {ref}`the shared setup's
first success <shared-setup-first-success>`.

```{important}
**Probe `dut` once and paste the pin it prints into its entry in
`lab_data/lab.json`:** `otto --lab example_lab host dut probe`. Unpinned, each
otto command that needs the host's userland probes it again.
{doc}`../../configuration/lab/probing-hosts` shows what the pin looks like and
where it goes. Then commit the change: `git commit -am "pin dut"`.
```

## Build

```bash
cmake -S . -B build && cmake --build build
```

```{literalinclude} ../../examples/quickstart-shell/CMakeLists.txt
:language: cmake
:caption: CMakeLists.txt
```

The build has four parts:

- `src/textlib` — the text library, built in its own object directory.
- `src/wordcount` — the first tool. Its source is `main.cpp`, and it links
  the library.
- `src/shout` — the second tool. Its source is also `main.cpp`.
- `tests/unit` — the library's GoogleTest unit tests.

CMake compiles with absolute source and object paths, so the two `main.cpp`
files stay apart. That is all {ref}`the one build requirement <coverage-build-requirement>`
asks.

## Declare the products

Each tool is a product: otto copies it to `dut` and checks that it is there.

```{literalinclude} ../../examples/quickstart-shell/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin products"
:end-before: "# doc: end products"
```

`match` puts each tool on the host whose id is `dut`
([Matching](../../configuration/declared-products-tools.md#matching)).

Preview the install. The dry run contacts no host:

```bash
otto --lab example_lab -n run install
```

```{literalinclude} ../../examples/captures/qs-shell-install-dry.txt
:language: text
```

The captures' paths are the docs build's, under `/tmp/otto-gs`; yours are
your own. Each command that walks the lab logs
`fleet of interest: 1 of 2 lab hosts`, though the lab declares only `dut`:
the second host is otto's {ref}`built-in local host <overview-local-host>`,
which lab-wide commands leave out.

Install the tools:

```bash
otto --lab example_lab run install
```

```{literalinclude} ../../examples/captures/qs-shell-install.txt
:language: text
```

Install first runs each product's `check` command (`test -x` on the tool)
and passes over a product whose check passes, so a second
`otto run install` prints `skipped — already installed` instead of copying
the tools again. The commands otto runs on `dut`, the checks among them,
are in the run's `verbose.log`; `otto --show-commands` puts them on the
console too ({ref}`log-mode-knob`).

{doc}`../../configuration/declared-products-tools` documents every field of a
product entry. A product whose install needs a step a command string cannot
express subclasses `ShellProduct`: {ref}`customize-shell-product` is a worked
example.

## An end-to-end test

The tests run each tool on `dut` through one helper:

```{literalinclude} ../../examples/quickstart-shell/pylib/quickstart_shell/tools.py
:language: python
:caption: pylib/quickstart_shell/tools.py
```

```{literalinclude} ../../examples/quickstart-shell/tests/test_tools.py
:language: python
:caption: tests/test_tools.py
```

Each test runs its tool once, with `GCOV_PREFIX` and `GCOV_PREFIX_STRIP` set
on that one invocation, so the tool writes its counters under its product's
`cov_dir` as it exits ({ref}`a tool run once per test <coverage-run-per-test-case>`).
The strip is `product.gcov_prefix_strip`, which otto counts from the
product's build root, the {term}`project root` by default, so it holds wherever the
project sits ({ref}`build_root <declared-build-root>`).

A product that runs as a daemon sets them in its `install` command instead:
{ref}`a daemon's counters <coverage-daemon-case>`.

The coverage section below runs these tests, with coverage on.

## A unit test

The unit tests exercise the library on the build machine:

```{literalinclude} ../../examples/quickstart-shell/tests/unit/test_text.cpp
:language: cpp
:caption: tests/unit/test_text.cpp
```

```{literalinclude} ../../examples/quickstart-shell/tests/unit/CMakeLists.txt
:language: cmake
:caption: tests/unit/CMakeLists.txt
```

Run them:

```bash
./build/tests/unit/unit_tests
```

```{literalinclude} ../../examples/captures/qs-shell-unit.txt
:language: text
```

The first line names the GoogleTest the build used, so its path can differ
from yours.

## Coverage

The project declares three tiers:

```{literalinclude} ../../examples/quickstart-shell/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin coverage"
:end-before: "# doc: end coverage"
```

`hosts` selects the lab hosts coverage walks ({ref}`[coverage] hosts
<coverage-configuration>`), here `dut`.

Collect them in this order. {doc}`../../cli/cov/three-tiers` explains the order,
and {doc}`../../cli/cov/report` the rules the report applies.

First, zero the counters on the host ({doc}`../../cli/cov/clean`):

```bash
otto --lab example_lab cov clean
```

(manual-run-no-strip)=
Exercise `shout` by hand, twice, with `GCOV_PREFIX` alone. With no
`GCOV_PREFIX_STRIP` (a strip of 0), each counter keeps its whole baked path
under `cov_dir`, which is unique whenever the build's paths are, so it pairs
with its `.gcno` all the same ({ref}`coverage-build-requirement`). The manual
tier is cleaned and fetched on its own, so its deeper tree never mixes with
the test tier's.

```bash
otto --lab example_lab host dut exec 'GCOV_PREFIX=/tmp/shout /tmp/quickstart/shout by hand; GCOV_PREFIX=/tmp/shout /tmp/quickstart/shout again'
```

```{literalinclude} ../../examples/captures/qs-shell-manual-run.txt
:language: text
```

Retrieve that session as the manual tier, under a ticket:

```bash
otto --lab example_lab cov get --tier manual --ticket QS-1 --tester-name docs --tester-email docs@example.invalid
```

```{literalinclude} ../../examples/captures/qs-shell-cov-get-manual.txt
:language: text
```

`otto-no-cov-dir` means `wordcount` has no `cov_dir` on the host: it has not
run there since the directory was last removed (by a previous pass's cleanup,
or by a clean that emptied it). The `skipped` line counts the system headers the tool compiled in,
which are not the project's sources.

`--tester-name` and `--tester-email` record who did the testing. Leave them
out to record your own login and git email ({doc}`../../cli/cov/get`).

`otto cov get` wrote the capture under `.otto/coverage/manual/`. Commit it:

```bash
git add .otto/coverage/manual && git commit -m "manual coverage QS-1"
```

The commit you made with the example gave every capture a commit to name.
This one adds the manual store, which is part of the project's history, and it
comes before the e2e run because a report only takes an e2e capture taken at
`HEAD` ({ref}`the report's commit rule <coverage-capture-commit>`). For the
same reason, commit any other change, settings included, before the e2e run,
never after it.

Run the end-to-end tests with coverage, into a directory of your choosing.
`--no-random` keeps the test order stable, so your log reads like this one:

```bash
otto --lab example_lab test --cov --cov-dir ~/otto-runs/e2e --no-random TestTools
```

```{literalinclude} ../../examples/captures/qs-shell-test-cov.txt
:language: text
```

Each tool exits at the end of its test, which is when it writes its counters.
A product that keeps running writes them only when it exits, so a test of one
stops it first, in a way that lets it write them ({ref}`how it must stop
<coverage-process-exit>`).

`--cov-dir` refuses a run whose `cov/` is not empty, so a second run adds
`--overwrite-cov-dir` or names a new directory ({ref}`coverage-cov-dir`).

Your unit run's counters are already in `build/`, from the unit test
section: the unit run can come any time after the build, because
`otto cov clean` zeroes only the host and the report's unit tier reads the
build tree. Report all three tiers ({doc}`../../cli/cov/report`):

```bash
otto --lab example_lab cov report ~/otto-runs/e2e --dir ~/otto-runs/report
```

```{literalinclude} ../../examples/captures/qs-shell-report.txt
:language: text
```

The `unit unit/wordcount:` line is the unit tier, named `unit`, and its one
view, named for `wordcount`, keeping only that product's sources, textlib's
among them since it links textlib
({ref}`what the unit report counts <coverage-unit-filter>`).
The log says nothing of the other two tiers, but the report loads both: the
e2e capture from the directory you named, and the manual capture from the
store you committed. Open `~/otto-runs/report/index.html` to see all three,
and which tier covered each line.

## Monitoring

The project's own code adds one metric to otto's monitor. `libs` puts `pylib`
on the import path, `init` imports the package at startup, and `tests` is
where `otto test` finds this page's tests ({doc}`../../configuration/settings`):

```{literalinclude} ../../examples/quickstart-shell/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin libs"
:end-before: "# doc: end libs"
```

```{literalinclude} ../../examples/quickstart-shell/pylib/quickstart_shell/__init__.py
:language: python
:caption: pylib/quickstart_shell/\_\_init\_\_.py
:end-before: "# doc: begin option-registrations"
```

The rest of the init module registers the project's options classes and
defines two instructions: [Options](#options), below.

A test monitors the lab's Unix hosts (here just `dut`, see
{doc}`../selecting-hosts`) while `shout` runs, then checks that the metric
was charted:

```{literalinclude} ../../examples/quickstart-shell/tests/test_monitoring.py
:language: python
:caption: tests/test_monitoring.py
```

Run it. `--no-cov` keeps coverage out of this run, because plain `otto test`
turns it on by itself when it finds instrumented products
({ref}`coverage-tristate`):

```bash
otto --lab example_lab test --no-cov --no-random TestMonitoring
```

```{literalinclude} ../../examples/captures/qs-shell-monitor.txt
:language: text
```

{doc}`../../extend/custom-parsers` covers project-level parsers, and
{doc}`../../cli/monitor/live` covers watching a lab live.

## Options

The project declares four options classes, one of each kind
([Options](../shared-setup.md#options)), and each one drives the tools on
`dut`:

```{literalinclude} ../../examples/quickstart-shell/pylib/quickstart_shell/options.py
:language: python
:caption: pylib/quickstart_shell/options.py
:start-after: "# doc: begin option-kinds"
:end-before: "# doc: end option-kinds"
```

`--shell-timeout` is read by `run_tool`, the helper in
[An end-to-end test](#an-end-to-end-test), which passes it to `dut.exec`.
The class is registered for every command, but only `otto test` and
`otto run` reach the helper; other commands accept the flag and ignore it.
[Which commands run which hook](../options-advanced.md#which-commands-run-which-hook) shows how a flag reaches every command for real.

The init module registers the classes by name, and defines two instructions
that run the tools. Both read `--shell-json`; only `shell-count` takes
`--shell-text`:

```{literalinclude} ../../examples/quickstart-shell/pylib/quickstart_shell/__init__.py
:language: python
:caption: pylib/quickstart_shell/\_\_init\_\_.py
:start-after: "# doc: begin option-registrations"
:end-before: "# doc: end option-registrations"
```

Count the words of a line with `wordcount` on `dut`:

```bash
otto --lab example_lab run shell-count --shell-text "one two three"
```

```{literalinclude} ../../examples/captures/qs-shell-options-count.txt
:language: text
```

Check both tools, with the result as JSON and a longer timeout:

```bash
otto --lab example_lab run shell-check --shell-json --shell-timeout 60
```

```{literalinclude} ../../examples/captures/qs-shell-options-check.txt
:language: text
```

`--shell-text` belongs to `shell-count` alone: `otto run shell-check
--shell-text x` stops with `No such option`.

A test reads the `otto test` class:

```{literalinclude} ../../examples/quickstart-shell/tests/test_option_kinds.py
:language: python
:caption: tests/test_option_kinds.py
```

```bash
otto --lab example_lab test --no-cov --no-random --shell-rounds 2 TestOptionKinds
```

```{literalinclude} ../../examples/captures/qs-shell-options-test.txt
:language: text
```

{doc}`../options-classes` explains each way to read a value.

## Clean up

```bash
otto --lab example_lab run cleanup
```

This removes the tools from the host, the files otto staged for them, and their
coverage counters
({ref}`the coverage lifecycle <cov-dir-lifecycle>`): collect coverage before
you clean up. `cleanup` acts
on the whole lab, not only this project: it also resets every impairment and
removes every otto {term}`tunnel` in it. On a lab you share, take it down with the
flags {ref}`the teardown recipe <teardown-recipe>` gives, which also sets the
order for a lab with a docker stack.

## Next

- {doc}`../coverage` — coverage for your own products.
- {doc}`../writing-tests` — writing tests of your own.
- {doc}`../defining-products-and-tools` — products and tools of your own.
