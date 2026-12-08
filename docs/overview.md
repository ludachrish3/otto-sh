# Overview

*Explanation.*

![Supported Python versions](_static/generated/python-badge.svg)

**otto**, Our Trusty Testing Orchestrator, deploys the software you build to
the machines you test it on, runs your tests there, and watches those machines
while the tests run. You use it from the `otto` command line or import it as a
Python library. Both give you the same model: a **lab** of **hosts**, a
**project** that says what to install and how to test it, and a small set of
calls that work the same way on every kind of host.

This page explains those ideas, with a small example of each. When you are
ready to try them, {doc}`install otto <installation>`.

## Who otto is for

otto is for developers and test engineers whose work reaches past their own
machine: deploying builds to a rack of servers, validating firmware on a
development board, running integration tests against a set of containers, or
collecting performance data while a test runs. It suits a lab of one virtual
machine as well as a lab of dozens of devices shared by a team.

## Where to start

- **I'm setting up a project**, new to otto, or adding products, tests and
  coverage → {doc}`Set up a project <setup/index>`.
- **I joined a project someone else set up** and want to run it →
  {doc}`Use a project <use/index>`.
- **I want to extend otto** with custom products, hosts, metrics, backends, or
  use otto as a Python library → {doc}`Extend otto <extend/index>`.
- **I'm looking something up** → the {doc}`CLI reference <cli/index>`,
  {doc}`configuration <configuration/index>` and {doc}`API <api/index>`.
- **I work on otto itself** → {doc}`Developing otto <developing/index>`.

## Two ways to use otto

The command line
: The `otto` command covers day-to-day work: {doc}`otto run <cli/run/index>`
  installs products and runs your own instructions, {doc}`otto test
  <cli/test/index>` runs your tests, {doc}`otto host <cli/host/index>` reaches
  one host, and {doc}`otto monitor <cli/monitor/index>` charts your hosts live.
  The {doc}`cli/index` documents every command.

The Python API
: The same hosts, tests and monitor are Python objects. Your instructions and
  tests use them, and so can your own scripts and tools. The {doc}`api/index`
  documents every public class and function.

The two meet in your project: the instructions and tests you write in Python
become commands on the `otto` command line.

::::{md-tab-set}
:::{md-tab-item} CLI
```console
$ otto --lab my_lab host router1 exec "uname -r"
```
:::
:::{md-tab-item} Python
```python
import otto

async with otto.open_context(lab="my_lab"):
    result = await otto.get_host("router1").exec("uname -r")
    print(result.output)
```
:::
::::

## Key concepts

### Hosts

A **host** is a machine otto can talk to. Each kind of machine has its own host
class, and together they form the host families:

| Host class | What it reaches | How |
| ---------- | --------------- | --- |
| {class}`~otto.host.unix_host.UnixHost` | Linux and BusyBox machines | SSH or telnet to a shell |
| {class}`~otto.host.local_host.LocalHost` | The machine otto runs on | Local processes, no network |
| {class}`~otto.host.embedded_host.EmbeddedHost`, {class}`~otto.host.embedded_host.ZephyrHost` | Firmware and RTOS targets | A serial console, often through telnet |
| {class}`~otto.host.docker_host.DockerContainerHost` | A container | `docker exec` on the host that runs it |

Every host shares the {class}`~otto.host.host.BaseHost` interface, so the same
code works on all of them:

- {meth}`~otto.host.host.Host.run` sends commands to the host's persistent
  shell session. State carries over between calls: a `cd` or an exported
  variable is still there for the next command.
- {meth}`~otto.host.host.Host.exec` runs one command on a session of its own,
  apart from the persistent shell and from other `exec` calls. On hosts that
  can open several sessions, such as Unix and local hosts, `exec` calls are
  safe to run side by side with `asyncio.gather()`. A serial console has only
  one session, so `exec` there shares it.
