# otto

![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)

**otto** — Our Trusty Testing Orchestrator — is a framework for deploying
products to remote hosts for testing and validation. It provides a CLI and a
Python API for running commands on remote systems, transferring files,
executing tests, and monitoring host metrics in real time.

## Who is otto for?

Otto is a general-purpose tool for developers and testers who need to interact
with one or more remote machines as part of their workflow — deploying builds,
validating firmware, running integration tests, or collecting performance
data.

## Two ways to use otto

- **CLI users** — interact with otto through the `otto host`, `otto run`,
  `otto test`, `otto monitor`, and `otto cov` commands, among others
  (`otto --help` lists them all).
- **API builders** — import otto's Python packages to build higher-level
  automation on top of hosts, tests, and the monitor.

## Installation

Otto requires **Python 3.10** or later. Install the latest release from PyPI into a
virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install otto-sh
```

The distribution is named `otto-sh`; the CLI command it installs is `otto`.
For development installs, building from a wheel, GitHub-release artifacts, and
air-gapped installation, see [docs/installation.md](docs/installation.md).

## Key concepts

### Hosts

A **Host** represents a machine otto can talk to. `UnixHost` connects over SSH or Telnet; `EmbeddedHost` (and its concrete `ZephyrHost`) drives a firmware/RTOS target over a serial console; `LocalHost` runs commands on the local machine with no network; `DockerContainerHost` targets a container. All extend a common `BaseHost` interface (`run`, `exec`, `send`/`expect`, and — on the networked hosts — `put`/`get`).

`run` executes a command on a host's persistent shell session (state like the
working directory and environment variables are preserved between calls).
`exec` runs each call independently of the persistent shell and of other
concurrent `exec` calls, making it safe to fan out via `asyncio.gather()`.

### Labs

Hosts can be reached through intermediate **hops** — SSH jump hosts that otto
tunnels through automatically. Hops can be chained for multi-hop paths
(`otto -> hop1 -> hop2 -> target`). All file transfer protocols (SCP, SFTP,
FTP, netcat) work through hops. Embedded hosts use their own `console`/`tftp`
transfer backends instead (see the embedded-hosts guide). Set the `hop` field
in a host's JSON definition, or pass `--hop` to `otto host`.

A **lab** is a named set of hosts and their topology, described in one or
more `lab.json` files. Otto loads labs at startup (via `--lab` or the
`OTTO_LAB` environment variable) and makes every host available to
instructions, tests, and the monitor. Multiple labs can be merged by
combining their names with `+` (`--lab lab_a+lab_b`).

A minimal lab, `bench`, with one element whose one host is `devbox`:

```json
{
    "labs": {"bench": {}},
    "elements": [
        {
            "name": "devbox",
            "labs": ["bench"],
            "hosts": [
                {
                    "ip": "10.0.0.5",
                    "os_type": "unix",
                    "creds": [{"login": "dev", "password": "secret"}]
                }
            ]
        }
    ]
}
```

The full format is in
[docs/configuration/lab-config.md](docs/configuration/lab-config.md).

### Projects and settings

Otto discovers your project through a `.otto/settings.toml` file at its
project root, the directory you list in `OTTOPATH` (the vocabulary is in
[docs/overview.md](docs/overview.md#projects-project-roots-and-ottopath)).
This file tells otto where to find your Python libraries, tests, run
instructions, and lab data:

```toml
name = "my_project"
version = "1.0.0"

libs  = ["pylib"]
tests = ["tests"]
init  = ["my_instructions"]

[[lab.sources]]
backend = "json"
paths = ["../lab_data"]
```

Relative paths resolve against the project root at load time. The `init`
list names Python modules that otto imports at startup — this is where you
register your instructions and shared options. `[[lab.sources]]` declares
where hosts come from, in order; several sources combine, with later ones
overriding earlier ones per host record.

### Instructions (`otto run`)

An **instruction** is an async function decorated with `@instruction()` that
becomes a subcommand of `otto run`. Instructions have full access to the
lab's hosts and can accept their own CLI options via Typer annotations:

```python
import logging
from typing import Annotated

import typer

from otto.instructions import instruction
from otto.lab import all_hosts

logger = logging.getLogger(__name__)


@instruction()
async def deploy(
    debug: Annotated[bool, typer.Option(help="Deploy debug products.")] = False,
):
    for host in all_hosts():
        await host.run(["echo deploying", "make install"])
    logger.info("Done")
