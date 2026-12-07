# Shell track: command-line tools

*Tutorial.*

Build command-line tools compiled with coverage, install and test them on one
Linux host, and end with one coverage report. For a kernel module instead, see
{doc}`kmod`; for tools in containers, see {doc}`docker`.

## What you will build

This {term}`track` takes a small C++ project from source to a coverage report.
The project has three parts:

- `textlib`, a text library;
- `wordcount`, a tool that prints how many words its arguments hold;
- `shout`, a tool that prints its arguments in capitals.

Both tools link `textlib`, and all three are compiled with coverage. By the
end you will have:

- installed both tools on one Linux host with `otto run install`;
- run end-to-end tests against them on that host, and unit tests against the
  library on your build machine;
- exercised a tool by hand and recorded that session;
- produced one HTML coverage report that combines all three
  {term}`tiers <coverage tier>`: the end-to-end tests, the unit tests and the
  session by hand;
- charted a custom metric while the tools run, and driven the tools with
  command-line flags of your own.

The track takes these steps, in this order:

1. [Get the example](#get-the-example) and point it at your host.
2. [Build the project](#build-the-project).
3. [Declare the products](#declare-the-products) and install them.
4. [Review the end-to-end tests](#review-the-end-to-end-tests).
5. [Run the unit tests](#run-the-unit-tests).
6. [Collect coverage](#coverage) from all three tiers and report it.
7. [Chart a custom metric](#monitoring).
8. [Drive the tools with your own flags](#options).
9. [Clean up](#clean-up).

## What you need

- **A Linux host you can reach over SSH**, with the same CPU architecture and
  C library as the machine you build on. The tools are built on your machine
  and copied to the host, so both must be able to run the same binaries.
- **On the build machine:** CMake 3.24 or newer, g++ and git.
  [Coverage's prerequisites](../../cli/cov/index.md#prerequisites) list what
  the coverage commands need there.
- **GoogleTest**, installed (`libgtest-dev` on Debian and Ubuntu) or
  downloaded by the build. If the build machine is offline, install it first;
  {doc}`../../installation` covers installing otto itself offline.
- **The shared setup done:** {doc}`../shared-setup`.

## Get the example

Download {download}`quickstart-shell.tar.gz </_static/generated/examples/quickstart-shell.tar.gz>`
and unpack it:

```console
$ tar xzf quickstart-shell.tar.gz && cd quickstart-shell
```

The project's lab file, `lab_data/lab.json`, declares one host, `dut` (the
device under test), with a placeholder address and login. Replace them with
your host's, the same edit as [one host, written
inline](../shared-setup.md#one-host-written-inline).

Next, make the project a git repository and tell your shell where it is. If
git asks who you are, set `git config user.name` and `git config user.email`
first:

```console
$ git init && git add -A && git commit -m "quickstart-shell"
$ export OTTOPATH=$PWD
$ export OTTO_XDIR=~/otto-runs
```

What these lines do:

- **The git repository** matters because coverage records the commit each run
  measured, and the report checks that commit later.
- **`OTTOPATH`** tells otto where the project is, so you can run otto from any
  directory.
- **`OTTO_XDIR`** is where each otto command creates its output directory,
  which holds the command's log and anything it collects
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

## Build the project

Configure and build with CMake:

```console
$ cmake -S . -B build && cmake --build build
```

Everything lands under `build/`. The top-level `CMakeLists.txt` turns
coverage on and adds four parts:

```{literalinclude} ../../examples/quickstart-shell/CMakeLists.txt
:language: cmake
:caption: CMakeLists.txt
```

- `src/textlib` is the text library, built in its own object directory.
- `src/wordcount` is the first tool. Its source is `main.cpp`, and it links
  the library.
- `src/shout` is the second tool. Its source is also `main.cpp`.
- `tests/unit` holds the library's GoogleTest unit tests.

CMake compiles with absolute source and object paths, so the two files named
`main.cpp` stay apart in the coverage data. That is all {ref}`the one build
requirement <coverage-build-requirement>` asks: otto's coverage needs no other
change to your build.

## Declare the products

A **product** is something your project builds and installs on a lab host.
Each tool here is a product: otto copies it to `dut` and checks that it is
there. The products are declared in the project's settings:

```{literalinclude} ../../examples/quickstart-shell/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin products"
:end-before: "# doc: end products"
```

Each entry sets:

- `kind = "shell"`: the product installs with plain shell commands.
- `artifact`: the file your build produced, which otto copies to the host.
- `stage_dir`: the directory on the host it is copied to.
- `check`: a command that succeeds when the product is already installed.
- `uninstall`: the command that takes it off again.
- `match`: the host the product goes on, here the host whose id is `dut`
  ([Matching](../../configuration/declared-products-tools.md#matching)).

### Preview the install

Before you touch the host, preview what the install will do. `-n` makes the
command a dry run, which contacts no host:

```console
$ otto --lab example_lab -n run install
```

```{literalinclude} ../../examples/captures/qs-shell-install-dry.txt
:language: text
```

The captures on this page were recorded by the docs build, under
`/tmp/otto-gs`; your paths are your own.

Each command that walks the lab logs `fleet of interest: 1 of 2 lab hosts`,
although the lab declares only `dut`. The second host is otto's
{ref}`built-in local host <overview-local-host>`, which lab-wide commands
leave out.

### Install the tools

Now install for real:

```console
$ otto --lab example_lab run install
```

```{literalinclude} ../../examples/captures/qs-shell-install.txt
:language: text
```

The install ran in three phases:

1. The two `test -x` lines are the products' `check` commands. Neither tool
   was there yet, so both checks failed.
2. otto created `/tmp/quickstart` and copied each tool into it (`staged`).
3. Each product was reported `installed`.

The install runs each `check` first and passes over a product whose check
succeeds. So a second `otto run install` prints `skipped — already installed`
instead of copying the tools again.

:::{admonition} Check your work
:class: tip

Run `otto --lab example_lab run install` again. Both tools report
`skipped — already installed`.
:::

{doc}`../../configuration/declared-products-tools` documents every field of a
product entry. A product whose install needs a step that a command string
cannot express subclasses `ShellProduct`; {ref}`customize-shell-product` is a
worked example.

## Review the end-to-end tests

An end-to-end test runs a tool on the host and checks what it prints. Both
tests here run their tool through one helper, `run_tool`:

```{literalinclude} ../../examples/quickstart-shell/pylib/quickstart_shell/tools.py
:language: python
:caption: pylib/quickstart_shell/tools.py
```

```{literalinclude} ../../examples/quickstart-shell/tests/test_tools.py
:language: python
:caption: tests/test_tools.py
```

The helper finds the product on `dut` and runs the tool once, with two
environment variables set on that one invocation:

- `GCOV_PREFIX` is the product's `cov_dir`: the directory on the host where
  the tool writes its coverage counters as it exits.
- `GCOV_PREFIX_STRIP` is `product.gcov_prefix_strip`: how many leading
  directories to drop from the path the build baked into the tool. otto
  counts it from the product's build root, the {term}`project root` by
  default, so it holds wherever the project sits ({ref}`build_root
  <declared-build-root>`).

Running each tool once per test is the simplest way to collect coverage
({ref}`a tool run once per test <coverage-run-per-test-case>`). A product that
runs as a daemon sets the same variables in its `install` command instead:
{ref}`a daemon's counters <coverage-daemon-case>`.

You run these tests, with coverage on, in the [Coverage](#coverage) step.

## Run the unit tests

Unit tests exercise the library on the build machine, with no lab involved:

```{literalinclude} ../../examples/quickstart-shell/tests/unit/test_text.cpp
:language: cpp
:caption: tests/unit/test_text.cpp
```

```{literalinclude} ../../examples/quickstart-shell/tests/unit/CMakeLists.txt
:language: cmake
:caption: tests/unit/CMakeLists.txt
```

[Build the project](#build-the-project) already compiled them. Run the
binary:

```console
$ ./build/tests/unit/unit_tests
```

```{literalinclude} ../../examples/captures/qs-shell-unit.txt
:language: text
```

Both tests pass. The first line names the GoogleTest the build used, so its
path can differ from yours. As the tests ran, they wrote coverage counters
beside the objects in `build/`, where the report reads them as the unit tier.

## Coverage

The project declares three coverage tiers. A tier is one source of coverage
evidence, and the report shows which tier covered each line:

```{literalinclude} ../../examples/quickstart-shell/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin coverage"
:end-before: "# doc: end coverage"
```

- `system`, of kind `e2e`, holds what the end-to-end tests exercised.
- `manual`, of kind `manual`, holds what someone exercised by hand.
- `unit`, of kind `unit`, holds what the unit tests exercised, read from the
  build tree.

`hosts` selects the lab hosts coverage walks, here `dut` ({ref}`[coverage]
hosts <coverage-configuration>`). `precedence` orders the tiers: the lowest
number comes first, and wins the coloring of a line that several tiers
cover.

Collect the tiers in the order below. {doc}`../../cli/cov/three-tiers`
explains why the order matters, and {doc}`../../cli/cov/report` the rules the
report applies.

### Zero the counters

Start from a clean slate on the host ({doc}`../../cli/cov/clean`):

```console
$ otto --lab example_lab cov clean
```

This removes the counters the tools left on `dut`, so the next session
measures only what you do from now on.

(manual-run-no-strip)=
### Exercise a tool by hand

Run `shout` twice, the way someone testing by hand would, with `GCOV_PREFIX`
alone:

```console
$ otto --lab example_lab host dut exec 'GCOV_PREFIX=/tmp/shout /tmp/quickstart/shout by hand; GCOV_PREFIX=/tmp/shout /tmp/quickstart/shout again'
```

```{literalinclude} ../../examples/captures/qs-shell-manual-run.txt
:language: text
```

`shout` printed `BY HAND` and `AGAIN`, and wrote its counters under
`/tmp/shout`, its `cov_dir`. With no `GCOV_PREFIX_STRIP` (a strip of 0), each
counter keeps its whole baked path under `cov_dir`. That path is unique
whenever the build's paths are, so it pairs with its `.gcno` all the same
({ref}`coverage-build-requirement`). The manual tier is cleaned and fetched on
its own, so its deeper tree never mixes with the end-to-end tier's.

### Record the session as the manual tier

Fetch the counters and record them as the manual tier, under a ticket:

```console
$ otto --lab example_lab cov get --tier manual --ticket QS-1 --tester-name docs --tester-email docs@example.invalid
```

```{literalinclude} ../../examples/captures/qs-shell-cov-get-manual.txt
:language: text
```

Reading the output:

- `otto-no-cov-dir` means `wordcount` has no `cov_dir` on the host: it has
  not run there since the directory was last removed, by an earlier cleanup
  or by a clean that emptied it.
- `shout` answered with an archive, which otto fetched and turned into a
  capture.
- The `skipped` line counts the system headers the tool compiled in, which
  are not the project's sources.

A manual tier needs `--ticket`. `--tester-name` and `--tester-email` record
who did the testing; leave them out to record your own login and git email
({doc}`../../cli/cov/get`).

`otto cov get` also wrote the capture under `.otto/coverage/manual/` in the
project. Commit it:

```console
$ git add .otto/coverage/manual && git commit -m "manual coverage QS-1"
```

The manual store is part of the project's history, which is why you commit
it. It comes before the end-to-end run because a report only takes an
end-to-end capture taken at `HEAD` ({ref}`the report's commit rule
<coverage-capture-commit>`). For the same reason, commit any other change,
settings included, before the end-to-end run, never after it.

### Run the end-to-end tests with coverage

Run the tests with coverage on, into a directory of your choosing.
`--no-random` keeps the test order stable, so your log reads like this one:

```console
$ otto --lab example_lab test --cov --cov-dir ~/otto-runs/e2e --no-random TestTools
```

```{literalinclude} ../../examples/captures/qs-shell-test-cov.txt
:language: text
```

What happened:

1. Before the first test, otto cleared both products' counters on `dut`.
2. Each test ran its tool once, and the tool wrote its counters as it exited.
3. After the last test, otto collected the counters under `~/otto-runs/e2e`
   and cleared them on the host again.

The summary reads `4 passed`: three `wordcount` cases and one `shout` case. A
product that keeps running writes its counters only when it exits, so a test
of one stops it first, in a way that lets it write them ({ref}`how it must
stop <coverage-process-exit>`).

`--cov-dir` refuses a run whose `cov/` is not empty. To run again, add
`--overwrite-cov-dir` or name a new directory ({ref}`coverage-cov-dir`).

### Report all three tiers

The unit tier's counters are already in `build/`, from [Run the unit
tests](#run-the-unit-tests). The unit run can come any time after the build,
because `otto cov clean` zeroes only the host and the report reads the unit
tier from the build tree. Build the report ({doc}`../../cli/cov/report`):

```console
$ otto --lab example_lab cov report ~/otto-runs/e2e --dir ~/otto-runs/report
```

```{literalinclude} ../../examples/captures/qs-shell-report.txt
:language: text
```

The `unit unit/wordcount:` line is the unit tier, named `unit`, and its one
view, named for `wordcount`. The view keeps only that product's sources,
`textlib`'s among them since `wordcount` links `textlib` ({ref}`what the unit
report counts <coverage-unit-filter>`). The log has no line of its own for
the other two tiers, but the `Sources:` line shows that the report loaded
both: the end-to-end capture from the directory you named, and the manual
capture from the store you committed.

:::{admonition} Check your work
:class: tip

The report ends with `Coverage: 100.0% overall (3 files)`. Open
`~/otto-runs/report/index.html` in a browser to see all three tiers, and
which tier covered each line.
:::

## Monitoring

otto's monitor charts metrics from lab hosts while your tests run. The
project's own code adds one metric to it: how much disk the installed tools
use.

Three settings keys make the project's Python code available
({doc}`../../configuration/settings`):

```{literalinclude} ../../examples/quickstart-shell/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin libs"
:end-before: "# doc: end libs"
```

- `libs` puts `pylib` on the import path.
- `init` names the package otto imports at startup, the project's init
  module.
- `tests` is where `otto test` finds the project's tests.

The init module defines the metric as a parser, which runs a command on each
monitored host and turns its output into a data point:

```{literalinclude} ../../examples/quickstart-shell/pylib/quickstart_shell/__init__.py
:language: python
:caption: pylib/quickstart_shell/\_\_init\_\_.py
:end-before: "# doc: begin option-registrations"
```

The rest of the init module registers the project's options classes and
defines two instructions; see [Options](#options).

A test monitors the lab's Unix hosts (here only `dut`; see
{doc}`../selecting-hosts`) while `shout` runs, then checks that the metric was
charted:

```{literalinclude} ../../examples/quickstart-shell/tests/test_monitoring.py
:language: python
:caption: tests/test_monitoring.py
```

Run it. `--no-cov` keeps coverage out of this run, because plain `otto test`
turns coverage on by itself when it finds instrumented products
({ref}`coverage-tristate`):

```console
$ otto --lab example_lab test --no-cov --no-random TestMonitoring
```

```{literalinclude} ../../examples/captures/qs-shell-monitor.txt
:language: text
```

The test passes, so the monitor charted `Install size` readings for `dut`.
{doc}`../../extend/custom-parsers` covers project-level parsers, and
{doc}`../../cli/monitor/live` covers watching a lab live.

## Options

A project adds command-line flags of its own to otto's commands by declaring
options classes. This project declares four, one of each kind
([Options](../shared-setup.md#options)), and each one drives the tools on
`dut`:

```{literalinclude} ../../examples/quickstart-shell/pylib/quickstart_shell/options.py
:language: python
:caption: pylib/quickstart_shell/options.py
:start-after: "# doc: begin option-kinds"
:end-before: "# doc: end option-kinds"
```

| Class               | Flag              | Offered by                   |
|---------------------|-------------------|------------------------------|
| `ShellOptions`      | `--shell-timeout` | every otto command           |
| `ShellSuiteOptions` | `--shell-rounds`  | `otto test`                  |
| `ShellRunOptions`   | `--shell-json`    | every `otto run` instruction |
| `ShellCountOptions` | `--shell-text`    | `otto run shell-count` only  |

`--shell-timeout` is read by `run_tool`, the helper in [Review the end-to-end
tests](#review-the-end-to-end-tests), which passes it to `dut.exec`. The class
is registered for every command, but only `otto test` and `otto run` reach the
helper; other commands accept the flag and ignore it. [Which commands run
which hook](../options-advanced.md#which-commands-run-which-hook) shows how a
flag reaches every command for real.

The init module registers the classes by name, and defines two instructions
that run the tools. An instruction is a project command you run with
`otto run <name>`. Both read `--shell-json`; only `shell-count` takes
`--shell-text`:

```{literalinclude} ../../examples/quickstart-shell/pylib/quickstart_shell/__init__.py
:language: python
:caption: pylib/quickstart_shell/\_\_init\_\_.py
:start-after: "# doc: begin option-registrations"
:end-before: "# doc: end option-registrations"
```

### Give an instruction its own flag

Count the words of a line with `wordcount` on `dut`:

```console
$ otto --lab example_lab run shell-count --shell-text "one two three"
```

```{literalinclude} ../../examples/captures/qs-shell-options-count.txt
:language: text
```

The instruction ran `wordcount` through `run_tool`, so the command carries
the coverage variables, and logged the answer as text.

### Combine flags of different kinds

Check both tools, with the result as JSON and a longer timeout:

```console
$ otto --lab example_lab run shell-check --shell-json --shell-timeout 60
```

```{literalinclude} ../../examples/captures/qs-shell-options-check.txt
:language: text
```

`--shell-json` turned the last line into one JSON object. `--shell-text`
belongs to `shell-count` alone: `otto run shell-check --shell-text x` stops
with `No such option`.

### Read a flag in a test

A test reads the `otto test` class, and runs both tools once per round:

```{literalinclude} ../../examples/quickstart-shell/tests/test_option_kinds.py
:language: python
:caption: tests/test_option_kinds.py
```

```console
$ otto --lab example_lab test --no-cov --no-random --shell-rounds 2 TestOptionKinds
```

```{literalinclude} ../../examples/captures/qs-shell-options-test.txt
:language: text
```

{doc}`../options-classes` explains each way to read a value.

## Clean up

When you are done, take what this track put on the host off it:

```console
$ otto --lab example_lab run cleanup
```

This removes the tools from the host, the files otto staged for them, and
their coverage counters ({ref}`the coverage lifecycle <cov-dir-lifecycle>`),
so collect coverage before you clean up.

:::{warning}
`cleanup` acts on the whole lab, not only this project: it also resets every
impairment and removes every otto {term}`tunnel` in it. On a lab you share,
take it down with the flags {ref}`the teardown recipe <teardown-recipe>`
gives, which also sets the order for a lab with a docker stack.
:::

## Next steps

You have built, installed, tested and measured a project with otto. From
here:

- {doc}`../coverage`: coverage for your own products.
- {doc}`../writing-tests`: tests of your own.
- {doc}`../defining-products-and-tools`: products and tools of your own.
- {doc}`docker`: the same tools in containers.