- {meth}`~otto.host.host.Host.send` and {meth}`~otto.host.host.Host.expect`
  drive an interactive program by writing input and waiting for a pattern.
- {meth}`~otto.host.host.Host.put` and {meth}`~otto.host.host.Host.get` copy
  files to and from the host.

```python
import asyncio
from pathlib import Path

from otto.lab import get_host

host = get_host("router1")

# One persistent shell: the cd still applies to the second command.
await host.run(["cd /var/log", "ls -1 | head -3"])

# Independent commands, run side by side.
kernel, uptime = await asyncio.gather(host.exec("uname -r"), host.exec("uptime"))

# Copy a build to the host.
await host.put(Path("build/agent"), Path("/opt/agent"))
```

The {doc}`cli/host/index` reaches the same verbs from the shell, one host at a
time, and {doc}`cli/host/families` lists what each family supports.

(overview-local-host)=
Every lab automatically contains a built-in `local` host: a
{class}`~otto.host.local_host.LocalHost` for the machine otto itself runs on,
usable as `otto host local <verb>` with no configuration. Commands that act on
the whole lab leave it out by default, so a deploy or a monitoring sweep never
operates on the machine running otto by accident; see
{ref}`the fleet of interest <fleet-of-interest>` for how to include it.

```console
$ otto host local exec "hostname"
```

### Results

Host verbs report their outcome as objects from {mod}`otto.result`.
{meth}`~otto.host.host.Host.run` returns {class}`~otto.result.Results`, a
sequence holding one {class}`~otto.result.CommandResult` per command, and
{meth}`~otto.host.host.Host.exec` returns one {class}`~otto.result.CommandResult`.
Each command result carries the command, its `output` and its `retcode`.

A result is true when the command succeeded and false when it failed, whatever
output it holds: an empty but successful result is true, and a failed result
that printed an error message is false. So `if not result:` is the way to check
for failure:

```python
results = await host.run(["mkdir -p /opt/agent", "test -w /opt/agent"])
if not results:
    for result in results:
        print(result.command, result.retcode, result.output)
```

The command line takes its exit codes from the same objects, the way `ssh`
does: a failing command's own return code, or 255 when the command never ran.
What those results promise, which kinds of host each promise is checked on,
and where a device cannot keep a promise, is on
{ref}`Command contracts <command-contracts>`.

### Labs

A **lab** is a named set of hosts and the routes between them, described in one
or more `lab.json` files (or Jsonnet templates that render to the same
format). Each host belongs to an **element**, one piece of equipment, and the
element says which labs it is in:

```json
{
  "labs": { "bench": {} },
  "elements": [
    {
      "name": "router1",
      "labs": ["bench"],
      "hosts": [
        { "ip": "10.0.0.5", "os_type": "unix",
          "creds": [{ "login": "admin", "password": "secret" }] }
      ]
    }
  ]
}
```

You choose a lab for each command with `--lab` (or `-l`), or set the `OTTO_LAB`
environment variable once. otto loads the lab at startup and makes every host
in it available to your instructions, tests and the monitor. To work with two
labs at once, join their names with `+`:

```console
$ otto --lab bench --list-hosts
$ otto --lab bench+rack2 --list-hosts
```

Hosts you cannot reach directly are reached through **hops**: SSH jump hosts
that otto tunnels through for you. Name the hop in the host's `hop` field, or
give `--hop` on the command line. Hops chain, so a path can run
`otto -> hop1 -> hop2 -> target`, and every file transfer protocol (SCP, SFTP,
FTP and netcat) works through them.

```json
{ "ip": "192.168.10.20", "os_type": "unix", "hop": "jump1",
  "creds": [{ "login": "admin", "password": "secret" }] }
```

{doc}`configuration/lab-config` covers lab files in full.

### Projects, project roots and OTTOPATH

otto works on **projects**. A project is a named unit: its identity is the
`name` in its `.otto/settings.toml`, and its optional `[project]` table scopes
it to labs and hosts.