```

```bash
otto -l my_lab run deploy --debug
```

### Tests (`otto test`)

otto tests are pytest tests: `Test`-prefixed classes and `test_`-prefixed
functions in your project's test directories. Fixtures, `conftest.py`, markers
and parametrize work as pytest documents them; an installed pytest plugin
loads when the project names it in `pytest_plugins` in `.otto/settings.toml`.
`otto test` runs them by name or marker expression. Its flags include those of
every options class a project registers for the `test` verb, and a test reads
their values with `ctx.options(...)`:

```python
import logging

from my_project_instructions import DeviceOptions  # the init module declares it

logger = logging.getLogger(__name__)


class TestDevice:
    async def test_device_reachable(self, ctx) -> None:
        logger.info(f"firmware={ctx.options(DeviceOptions).firmware}")
        assert True
```

```bash
otto -l my_lab test TestDevice --firmware 2.1
otto test --iterations 10 --threshold 95 TestDevice
```

Tests get pytest markers (`timeout`, `retry`, `ensure`, `parametrize`),
non-fatal assertions via the `expect` fixture, per-test artifact directories,
and built-in monitoring.

An options class is declared in an init module (a module listed in your
`init` setting), with the verbs whose flags it joins:
`@otto.options(verbs=["test"])` for flags only tests take, or
`@otto.options(verbs=["run", "test"])` for project-wide flags such as a device
type or a lab environment, which every instruction and every test run then
take.

### Monitor (`otto monitor`)

The monitor collects live performance metrics (CPU, memory, disk, network)
from one or more hosts and serves an interactive web dashboard. Live
collection is an explicit `--live`; a saved export is reviewed by naming it:

```bash
otto -l my_lab monitor --live                            # all hosts, default 5 s interval
otto -l my_lab monitor --live --hosts 'router.*' -i 2    # hosts whose id matches, faster polling
otto -l my_lab monitor --live --db metrics.db            # persist data for later viewing
otto monitor metrics.db                                  # review saved data (no lab needed)
```

A test can also start a monitor of its own through the `monitor` fixture:
`await monitor.start(hosts=...)`, stopped for it when the test ends.

### Coverage (`otto cov`)

Otto retrieves gcov code-coverage data from the systems under test and
renders multi-tier HTML reports — e2e, unit, and manual coverage merged
into a single per-line view:

```bash
otto -l my_lab test TestDevice --cov-report   # collect coverage and render the report after the run
otto cov report RUN_DIR                       # (re)render from a run's output directory
```

This works for GCC- and clang-built products on Unix hosts (`.gcda`
counters fetched over the network, cross-toolchains supported) — and for
embedded RTOS targets, where otto pulls coverage over the serial console
from an instrumented LLEXT extension. See
[docs/cli/cov/](docs/cli/cov/index.md) and its
per-build-type instrumenting subpages (GCC, clang, embedded).

## Quick-start example

1. **Set the environment** — point otto at your project and lab:

   ```bash
   export OTTOPATH=/path/to/my_project
   otto lab show my_lab --depth 1          # verify hosts are visible
   ```

2. **Run an instruction:**

   ```bash
   otto -l my_lab run deploy --debug
   ```

3. **Run tests:**

   ```bash
   otto -l my_lab test TestDevice --firmware 2.1
   ```

4. **Monitor hosts:**

   ```bash
   otto -l my_lab monitor --live
   ```

## Documentation

Hosted documentation: [otto-sh.readthedocs.io](https://otto-sh.readthedocs.io).

The same content lives under `docs/` and can be built locally with `make docs`
— the generated HTML is written to `docs/_build/html/`. Key entry points:

- `docs/setup/index.md` — install otto, scaffold a project, and build it out
- `docs/use/index.md` — drive a project someone else set up
- `docs/installation.md` — air-gapped installs, team setup, offline docs
- `docs/cli/` — one page per command, mirroring `otto`'s own command tree
- `docs/cli/host/` — the `otto host` verbs, who a command runs as, per-family support, capabilities and embedded hosts
- `docs/cli/cov/` — coverage collection & reports (GCC, clang, embedded)
- `docs/configuration/` — `settings.toml`, `lab.json`, host sources and options
- `docs/extend/index.md` — custom products, hosts, parsers, backends and library use
- `docs/api/` — full API reference for all otto packages
- `docs/architecture/` — how otto is designed, one page per subsystem
