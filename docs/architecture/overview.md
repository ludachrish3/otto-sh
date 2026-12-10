# Overview

otto is an asyncio test orchestrator: a command-line tool and a Python
library that drive *labs* of remote hosts (Unix machines over SSH or Telnet,
embedded targets over serial consoles, Docker containers) to deploy products,
run commands and tests, and collect metrics and coverage. Everything runs in
one process on one event loop: otto fans work out across hosts with asyncio,
never with threads.

This page is the map. It names the commands a user types, the layers of the
package beneath them, and the places where otto enforces its boundaries.
{doc}`lifecycle` then follows one invocation from start to finish.

## The first-party commands

Everything a user does goes through one of fifteen first-party command
groups. Each is an ordinary entry in the CLI command registry, registered by
`otto.cli.builtin_commands` through the same public
{func}`~otto.cli.registry.register_cli_command` call a third-party plugin
uses, with a lazy `"module:attr"` loader so nothing is imported until the
command is dispatched. Four of them (`init`, `env`, `cache` and `lab`)
diagnose every project source and are registered with `scoped=False`; the
rest are scoped to the projects the run selected.

| Command | What it does | Where it is explained |
| --- | --- | --- |
| `otto init` | Scaffold a new project, or check an existing one | {doc}`subsystems/bootstrap` |
| `otto env` | Create and maintain the workspace's orchestration environment | {doc}`../cli/env/index` |
| `otto cache` | Inspect, clear and prune otto's per-workspace caches | {doc}`subsystems/completion-cache` |
| `otto lab` | Inspect what the lab sources make of their files | {doc}`../cli/lab/index` |
| `otto inventory` | Inspect, export and diff the configured host inventory | {doc}`subsystems/data-boundary` |
| `otto host` | Run commands and transfer files on lab hosts; verbs are generated from Python methods | {doc}`subsystems/hosts` |
| `otto run` | Run a registered instruction (a procedure with lab access) | {doc}`subsystems/execution` |
| `otto test` | Run pytest tests by name, by marker expression, or all of them | {doc}`subsystems/execution` |
| `otto monitor` | Collect live metrics, serve the dashboard, replay a recording | {doc}`subsystems/monitoring` |
| `otto cov` | Generate coverage reports from `otto test --cov` output | {doc}`subsystems/coverage/index` |
| `otto docker` | Build images and deploy compose stacks on lab hosts | {doc}`subsystems/docker-hosts` |
| `otto link` | Inspect and impair the lab's static links | {doc}`subsystems/network` |
| `otto tunnel` | Create, list and remove host-resident tunnels | {doc}`subsystems/network` |
| `otto reservation` | Inspect and verify lab reservations | {doc}`subsystems/reservations` |
| `otto schema` | Export JSON Schema for `lab.json`, `settings.toml`, reservations and the inventory | {doc}`subsystems/data-boundary` |

The diagram below shows how the commands stand on shared machinery, and the
machinery on a small set of foundations. It draws nine of the commands; the
other six sit in the same layer.

```{graphviz}
digraph bigpicture {
    rankdir=TB;
    node [shape=box];
    compound=true;

    subgraph cluster_commands {
        label="the nine first-party commands (otto <command>)";
        run; test; host; monitor; cov; docker; reservation; schema; init;
    }

    subgraph cluster_shared {
        label="shared lifecycle machinery";
        cli [label="CLI registry + lazy dispatch"];
        boot [label="bootstrap\n(discovery + registration)"];
        ctx [label="OttoContext + loop registries"];
    }

    subgraph cluster_subsystems {
        label="subsystems";
        hosts [label="host subsystem\nsessions · connections · transfer"];
        tests [label="test runner\n(run_tests + pytest plugins)"];
        observers [label="monitor + coverage\npipelines"];
        data [label="data boundary\nmodels · labs · settings"];
    }

    subgraph cluster_foundation {
        label="foundations";
        registry [label="Registry engine"];
        result [label="Result family"];
        logging [label="three-sink logging"];
    }

    run -> cli [ltail=cluster_commands, lhead=cluster_shared];
    cli -> hosts [ltail=cluster_shared, lhead=cluster_subsystems];
    hosts -> registry [ltail=cluster_subsystems, lhead=cluster_foundation];
}
```

Read {doc}`lifecycle` for the shared path every invocation walks
(bootstrap, dispatch, preamble and teardown) before its command takes over.

## Layer map

The package splits into four conceptual areas, and dependencies are meant to
point downward: a lower area that imports from a higher one is debt. The areas
are a way to read the package; they are not the layers tach enforces, which
are finer ({doc}`quality-gates` describes them). The declared dependency
graph has no import cycle, and tach refuses one: every file is in a tach
module, every module carries a role layer, and an import may reach only its
own layer or those below it. {doc}`modules` draws the declared dependency
graph from `tach.toml`, and says which layer a new module goes in.