A **project root** is the directory holding one copy of a project: its
`.otto/settings.toml`, its libraries and its tests. Two clones of one project
are two project roots, and otto refuses to load both at once.

```{include} examples/agent-skills/fragments/ottopath.md
```

A **workspace** is the set of projects active together: one `OTTOPATH` value.
Each workspace has its own home under `~/.otto` for the state otto derives.

Two other things keep their own names and always carry their qualifier:
Docker Compose's *compose project*, and the lab-data *repository* a team keeps
its lab files in.

The project's `.otto/settings.toml` tells otto where to find your Python
libraries, tests, instructions and lab data:

```toml
name = "my_project"
version = "1.0.0"

libs  = ["pylib"]
tests = ["tests"]
init  = ["my_instructions"]

[[lab.sources]]
key = "site-labs"
```

Relative paths resolve against the project root; see
{doc}`configuration/settings`. The `init` list names Python modules that otto
imports at startup, for every command: this is where you register your
instructions and options classes.

`key = "site-labs"` refers to a lab source that each user declares once in
their own `~/.otto/settings.toml`, pointing at their clone of the team's lab
repository. A project declares its own source only for lab data that belongs
to it ({ref}`choosing-where-a-lab-source-lives`). `[[lab.sources]]` is an
ordered list: declare several and otto combines them, later sources overriding
earlier ones one element (or one `labs` table entry) at a time; see
{doc}`configuration/host-sources`.

### Products

A **product** is a piece of the software under test that otto puts on hosts:
an artifact you built, the directory it is staged to on the host, and how to
install, uninstall and check it. Products are declared in `[[products]]`
tables:

```toml
[[products]]
name = "wordcount"
kind = "shell"
artifact = "build/src/wordcount/wordcount"
stage_dir = "/tmp/quickstart"
check = "test -x /tmp/quickstart/wordcount"
uninstall = "rm -f /tmp/quickstart/wordcount"
match = { id = "dut" }
```

The `kind` says what drives the install: `shell` runs the entry's command
strings, and `kmod`, `docker_image`, `docker_compose` and `embedded` handle
kernel modules, container images, compose stacks and firmware. `match` picks
the hosts that get the product. With products declared, one command installs
the lab, and another tells you whether it is installed:

```console
$ otto --lab example_lab run install
$ otto --lab example_lab run status
```

{doc}`setup/defining-products-and-tools` walks through declaring products, and
{doc}`cli/run/defaults` covers `install`, `status`, `uninstall` and `cleanup`.

### Instructions (`otto run`)

An **instruction** is an async function decorated with
{func}`@instruction() <otto.instructions.instruction>` that becomes a
subcommand of `otto run`. An instruction can use every host in the lab and can
take its own command-line options through Typer annotations:

```python
import logging
from typing import Annotated

import typer

from otto.instructions import instruction
from otto.lab import all_hosts

logger = logging.getLogger(__name__)


@instruction()
async def deploy(
    debug: Annotated[
        bool, typer.Option(help="Deploy debug products instead of field products.")
    ] = False,
):
    for host in all_hosts():
        await host.run(["echo deploying", "make install"])
    logger.info("Done")
```

```console
$ otto --lab my_lab run deploy --debug
```

The function name becomes the command name, with underscores turned into
hyphens: `async def check_disk` is `otto run check-disk`. `install`, `status`
and the other built-in commands under `otto run` are instructions too, shared
by every project; {doc}`setup/running-instructions` covers both kinds.

### Tests (`otto test`)

otto tests are pytest tests: `Test`-prefixed classes and `test_`-prefixed
functions in your project's test directories. Fixtures, `conftest.py`,
markers, `parametrize` and pytest plugins all work as pytest documents them.
Tests can be `async def` and reach the lab's hosts directly:

