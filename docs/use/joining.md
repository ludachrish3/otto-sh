# Joining an existing project

*How-to guide.*

Someone handed you an otto project and a lab. These five commands tell you
what you have and whether it is ready:

```bash
export OTTOPATH=~/src/acme            # the project's root directory
export OTTO_XDIR=~/otto-runs          # where run output goes
otto lab list
otto lab show my_lab --depth 1
otto --lab my_lab run status
```

`OTTOPATH` and `OTTO_XDIR` are described in [Environment variables](../cli/environment-variables.md). The two `otto lab` commands are in
[Inspecting what a lab holds](../cli/selecting-a-lab.md#inspecting-what-a-lab-holds),
and `run status` is in [Reading status](../cli/run/defaults.md#reading-status).
The sections below take each step in turn.

## Get otto and the project's environment

Install otto first: {doc}`../installation`.

A project's instructions and tests can import Python packages of their own.
`otto env` builds one environment that satisfies every active project — see
{doc}`../cli/env/index`. If the project's README names an `otto env` step, run
it now.

## Point otto at the project

otto finds projects through `OTTOPATH`, not through your current directory, so
export it before anything else. `OTTO_XDIR` is optional: without it, each run
writes its output under `$OTTO_HOME/otto-xdir` (`~/.otto/otto-xdir`).

```bash
export OTTOPATH=~/src/acme
export OTTO_XDIR=~/otto-runs
```

Global options go **before** the subcommand: `otto --lab my_lab test …`, not
`otto test --lab my_lab …`. The [global options table](../cli/global-options.md) lists them.

## What's in it

```bash
otto lab list                            # the labs the project can use
otto lab show my_lab --depth 1           # the hosts in one lab
otto --lab my_lab --list-products        # what the project installs, and where
```

`otto lab show` needs a lab. Every lab also holds `local`, the machine otto
runs on. The product table shows each product's kind, its hosts, and the
directory it is staged to; none of these commands contacts a host. See
[Inspecting what a lab holds](../cli/selecting-a-lab.md#inspecting-what-a-lab-holds)
and {ref}`list-products-flag`.

```{important}
**Adding a Unix host of your own to the lab (BusyBox included)?** Probe it once
and paste the pin it prints into its entry: `otto --lab my_lab host <id> probe`.
Unpinned, each otto command that needs the host's userland probes it again.
{doc}`../configuration/lab/probing-hosts` shows what the pin looks like and
where it goes.
```

How wide otto renders when its output is piped or captured is set by
`COLUMNS` ([Environment variables](../cli/environment-variables.md)).

## Is it installed?

```bash
otto --lab my_lab run status             # exit 0 installed, 1 uninstalled, 2 partial
otto --lab my_lab -n run install         # preview: what install would copy and run
otto --lab my_lab run install --ensure   # converge: installed is a no-op, else install
```

`run status` checks every product on every host and exits on the lab as a whole.
`-n` previews a run without contacting a device. `--ensure` turns `install`
into a converge: an installed lab does no work, and an uninstalled one is
installed. A partial lab is not topped up: by default otto uninstalls every
product in the lab, another project's included, then installs them all fresh
({ref}`--recover-partial <recover-partial>`).
A coverage run of a kernel-module project can unload its
modules at teardown and leave the lab partial, or uninstalled when they are
its only products; `run install --ensure` restores it.
{doc}`../cli/run/defaults` covers all of this.

`run install` stages what the project has already built; it never builds it.
If a product's artifact is missing, build it with the project's own build
steps (its README). A `docker_image` product's image, when the project declares it
under `[[docker.images]]`, is built on the product's host with
`otto --lab my_lab docker build --parent <host> <image>` ({doc}`../cli/docker/build`).

## Run its tests

```bash
otto test --list-tests                   # every pytest test the project collects
otto --lab my_lab test TestDevice       # a class or a test, by name
otto --lab my_lab test -m smoke          # every test with a marker
otto --lab my_lab test --all            # every test
```

Names are the class and test names `--list-tests` prints. A test file, or a
pytest node id in one (`tests/test_device.py::TestDevice`), selects too, and
collects only that file ({doc}`../cli/test/selection`).
`otto test` needs a name, a marker expression or `--all`, which runs every
test ({ref}`run-every-test`).

Unit tests (GoogleTest and the like) are the project's own build binaries:
otto neither lists nor runs them, and only harvests their coverage counters
({ref}`coverage-tier-kinds`).

If `run status` reads partial after a coverage run, a test may have stopped a
container to collect its counters; {ref}`coverage-container-stop-to-flush`
says what to do next.

## Where results go

Every invocation ends with an `Output directory:` line. That directory holds
the run's log, its per-test results and any coverage it captured; its layout is
in {ref}`invocation-output-directory`.

Coverage needs no flag: when the project is set up for it, a plain `otto test`
collects it, and its log says `coverage retrieval on` ({ref}`coverage-tristate`).
`otto --lab my_lab cov report <that directory>` logs the overall percentage,
`Coverage: 82.4% overall (12 files)` for example, and writes an HTML report
under its own output directory unless you give `--dir`
({doc}`../cli/cov/report`).

To watch the lab's hosts while tests run, see {doc}`../cli/monitor/index`.

## Leave it as you found it

```bash
otto --lab my_lab run uninstall          # take the project's products off
```

`uninstall` takes off the products of every project in the run; their dev
tools stay ({doc}`../cli/run/defaults`). Products are kept apart by project,
not by user: if a colleague has this project installed on the same hosts,
your `uninstall` removes their copy too. Reservations
({doc}`../cli/reservation/index`) are how a team keeps that from happening.

`otto --lab my_lab run cleanup` also takes the dev tools, the products'
coverage counters ({ref}`the coverage lifecycle <cov-dir-lifecycle>`) and the
hosts' toolchain tools off, and by default it resets every impairment and removes
every otto tunnel in the lab, other people's included. On a lab you share,
run it as
`otto --lab my_lab run cleanup --no-reset-impairments --no-remove-tunnels`.
If the project brought up a docker stack, follow {ref}`the teardown recipe
<teardown-recipe>` for the order; {ref}`cleanup-leaves` lists what stays on
the hosts.

## When a reservation refuses you

If the team wired up reservations, otto refuses to start a command that touches
hardware you do not hold. `otto reservation whoami` shows who otto thinks you
are, and `otto --lab my_lab reservation check` shows what you hold. Both, and
the break-glass override, are in {doc}`../cli/reservation/index`.
