# Joining an existing project

*How-to guide.*

Someone handed you an otto project and a lab to run it on. This page takes you
from a fresh checkout to a test run: point otto at the project, see what it
holds, install it, run its tests, find the results, and leave the lab as you
found it. To start a project of your own instead, see {doc}`../setup/index`.

## The short version

Five commands tell you what you have and whether it is ready:

```console
$ export OTTOPATH=~/src/acme            # the project's root directory
$ export OTTO_XDIR=~/otto-runs          # where run output goes (optional)
$ otto --list-labs
$ otto --lab my_lab --list-hosts
$ otto --lab my_lab run status
```

`OTTOPATH` and `OTTO_XDIR` are described in
[Environment variables](../cli/environment-variables.md). The two list
commands are in
[Inspecting what a lab holds](../cli/selecting-a-lab.md#inspecting-what-a-lab-holds),
and `run status` is in [Reading status](../cli/run/defaults.md#reading-status).
The sections below take each step in turn.

## Get otto and the project's environment

Install otto first: {doc}`../installation`. If the project pins otto in a
`pyproject.toml`, `uv sync` in its checkout installs the version the team uses.

A project's instructions and tests can import Python packages of their own,
and those packages must be installed beside otto. `otto env` builds one
environment that satisfies every active project; see {doc}`../cli/env/index`.
If the project's README names an `otto env` step, run it now.

## Point otto at the project

otto finds projects through the `OTTOPATH` environment variable, never through
your current directory, so export it before anything else. Set it to the
project root, the directory that holds `.otto/settings.toml`:

```console
$ export OTTOPATH=~/src/acme
```

`OTTO_XDIR` is optional. It names the directory every run writes its output
under; without it, runs write under `$OTTO_HOME/otto-xdir`, which is
`~/.otto/otto-xdir` by default.

```console
$ export OTTO_XDIR=~/otto-runs
```

If you forget `OTTOPATH`, a command that needs a project stops and says so in
one line, and when you are standing in the project root it prints the `export`
that fixes it ([Projects, project roots and OTTOPATH](../overview.md#projects-project-roots-and-ottopath)
explains why).

Global options go **before** the subcommand: `otto --lab my_lab test …`, not
`otto test --lab my_lab …`. The [global options table](../cli/global-options.md)
lists them.

## See what is in it

```console
$ otto --list-labs                         # the labs the project can use
$ otto --lab my_lab --list-hosts           # the hosts in one lab
$ otto --lab my_lab --list-products        # what the project installs, and where
```

For the shell track's example project, the output reads:

::::{admonition} Output of the three list commands
:collapsible: open

```console
$ otto --list-labs
 ╭────────────────────────── quickstart-shell 0.1.0 ──────────────────────────╮
 │                                                                            │
 │ • example_lab                                                              │
 │                                                                            │
 ╰────────────────────────────────────────────────────────────────────────────╯
$ otto --lab example_lab --list-hosts
INFO     fleet of interest: 1 of 2 lab hosts (1 project(s), 0 excluded)

• dut
• local

$ otto --lab example_lab --list-products
INFO     fleet of interest: 1 of 2 lab hosts (1 project(s), 0 excluded)
                                                   products in lab example_lab
╭───────────┬───────┬──────┬─────────┬──────────────┬──────────────────┬───────┬───────────────────────────────┬─────────────────╮
│ name      │ kind  │ wave │ variant │ instrumented │ project          │ hosts │ artifact                      │ stage dir       │
├───────────┼───────┼──────┼─────────┼──────────────┼──────────────────┼───────┼───────────────────────────────┼─────────────────┤
│ wordcount │ shell │    0 │ any     │ missing      │ quickstart-shell │ dut   │ build/src/wordcount/wordcount │ /tmp/quickstart │
│ shout     │ shell │    0 │ any     │ missing      │ quickstart-shell │ dut   │ build/src/shout/shout         │ /tmp/quickstart │
╰───────────┴───────┴──────┴─────────┴──────────────┴──────────────────┴───────┴───────────────────────────────┴─────────────────╯
```
::::

`--list-hosts` needs `--lab`. Every lab also holds `local`, the machine otto
runs on. The product table shows each product's kind, its hosts, the artifact
otto stages and the directory it is staged to. Its `instrumented` column says
whether the build carries coverage counters, and reads `missing` while the
artifact has not been built on your machine. Neither list command contacts a
host. See
[Inspecting what a lab holds](../cli/selecting-a-lab.md#inspecting-what-a-lab-holds)
and {ref}`list-products-flag`.

```{important}
**Adding a Unix host of your own to the lab (BusyBox included)?** Probe it once
and paste the pin it prints into its entry: `otto --lab my_lab host <id> probe`.
Unpinned, each otto command that needs the host's userland probes it again.
{doc}`../configuration/lab/probing-hosts` shows what the pin looks like and
where it goes.
```

When otto's output is piped or captured, the `COLUMNS` environment variable sets
how wide it renders ([Environment variables](../cli/environment-variables.md)).

## Check whether it is installed

```console
$ otto --lab my_lab run status             # is every product on every host?
$ otto --lab my_lab -n run install         # preview what install would copy and run
$ otto --lab my_lab run install --ensure   # install only if it is not installed
```

`run status` checks every product on every host and ends with one line for the
lab as a whole. Its exit code is the answer, so a script can branch on it
without reading the table:

| Exit | Last line |
| ---- | --------- |
| `0` | `lab is installed` |
| `1` | `lab is uninstalled` |
| `2` | `lab is partially installed; otto run install --ensure recovers it` |

`-n` (`--dry-run`) previews a run without contacting a device. `--ensure` turns
`install` into a converge: an installed lab does no work, and an uninstalled
one is installed. A partially installed lab is not topped up: by default otto
uninstalls every product in the lab, another project's included, then installs
them all fresh ({ref}`--recover-partial <recover-partial>`).

A coverage run of a kernel-module project can unload its modules at teardown
and leave the lab partial, or uninstalled when the modules are its only
products; `run install --ensure` restores it. {doc}`../cli/run/defaults` covers
all of this.

`run install` stages what the project has already built; it never builds it.
If a product's artifact is missing (`--list-products` shows `missing` in its
`instrumented` column), build it with the project's own build steps,
usually in its README. A `docker_image` product's image, when the project
declares it under `[[docker.images]]`, is built on the product's host with
`otto --lab my_lab docker build --parent <host> <image>`
({doc}`../cli/docker/build`).

## Run its tests

```console
$ otto --lab my_lab test --list-tests      # every test the project collects
$ otto --lab my_lab test TestDevice        # a class or a test, by name, not a file
$ otto --lab my_lab test -m smoke          # every test with a marker
$ otto --lab my_lab test --all             # every test
```

`--list-tests` prints the tests as a tree, by project, module and class, and
contacts no host:

```console
$ otto --lab example_lab test --list-tests
INFO     fleet of interest: 1 of 2 lab hosts (1 project(s), 0 excluded)
quickstart-shell 0.1.0
├── test_monitoring.py
│   └── TestMonitoring
│       └── test_install_size_is_charted
├── test_option_kinds.py
│   └── TestOptionKinds
│       └── test_the_tools_answer_every_round
└── test_tools.py
    └── TestTools
        ├── test_wordcount_counts_words[one-1]
        ├── test_wordcount_counts_words[one two-2]
        ├── test_wordcount_counts_words[one two three-3]
        └── test_shout_capitalises
```

You select tests by the class and test names this tree prints, not by file
path. `otto test` needs a name, a marker expression or `--all`, which runs
every test; a bare `otto test` runs nothing ({ref}`run-every-test`). Tests run
in a random order by default, and the seed is logged at the start; `--no-random`
runs them in source order and `--seed N` repeats an earlier order.

Unit tests (GoogleTest and the like) are the project's own build binaries: otto
neither lists nor runs them, and only collects their coverage counters
({ref}`coverage-tier-kinds`).

If `run status` reads partial after a coverage run, a test may have stopped a
container to collect its counters; {ref}`coverage-container-stop-to-flush`
says what to do next.

## Where results go

Every command ends with an `Output directory:` line. That directory holds the
run's log, its per-test results and any coverage it captured; its layout is in
{ref}`invocation-output-directory`.

```text
Output directory: /home/me/otto-runs/test/<timestamp>
```

Coverage needs no flag: when the project is set up for it, a plain `otto test`
collects it, and its log says `coverage retrieval on` ({ref}`coverage-tristate`).
`otto --lab my_lab cov report <that directory>` logs the overall percentage
and writes an HTML report under its own output directory, unless you give
`--dir` ({doc}`../cli/cov/report`):

```console
$ otto --lab my_lab cov report ~/otto-runs/test/<timestamp>
...
INFO     Coverage: 82.4% overall (12 files)
INFO     Report: /home/me/otto-runs/cov/<timestamp>_report/index.html
```

To watch the lab's hosts while tests run, see {doc}`../cli/monitor/index`.

## Leave it as you found it

```console
$ otto --lab my_lab run uninstall          # take the project's products off
```

`uninstall` takes off the products of every project in the run; their dev
tools stay ({doc}`../cli/run/defaults`). Products are kept apart by project,
not by user: if a colleague has this project installed on the same hosts, your
`uninstall` removes their copy too. Reservations
({doc}`../cli/reservation/index`) are how a team keeps that from happening.

`otto --lab my_lab run cleanup` goes further. It also takes off the dev tools,
the products' coverage counters ({ref}`the coverage lifecycle <cov-dir-lifecycle>`)
and the hosts' toolchain tools, and by default it resets every impairment and
removes every otto tunnel in the lab, other people's included. On a lab you
share, keep those last two steps off:

```console
$ otto --lab my_lab run cleanup --no-reset-impairments --no-remove-tunnels
```

If the project brought up a docker stack, follow {ref}`the teardown recipe
<teardown-recipe>` for the order; {ref}`cleanup-leaves` lists what stays on
the hosts.

## When a reservation refuses you

If the team uses reservations, otto refuses to start a command that touches
hardware you do not hold, and lists what is missing and who holds it:

```text
User 'alice' does not hold all resources required by lab 'busybox'. Missing:
  bb-bench        lab busybox  (held by: chris)
  bb1350-chassis  element bb1350  (held by: chris)
```

Two commands help you work out why:

```console
$ otto reservation whoami                  # who otto thinks you are, and the backend it asks
$ otto --lab my_lab reservation check      # what the lab needs, and what you hold
```

Both, and the break-glass override for emergencies, are in
{doc}`../cli/reservation/index`.