```python
import pytest

from otto.lab import get_host


class TestDevice:
    async def test_kernel_is_recent(self) -> None:
        result = await get_host("dut").exec("uname -r")
        assert result.output.startswith("6.")

    @pytest.mark.retry(3)
    async def test_service_answers(self, expect) -> None:
        result = await get_host("dut").exec("systemctl is-active agent")
        expect(result.output == "active", msg="the agent service is not running")
```

`otto test` runs them by class or test name, or by marker expression:

```console
$ otto --lab my_lab test TestDevice
$ otto --lab my_lab test -m smoke
$ otto --lab my_lab test --all
```

On top of pytest, every test gets otto's own markers (`ensure`, which brings
the lab to a state such as installed before the test, and `retry`), the
`timeout` marker from pytest-timeout, non-fatal assertions through the
`expect` fixture, a directory of its own for artifacts, and built-in
monitoring. See {doc}`setup/writing-tests` and
[What every test gets](setup/test-reference.md#what-every-test-gets).

A project can also add its own flags. It registers an **options class**, and
the class's fields become flags on the commands it names:
`verbs=otto.EVERY_VERB` for every command that accepts registered options, or
named ones such as `["test"]`. A test or an instruction reads the values with
`ctx.options(Cls)`, and code with no context (a product's hook) with
`otto.get_options(Cls)`. See {doc}`setup/options-classes`.

### Monitor (`otto monitor`)

The monitor collects live performance metrics (CPU, memory, disk and network)
from your hosts and serves an interactive web dashboard
({doc}`cli/monitor/index`):

```console
$ otto --lab my_lab monitor --live                           # every host, every 5 s
$ otto --lab my_lab monitor --live --hosts 'host1|host2' -i 2  # two hosts, every 2 s
$ otto --lab my_lab monitor --live --db metrics.db           # keep the session in a file
$ otto monitor metrics.db                                    # review a saved session later
```

`--hosts` takes a regular expression that must match the whole host ID, and a
review of a saved file needs no lab.

A test can also start a monitor of its own through the `monitor` fixture:
`await monitor.start(hosts=...)`, which otto stops for it when the test ends.
It collects without a dashboard; see
[Monitoring from a test](setup/test-recipes.md#monitoring-from-a-test).

### Coverage

When a product is built with coverage counters (gcov), otto collects them for
you. A plain `otto test` notices instrumented products and fetches their
counters after the run, with no flag needed; `--cov` and `--no-cov` force it on
or off. `otto cov report` then turns one or more runs into an HTML report:

```console
$ otto --lab my_lab test TestDevice
$ otto --lab my_lab cov report ~/otto-runs/test/<run>
```

Coverage can come in tiers, such as end-to-end tests, unit tests and manual
testing, reported together. {doc}`setup/coverage` sets a project up for it.

## What a session looks like

A session points otto at a project, then runs instructions and tests on a
lab's hosts and watches them:

```console
$ export OTTOPATH=/path/to/my_project
$ otto --lab my_lab --list-hosts
$ otto --lab my_lab run install
$ otto --lab my_lab run deploy --debug
$ otto --lab my_lab test TestDevice --firmware 2.1
$ otto --lab my_lab monitor --live
```

`--firmware` here is a flag the project added with an options class. Every
command ends by printing its output directory, where its logs and results
are. {doc}`use/joining` walks these commands on a project someone handed you,
and {doc}`setup/index` starts a project of your own.

## Where to go next

- {doc}`installation`: air-gapped installs, team setup, offline docs
- {ref}`team-setup-checklist`: one-time team setup (lab source, reservations, libraries)
- {doc}`setup/options-classes`: flags read by tests, instructions and product hooks
- {doc}`extend/extending-cli`: registering your own top-level `otto` commands
- {doc}`extend/python-library`: using otto as a Python library
- {doc}`architecture/index`: how otto is put together, for contributors and extenders
- {doc}`api/index`: the full API reference for every otto package
- {doc}`glossary`: the words these docs use, each with a short definition