**Foundation**: small modules with few dependencies, which everything else builds on.

| Module | Responsibility |
| --- | --- |
| {mod}`otto.registry` | The generic named-registry engine behind every extension seam |
| {mod}`otto.result` | The {class}`~otto.result.Result` family: statuses, payloads, exit codes |
| {mod}`otto.utils` | `Status`, small shared helpers, CLI signature overlays |
| `otto.logger` | The root-logger funnel installer, per-library levels, {class}`~otto.logger.mode.LogMode` |
| `otto.filesystem` | Network-filesystem detection (drives WAL-vs-DELETE and rotation choices) |
| `otto.console`, `otto.params`, `otto.version` | Rich console singleton, options→CLI parameter expansion, version resolution |

**Boundary**: where external data becomes trusted runtime objects.

| Module | Responsibility |
| --- | --- |
| `otto.models` | The data-model facade: pydantic specs for lab.json, settings.toml, env vars, monitor records; the host specs live in `otto.host.specs` and are exported from `otto.host`; this package still exports `ToolchainSpec` and the nine option specs (`SshOptionsSpec`, `TelnetOptionsSpec`, `SftpOptionsSpec`, `ScpOptionsSpec`, `FtpOptionsSpec`, `TftpOptionsSpec`, `NcOptionsSpec`, `SnmpOptionsSpec`, `RebootOptionsSpec`) |
| `otto.labs` | The lab model and its loader (`labs/loader.py`, behind `otto.lab.Lab` and `otto.lab.load_lab`), the lab-repository (host source) protocol and the default JSON backend |
| `otto.config` | Parsing otto's inputs: the environment and each project's `settings.toml` |
| `otto.inventory` | The tool-agnostic host inventory beneath `lab.json` |
| `otto.creds` | Credentials looked up by inventory key, from a pluggable store |
| `otto.templating` | Jsonnet templates for labs and inventories |
| {mod}`otto.lab` | The public lab and fleet API: load a lab, reach its hosts, walk the fleet of interest |

**Domain**: the subsystems that do the work.

| Package | Responsibility |
| --- | --- |
| `otto.host` | Host classes, sessions, connections, transfers, privilege, power |
| `otto.suite` | `run_tests`, name resolution, the pytest plugins and their fixtures (`ctx`, `module_dir`, `test_dir`, `expect`, `monitor`), the artifact layout, `expect()` |
| `otto.monitor` | Metric collection, parsers, SNMP, the live dashboard |
| `otto.coverage` | The embedded gcov pipeline: fetch, merge, render, report |
| {mod}`otto.docker` | Image builds and compose lifecycles on parent hosts |
| {mod}`otto.reservations` | The reservation gate and its pluggable backends |
| `otto.link`, `otto.tunnel` | The static link model and its impairments; host-resident tunnels |
| `otto.kmodcov` | The `otto_kmodcov` kernel-module coverage library, shipped in the wheel |

**Application**: composition and the command-line edge.

| Module | Responsibility |
| --- | --- |
| {mod}`otto.bootstrap` | Two-phase composition root: discovery ({mod}`otto.config.project`'s), then contained user-code registration; the project accessors (`get_projects`, `get_env`, ...) read it |
| {mod}`otto.context` | {class}`~otto.context.OttoContext`: the per-invocation runtime and host lifecycle scope; the public facade over `otto.run_context`, where otto's own code reads it |
| `otto.fleet` | Internal: the active lab, its hosts and the fleet walks behind {mod}`otto.lab` |
| `otto.session` | The decisions that prepare a run, shared by the CLI and the library |
| `otto.init`, `otto.env` | The libraries behind `otto init` and `otto env` |
| `otto.cli` | The Typer app, the command registry, lazy dispatch, shell completion |

Two support packages sit alongside: `otto.testing` (conformance helpers
for third-party backends) and `otto.examples` (small, copyable reference
implementations, conformance-verified in otto's own suite).

## Where the boundaries are enforced

- **The CLI edge is lazy.** Importing `otto.cli` never parses project
  settings, so a malformed `settings.toml` cannot break `otto --help`. A bare
  `import otto` resolves its public names lazily (PEP 562), so library users
  pay only for what they touch.
- **The data edge is validated.** Everything that enters from JSON, TOML, or
  the environment passes through a pydantic spec exactly once (the host specs
  in `otto.host.specs`, the lab, inventory and settings specs in
  `otto.models`); see {doc}`subsystems/data-boundary`.
- **User code is contained.** Bootstrap frames per-file failures;
  registries reject duplicate names loudly and attribute every entry to the
  module that registered it; see {doc}`subsystems/registries`.

The lifecycle page and the subsystem pages together cover each first-party
command in depth, and {doc}`principles` collects the recurring design rules
the codebase holds itself to.
