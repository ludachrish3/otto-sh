# Using otto as a Python library

*How-to guide.*

Drive otto from your own async Python script, outside the `otto` CLI: load a
lab, run commands on its hosts, call instructions, run tests, collect coverage
and manage Docker stacks. To add a command under `otto run` instead, see
{doc}`../setup/writing-instructions`.

Typical uses are one-off automation, CI tooling and integration scripts that
work on lab hosts. Everything otto's CLI does is a library call first, so a
script can do the same work and decide for itself what to print and how to
exit.

otto ships inline type annotations under
[PEP 561](https://peps.python.org/pep-0561/) (a `py.typed` marker in the
installed package), so your type checker sees otto's real signatures rather
than treating `import otto` as untyped.

## A first script

This script loads the lab `bench`, runs a command on one host, runs another on
every host at once, and stops with an error if anything failed:

```python
import asyncio
import sys

import otto


async def main() -> int:
    async with otto.open_context(lab="bench") as ctx:
        router = ctx.get_host("router1")

        # run: the host's persistent shell, one Results per call
        result = (await router.run("uname -r")).only
        print(f"{router.id}: kernel {result.output} (exit {result.retcode})")

        # every host in the lab, concurrently
        results = await ctx.run_on_all_hosts("uptime")
        failed = [
            host_id
            for host_id, outcome in results.items()
            if isinstance(outcome, BaseException) or not outcome.is_ok
        ]
    # every host opened in the block is closed here, even if the block raised
    if failed:
        print(f"uptime failed on: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


sys.exit(asyncio.run(main()))
```

The rest of this page explains each piece: {ref}`how open_context loads the
lab <library-open-context>`, how to work with hosts and their results, and
the lower-level calls `open_context` is built from.

## Work with hosts

Inside an `open_context` block, take hosts from the context, or from the
module-level helpers, which read the active context:

| Call | Returns |
| --- | --- |
| `ctx.get_host("router1")`, `otto.get_host("router1")` | One host, by id; `KeyError` for an unknown id |
| `ctx.all_hosts()`, `otto.all_hosts()` | Every host this run targets, optionally narrowed by `filter=` or `pattern=` ({doc}`../setup/selecting-hosts`) |
| `await ctx.run_on_all_hosts(cmds)`, `await otto.run_on_all_hosts(cmds)` | A `dict` from host id to that host's `Results`, or the exception it raised |

A host's main methods are coroutines:

| Method | What it does | Returns |
| --- | --- | --- |
| `await host.run(cmds)` | Runs one command or a list, in order, in the host's persistent shell; `cd` and `export` carry over | {class}`~otto.result.Results` |
| `await host.exec(cmd)` | Runs one command on a session of its own, safe to await concurrently | {class}`~otto.result.CommandResult` |
| `host.open_session(name)` | Opens a named session with its own shell state ({doc}`sessions`) | a session, used with `async with` |
| `await host.put(src_files, dest_dir)` | Copies local files to a directory on the host | {class}`~otto.result.Result` |
| `await host.get(src_files, dest_dir)` | Copies files from the host to a local directory | {class}`~otto.result.Result` |
| `await host.close()` | Closes the host's connections | `None` |

Each command's result carries its `status`, `output`, `retcode`, `command`,
`timed_out` and `parsed`, plus `is_ok` and `raise_for_status()`.
{doc}`async-patterns` lists every field, shows how to run commands
concurrently, and covers `do_for_all_hosts` for work that is more than a shell
command.

```python
from pathlib import Path

import otto


async def collect_kernel_logs(dest: Path) -> None:
    async with otto.open_context(lab="bench") as ctx:
        for host in ctx.all_hosts(filter=lambda h: h.id.startswith("router")):
            dmesg = await host.exec("dmesg --level=err,warn", timeout=10.0)
            if not dmesg.is_ok:
                print(f"{host.id}: dmesg failed with exit {dmesg.retcode}: {dmesg.msg}")
                continue
            (dest / f"{host.id}.dmesg").write_text(dmesg.output)

            copied = await host.get(Path("/var/log/messages"), dest / host.id)
            if not copied:
                print(f"{host.id}: copying /var/log/messages failed: {copied.msg}")
```

`run` and `exec` return results whose exit code, output and timeout mean the
same on each kind of host they are checked on, except where a declared
exception says otherwise; {ref}`Command contracts <command-contracts>` says
where each promise is checked and lists the exceptions.

## What importing otto does

`import otto` and `import otto.config` do no I/O and run no project code.
`import otto` resolves each public name only the first time you use it
([PEP 562](https://peps.python.org/pep-0562/) lazy exports), so a bare import
stays cheap even in a process that never touches a lab. `import otto.config`
runs no project discovery and no user code either, but imports its submodules
at once. Nothing listed under `init` in `.otto/settings.toml` is imported just
because otto is on `sys.path`.

Loading the projects is a separate step, {func}`otto.bootstrap.bootstrap`: it
discovers the projects and imports every configured `init` module. It runs only
once per process; later calls return the same cached result. `open_context()`
calls it for you before it loads the lab, so any `@instruction`,
`@cli_command()` or `register_*_backend()` call in your project's `init`
modules has already run when the `async with` block starts:

```python
async with otto.open_context(lab="mylab") as ctx:
    ...  # your project's registered components are all live here
```

Test files are not imported at this point; only a pytest session, such as the
one {func}`~otto.suite.run.run_tests` starts ([below](#running-tests-from-python)),
imports them.

If you build the context yourself instead of using `open_context()`
([Bring-your-own-CLI](#bring-your-own-cli-lower-level-primitives)), call
`otto.bootstrap.bootstrap()` first if you need those registrations. Skipping it
is not an error; your script then sees only otto's own built-ins, not what your
project registers in `init`.

## Logging

Importing otto configures no logging. A bare `import otto` attaches only a
`NullHandler` to the `'otto'` logger: no handlers on the root logger, and no
logger levels changed. Opt in with one of two calls; either is undone with
{func}`reset <otto.logger.management.reset>`.

A script that works with your projects calls
{func}`otto.session.install_logging`. It installs otto's console the way the
CLI does, with every project's {ref}`[logging.levels] <logging-levels>` and
the filter for host output:

```python
from otto.session import install_logging

install_logging(log_level="INFO")
```

Underneath it is {func}`install <otto.logger.management.install>`, the plain
version, which knows nothing of projects:

```python
import logging

from otto.logger import install, reset

install(log_level="INFO")

logger = logging.getLogger(__name__)
logger.info("reachable through otto's console the moment install() returns")
```

`install()` attaches otto's console handler to the **root** logger, as the CLI
does, so every logger in the process (your script's, otto's own, and any
library's) is captured with nothing to register.
[Root capture: three postures](../architecture/utilities/logging.md#root-capture-three-postures)
explains how this fits beside the CLI's own setup and that of a pytest run.

Both calls take these keyword arguments:

| Argument | Default | What it does |
| --- | --- | --- |
| `log_level` | `"INFO"` | The console's level |
| `output_dir` | `None` | Also write the `console.log` and `verbose.log` pair that otto's CLI writes, in this directory |
| `overrides` | `None` | A table of per-logger minimum levels, merged over otto's own defaults: the same table {ref}`[logging.levels] <logging-levels>` sets for the CLI |
| `show_time` | `False` | Show a timestamp on each console line |

Calling `install()` again is safe: a repeated call changes levels or handlers
in place rather than adding duplicates. `overrides` add up across calls, so a
later call that leaves out a logger the first call named does not take it
back.

`reset()` undoes it: the root logger goes back to the handlers and level
`install()` found, and every logger whose level otto set, its defaults and
your `overrides` alike, returns to `NOTSET`. That is useful between runs in a
long-lived process, and in tests that want a clean slate.

(library-open-context)=

## Recommended: `open_context()`

`open_context()` is the one entry point you need for library use. It prepares
the run that `otto --lab` would, installs the context as the active one,
yields it, and tears everything down on exit, even if your code raises:

```python
import asyncio

import otto


async def main():
    async with otto.open_context(lab="mylab") as ctx:
        results = await ctx.run_on_all_hosts("uname -a")
        for host_id, result in results.items():
            print(host_id, result)
    # every host opened in the block is closed here, deterministically


asyncio.run(main())
```

Inside the block, the context is the active one, so the module-level
accessors work without passing `ctx` around:

```python
async with otto.open_context(lab="mylab") as ctx:
    # through the context
    for host in ctx.all_hosts():
        await host.run("uptime")

    # or the module-level accessors: same hosts
    for host in otto.all_hosts():
        await host.run("uptime")
```

`open_context` takes keyword arguments only:

| Parameter | Type | Default | Description |
|---|---|---|---|
| `lab` | `Lab \| str \| list[str]` | (required) | Lab names as `--lab` takes them (`"a+b"`, or a list, each item like one `--lab`), or a `Lab` object, used as given |
| `include_projects` | `list[str] \| None` | `None` | Force these projects active (one name per item, no comma-separated lists) |
| `exclude_projects` | `list[str] \| None` | `None` | Switch these projects off (one name per item) |
| `variant` | `"debug" \| "field" \| None` | `None` | The product variant, as `otto --field` and `--debug` select it ({ref}`variants <product-variants>`); `None` keeps the one already set (`"debug"` by default) |
| `dry_run` | `bool` | `False` | Log commands without running them ({doc}`dry-run-contract`) |
| `log_command_output` | `bool` | `True` | Stream command output to the otto logger |
| `holder` | `str \| None` | `None` | Check reservations as this user, as `--holder` does |
| `skip_reservation_check` | `bool` | `False` | Skip the reservation check, as `-R` does; logs a warning |

A `Lab` you pass keeps the products it was built with, so build it under the
same `variant` (call `set_variant` before `build_lab`). Containers started in
the block (`compose_up`) are added under the variant you pass. A nested
`open_context(variant=...)` inside another context is allowed: that is how a
script runs some work under another variant.

The project switches follow {doc}`../cli/projects`. Given lab names,
`open_context` builds the lab that `otto --lab` builds: from the projects'
`[[lab.sources]]`, their merged `[host_preferences]`, the inventory, and the
placeholder hosts of their declared containers
({doc}`../configuration/host-sources`). For a lab from somewhere else, built in
memory ([In-memory labs](#in-memory-labs-no-lab-file)) or loaded by your own
code, pass the `Lab` object. It is used as given: no sources, preferences or
placeholders are added, and the checks still run against it.

The context it installs is scoped as a scoped command's is: `ctx.lab` holds
only the hosts the run's projects target ({ref}`project-scope-python`). Unlike
the CLI, `open_context` does not refuse an empty scope; call
`ctx.require_targets()` if you want that check.

### When `open_context` refuses

`open_context` refuses where the CLI refuses, before your block runs:

| Exception | When |
| --- | --- |
| `ValueError` | A malformed lab string (`""` or `"a++b"`), or a `variant` other than `"debug"` or `"field"` |
| {class}`~otto.session.ProjectSelectionError` | An unknown project name, or one in both lists |
| {class}`~otto.session.ProjectLoadError` | An active project failed to load |
| {class}`~otto.session.LabBuildError` | No lab, an unknown lab, a bad lab source, or a broken inventory declaration |
| {class}`otto.labs.LabRepositoryError <otto.labs.errors.LabRepositoryError>` | Lab data that fails only when it loads |
| {class}`~otto.session.DependencyRefusedError` | An active project's Python requirement is not met |
| `ValueError` | A misconfigured `[reservations]` table (no `[reservations.json] path`, an unknown backend name) |
| {class}`~otto.reservations.check.MissingReservationError` | The lab needs a resource you do not hold |
| {class}`~otto.reservations.check.ReservationBackendError` | The reservation backend cannot be built or queried |

{doc}`../api/session` says what each session error carries.

What does not refuse is logged as a warning on the `otto.context` logger: the
load error of a project that is inactive for this run and that no active
project requires, and the warnings of the dependency check. Because otto
attaches only a `NullHandler` to the `'otto'` logger ([Logging](#logging)),
you see them once you configure logging yourself or call
`otto.session.install_logging`. A refusal carries them too, so they are not
lost when the block never runs: `ProjectLoadError.demoted` and
`DependencyRefusedError.warnings`.

### Reservations

`open_context` applies the reservation check the way `otto --lab …` does. When
a project's `[reservations]` configures a backend and you do not hold what the
lab needs, it raises {class}`~otto.reservations.check.MissingReservationError`,
whose `.report` lists each missing resource and who holds it.
`holder="name"` checks as another user (`--holder`);
`skip_reservation_check=True` is the `-R` override and logs a loud warning.
With no `[reservations]` anywhere, the check does nothing. To build and show
the check in your own CLI, see {doc}`reservation-library`.

```python
import asyncio

import otto
from otto.reservations import MissingReservationError


async def main() -> None:
    try:
        async with otto.open_context(lab="bench") as ctx:
            ...
    except MissingReservationError as e:
        raise SystemExit(f"bench is not yours yet:\n{e.report}") from e


asyncio.run(main())
```

## Calling an instruction by name

An `@instruction` function is an ordinary async function: you can call it
directly with its own signature. To call it by name instead, with the same
options handling `otto run` applies, use
{func}`~otto.instructions.run_instruction`:

```python
import asyncio

from acme_instructions.deploy import _DeployOpts

import otto
from otto.instructions import run_instruction


async def main():
    async with otto.open_context(lab="bench") as ctx:
        await run_instruction(ctx, name="deploy", opts=[_DeployOpts(debug=True)])


asyncio.run(main())
```

`_DeployOpts` is the options class of the `deploy` example in
[An instruction's own options class](../setup/writing-instructions.md#an-instructions-own-options-class).

`opts` is a list of options instances. For a standalone instruction, it holds
the instruction's own options instance and any registered `run` class you want
to set; for a project instruction, it holds its bodies' own options instances
and any registered `run` class. Either way, a registered class you leave out
takes its defaults. `run_instruction` returns what the instruction returns: it
prints nothing and decides no exit code.

An instruction whose project is inactive for the run is refused with
{class}`~otto.session.InstructionInactiveError`, as `otto run` refuses it, and
so is a project instruction for which no taking-part project declares a body
({doc}`../cli/run/defaults`).

## Bring-your-own-CLI: lower-level primitives

`open_context` runs the steps below, and each one is public, so you can run
them yourself (the `otto.session` functions are on {doc}`../api/session`).
Use this form when you need fine control, for example when a framework drives
the event loop and you cannot use `async with` at the top level.

1. `bootstrap()` discovers the projects and imports their `init` modules.
2. {func}`~otto.session.select_projects` checks `include_projects` and
   `exclude_projects`.
3. {func}`~otto.session.check_projects` refuses if an active project failed to
   load, or a project an active project requires did, and returns the load
   errors of the other inactive projects, which `open_context` logs.
4. For the field variant, call `otto.context.set_variant(value="field")`
   before building any context, and keep the binding it returns. The lab build
   picks each product's {ref}`variant <product-variants>` entry, and providers
   read the variant while the work runs, so set it before step 5 and reset it
   after step 10.
5. {func}`~otto.session.build_lab` builds the lab, unless you already have a
   `Lab` object. It takes the component lab names already split (`["a", "b"]`,
   not `"a+b"`).
6. {func}`~otto.reservations.build_reservation_gate` builds the reservation
   check from the projects' `[reservations]`; a backend that cannot be built
   refuses here, before any context exists. Skip it, as `-R` does, with
   `skip_reservation_check=True`.
7. Build an `OttoContext` with that lab and the selection's include and exclude
   lists (`include_projects=`, `exclude_projects=`). The run flags live on its
   policy ({class}`~otto.context.RunPolicy`) and are read-only on the context.
   Without `policy=`, the context copies the variant `set_variant` chose. A
   policy you pass is used as given, so it carries the variant too: a dry run
   under the field variant passes
   `policy=RunPolicy(dry_run=True, variant="field")`. Install the context with
   `set_context()`, which returns a binding.
8. {func}`~otto.session.check_dependencies` runs the
   [dependency check](../cli/env/index.md#the-dependency-preflight). It needs
   the installed context, because whether a project is active depends on the
   lab's hosts.
9. `gate.evaluate()`
   ({meth}`~otto.reservations.check.ReservationGate.evaluate`) refuses with
   `MissingReservationError` when you do not hold what the lab needs. It runs
   last, as on the CLI.
10. Do the work. Each host that connects registers with the event loop it
    connects on. On the way out, `ctx.sweep_loop(...)` closes the hosts the
    running loop owns; it is meant for a loop you drive yourself with a
    context you built. Inside `open_context`, `run_command` or `otto test` it
    raises, because a cleanup boundary holds the loop and closes those hosts
    itself ({doc}`../setup/host-scopes` has the rest). Then
    `reset_context(binding)` restores the earlier state, and
    `otto.context.reset_variant(token=variant_binding)` restores the earlier
    variant if you set one.

The smallest version keeps steps 1, 5, 7 and 10:

```python
import asyncio

from otto.bootstrap import bootstrap
from otto.context import OttoContext, RunPolicy, reset_context, set_context
from otto.session import build_lab


async def main() -> None:
    lab = build_lab(bootstrap().projects, labs=["mylab"])
    ctx = OttoContext(lab=lab, policy=RunPolicy(dry_run=False))
    token = set_context(ctx)
    try:
        router = ctx.get_host("router1")
        print((await router.run("uptime")).only.output)
    finally:
        try:
            await ctx.sweep_loop(asyncio.get_running_loop(), label="my script")
        finally:
            reset_context(token)


asyncio.run(main())
```

Skipping `check_projects` never widens what a walk over the hosts reaches.
The context's first walk raises {class}`~otto.session.ProjectLoadError` for a
load error that `check_projects` would have refused, and the error from a
broken environment (such as `OTTOPATH` naming a directory that does not exist)
propagates as raised.

Add back the checks you want, in the same order. If you add
`select_projects`, pass its result into the context as
`OttoContext(..., include_projects=tuple(selection.include),
exclude_projects=tuple(selection.exclude))`: `check_dependencies` decides
which projects are active from the context's switches.

To call a registered instruction by name instead of importing it, see
[Calling an instruction by name](#calling-an-instruction-by-name).

## Host lifetimes

There are three ways to manage a host's connection inside an `open_context`
block. All three are safe, because the end of the block closes whatever is
still open.

**Close it at the end of a block, with `async with`:**

```python
async with otto.open_context(lab="mylab") as ctx:
    async with ctx.get_host("router1") as host:
        await host.run("show version")
    # host.close() was called here; the connection is gone
```

**Pass the host around and let the block close it:**

```python
async with otto.open_context(lab="mylab") as ctx:
    host = ctx.get_host("router1")
    await configure(host)  # pass it wherever you like
# the end of open_context closes host
```

**Close it yourself, early:**

```python
async with otto.open_context(lab="mylab") as ctx:
    host = ctx.get_host("router1")
    await host.run("reboot")
    await host.close()  # the end of the block then has nothing to close
```

`close()` is safe to call more than once.

### Which event loop owns a host

A host registers with the event loop it first connects on, whether or not a
context is active, and that loop's cleanup closes it: the end of
`open_context`, the end of a `run_command`, or the shutdown of an `otto test`
runner ({doc}`../setup/host-scopes`). A host you use on a loop you drive
yourself, with none of those around it, is yours to close, like a file you
opened: use `async with` or `await host.close()`.

A host's connection belongs to the event loop that opened it. Using the host
from a different event loop while that one is still running raises
{class}`~otto.host.loop_owner.HostLoopError`; close the host on its own loop
first. Once the loop that opened it has closed, the next use reconnects.
After a forced interrupt (a second Ctrl-C, or the teardown deadline), host work
on that command's loop raises
{class}`~otto.host.loop_owner.HostLoopForcedError` instead; see
[Interrupts](../architecture/lifecycle.md#interrupts-two-stages-one-exit-code).

## In-memory labs (no lab file)

You do not need a `lab.json` on disk. Build a `Lab` from host dictionaries,
install it as the active context, and the module-level selectors (`all_hosts`,
`get_host`) work on it directly, which is useful for tests and quick scripts.
A host dictionary describes the host alone; its element is a separate
argument, the same `Element` that every host of that element shares. Selecting
hosts touches no network, so this runs as it is:

```{doctest}
>>> import re
>>> from otto.host import Element, create_host_from_dict
>>> from otto.lab import Lab
>>> from otto.context import OttoContext, set_context, reset_context
>>> from otto.lab import all_hosts, get_host
>>> hosts = [create_host_from_dict(spec, element=element) for spec, element in [
...     ({"ip": "10.0.0.11", "creds": [{"login": "admin", "password": "x"}]}, Element(name="test1")),
...     ({"ip": "10.0.0.12", "creds": [{"login": "admin", "password": "x"}]}, Element(name="test2")),
... ]]
>>> lab = Lab(name="unix", hosts={h.id: h for h in hosts})
>>> token = set_context(OttoContext(lab=lab))
>>> [h.element.name for h in all_hosts(filter=lambda h: h.element.name == "test2")]
['test2']
>>> [h.element.name for h in all_hosts(pattern=re.compile("test1"))]  # the id-regex shorthand
['test1']
>>> get_host("test1").element.name
'test1'
>>> reset_context(token)
```

A context you build by hand is scoped like any other
({ref}`project-scope-python`); here no project declares `[project]`, so every
lab host is in scope. The final `reset_context` restores the context that was
active before. Always pair it with `set_context`, or use `otto.open_context`,
which does both for you.

(library-output)=

## Where a library call writes its output

Three kinds of library call write files: a host's log methods (`get_logs`,
`get_product_logs`, `get_debug_logs`, and `log_dest()`, which names their
root), {func}`~otto.suite.run.run_tests` and
{func}`~otto.coverage.get.get_coverage`. Each picks its directory the same way,
through {func}`otto.output_dir.resolve_output_dir`:

1. the destination you pass (`dest=` or `output_dir=`), as given;
2. else the run's output directory: the one the CLI made for this command, or
   the `output_dir` of the installed context's policy
   (`RunPolicy(output_dir=...)`);
3. else a run directory of its own under the default output root,
   `$OTTO_HOME/otto-xdir`, named the way the CLI names the run of the matching
   command:

| Call | Run directory | Like the CLI's |
| --- | --- | --- |
| a host's log methods, `log_dest()` | `host/<timestamp>_get_logs/` | `otto host <id> get-logs` |
| `run_tests` | `test/<timestamp>/` | `otto test` |
| `get_coverage` | `cov/<timestamp>_get/` | `otto cov get` |

There is one such directory per kind of call per process, so the logs a script
fetches are found again through `log_dest()`, however many times it asks. The
directory is created by the first call that writes into it; asking
`log_dest()` alone creates nothing. Without an explicit destination or a run's
output directory, these calls never write to the current directory.

A library call never deletes old run directories: only an `otto` CLI run's
`--log-days` retention on the same output root does, so a script that runs
often without the CLI leaves `$OTTO_HOME/otto-xdir` to grow. The tree these
directories share with the CLI is described in
[Output directories](../cli/output-directories.md).

## Running tests from Python

`otto test` is a thin CLI wrapper around {func}`~otto.suite.run.run_tests`,
which runs tests through `pytest.main()` and returns a
{class}`~otto.suite.run.SuiteRunResult` instead of exiting the process.
{func}`~otto.suite.run.run_tests` and {class}`~otto.suite.run.RunOptions` are
exported at the top level (`otto.run_tests`, `otto.RunOptions`); the
exceptions below are in `otto.suite`.

```python
from acme_instructions import DeviceTestOptions  # registered for "test"

import otto
from otto.bootstrap import bootstrap

bootstrap()  # or: async with otto.open_context(lab="mylab") as ctx: ...

result = otto.run_tests(
    names=["TestDevice", "test_login"],
    run_options=otto.RunOptions(markers="not integration", cov=True),
    options=[DeviceTestOptions(firmware="2.1")],
)

if not result.passed:
    raise SystemExit(result.exit_code)

print(f"JUnit files under {result.output_dir}:")
for junit in result.junit_paths:
    print(junit)
```

`run_tests` takes keyword arguments only:

| Argument | Default | What it does |
| --- | --- | --- |
| `names` | `None` | Tests to run, in the forms the command line takes ({doc}`../cli/test/selection`) |
| `all_tests` | `False` | Run every test of every project taking part, like `otto test --all` |
| `run_options` | `RunOptions()` | The `otto test` options: markers, coverage, random order and the rest |
| `options` | `None` | Instances of options classes the tests read ({doc}`../setup/options-classes`) |
| `output_dir` | `None` | Where `junit.xml` goes ([below](#output_dir-precedence)) |

The {class}`~otto.suite.run.SuiteRunResult` it returns has `passed` (a
property), `exit_code`, `junit_paths`, `output_dir`, and for a stability run
`stability_report` and `stability_unstable`.

- **Names** take the same forms as on the command line: a test
  (`test_login`), a class (`TestDevice`, every test in it), or a class path
  (`TestB::test_plain`). `run_tests` runs one pytest session per project with
  a match, on the matched tests only, and folds the results into one
  `SuiteRunResult`. Tests run in collection order when `random_order=False`.
- **A name, a marker expression or `all_tests=True` is required.**
  `all_tests=True` takes no names and no `run_options.markers`. Called with
  none of the three, or with `all_tests=True` beside names or markers,
  `run_tests` raises `ValueError`.
- **`RunOptions` is the `otto test` options class itself.** What a field
  implies on the command line (`cov_report_dir` implies `cov_report`, which
  implies `cov`) it implies for a Python caller, and a contradiction (`cov=False`
  with a destination, a `cov_report_dir` that is or contains the staged
  `cov_dir/cov`, a `seed` with `random_order=False`) is refused when you build
  it.
- **`options=`** takes an instance of any options class. Tests read it with
  `ctx.options(Cls)`, and every other class with a field of the same name reads
  that field's value. A class you don't pass keeps the values of the command
  `run_tests` is called from, or its own defaults outside one
  ([The name is the key](../setup/options-advanced.md#the-name-is-the-key)).
- **Registrations happen in `bootstrap()`.** It imports each project's `init`
  modules, which is where options classes are registered, so call it (or
  `open_context()`, which calls it for you) before `run_tests`.
- **`bootstrap()` alone skips the CLI's checks.** A script without
  `open_context` gets no project selection (`-I` and `-E`), no load check (a
  project whose `init` module failed to import does not stop the run; whatever
  it would have registered is missing), no dependency check and no
  reservation check. Call {func}`~otto.session.select_projects`,
  {func}`~otto.session.check_projects` and
  {func}`~otto.session.check_dependencies` yourself if you want them
  ([Bring-your-own-CLI](#bring-your-own-cli-lower-level-primitives) gives their
  order), or run under `open_context()`.

### `output_dir` precedence

`run_tests` writes `junit.xml` (and, in stability mode,
`stability_report.txt`) into the directory
[every library call resolves the same way](#where-a-library-call-writes-its-output): `output_dir=`,
else the run's output directory, else a `test/<timestamp>/` run directory
under `$OTTO_HOME/otto-xdir`.

### Context handling

otto's fixtures (the `ctx` fixture, and the options tests read through it) use
the active {class}`~otto.context.OttoContext`. When no context is active, as in
the plain `bootstrap()` then `run_tests()` script above, `run_tests` installs a
minimal context with no lab for the length of the session and restores the
earlier state afterwards. That context has no hosts, so a test that calls
`ctx.get_host(...)` under it fails with the usual unknown-host error. Tests
that need lab hosts run under `open_context()`, with the `asyncio.to_thread`
pattern [below](#sync-api-async-callers). When a context is already active, it
is used as it is; its `output_dir` is filled in only for the session, and only
when it has none.

### Preflight

{func}`~otto.suite.run.prepare_run` checks that a run can save its files
before any host is touched. It prepares an explicit `cov_dir` and
`cov_report_dir` (creates them, or clears them under `overwrite_cov_dir` and
`overwrite_cov_report_dir`), proves they can be written, and refuses
`cov_tickets_json` without a `[coverage.tickets]` table.

`run_tests` calls it twice, both times before any host is touched: first only
to check, right after it reads the options and confirms there is something to
run, so a bad destination is refused before the scan for instrumented
products; then for real once coverage is decided on, so a run refused for
coverage (no `[coverage]` table configured, for example) never clears a
destination. Leave `cov_dir` and `cov_report_dir` unset (the default) to
collect into `<output_dir>/cov` and `<output_dir>/cov_report`, which are
always new and need no check.

A refusal is a {class}`~otto.coverage.config.DestinationError`, which names
the field and the path, and, only when the destination is not empty, the
`overwrite_*` field that would clear it; or an
{class}`~otto.params.OptionsValidationError` for a `cov_tickets_json` with no
`[coverage.tickets]` table. `otto test` prints the same message, spelled as
flags. A script can call `prepare_run` itself before a long run; it then clears
an `overwrite_*` destination on the spot:

```python
from pathlib import Path

from otto.coverage import DestinationError
from otto.suite import RunOptions, prepare_run

# A run directory: coverage stages into ./coverage-run/cov
opts = RunOptions(cov_dir=Path("./coverage-run"), overwrite_cov_dir=True)
try:
    prepare_run(opts)
except DestinationError as e:
    raise SystemExit(f"{e.field}: {e}") from e
```

`prepare_run(opts, dry_run=True)` checks without creating or clearing
anything.

### Sync API, async callers

`run_tests` is synchronous, even though the tests it drives are `async def`.
It calls `asyncio.run()` internally, for the coverage cleanup before the run
and the coverage collection after it, and `asyncio.run()` raises if an event
loop is already running. So calling it directly from `async def main()` fails.
Run it in a worker thread with `asyncio.to_thread` instead:

```python
import asyncio

import otto


async def main() -> None:
    async with otto.open_context(lab="bench"):
        result = await asyncio.to_thread(otto.run_tests, names=["TestDevice"])
    print("passed" if result.passed else f"failed with exit code {result.exit_code}")


asyncio.run(main())
```

The worker thread gets its own event loop for the session; your script's
loop keeps running while it waits.

### Exceptions

- {func}`~otto.suite.run.run_tests` raises
  {class}`~otto.suite.run.NoTestsMatchedError` (a `ValueError`) when the
  selection matches nothing at all: no projects, or no project with a matching
  test or marker.
- `run_tests` raises
  {class}`~otto.suite.selection.UnknownSelectionError` (also a `ValueError`,
  with suggestions for what you may have meant) when a name is a real typo
  against a non-empty set of tests. Catch it *before* `NoTestsMatchedError` if
  you handle both: both subclass `ValueError`, and the narrower one needs to
  win.
- Before any of these, the {func}`~otto.suite.run.prepare_run` check
  ([Preflight](#preflight)) can raise
  {class}`~otto.coverage.config.DestinationError` or
  {class}`~otto.params.OptionsValidationError`. Both are `ValueError`
  subclasses too, so the same narrower-first order applies if you catch
  `ValueError` broadly.

```python
from otto.suite import NoTestsMatchedError, UnknownSelectionError, run_tests

try:
    result = run_tests(names=["test_login"])
except UnknownSelectionError as e:  # a typo: the message suggests the right name
    raise SystemExit(f"otto: {e}")
except NoTestsMatchedError:  # nothing to run at all
    raise SystemExit("otto: no tests matched")
```

## Collecting coverage from Python

`otto cov get` and the end of an `otto test --cov` run both call one async
library function, `collect_coverage()`. It fetches the `.gcda` counters from
the lab's coverage hosts (Unix hosts and containers over the network,
embedded boards over the console), walking each host's instrumented
**products**, writes the `.otto_cov_meta.json` metadata file, and produces one
`capture.json` per host and product. A second async call,
`run_coverage_report()`, renders those captures as a multi-tier HTML report.
Both, with `resolve_report_inputs`, `clean_coverage`, `CollectResult` and the
exceptions below, are exported at `otto.coverage`.

`tier=` takes either a tier name or a {class}`~otto.coverage.tiers.TierConfig`
you have already resolved. Pass the object when you have called
{func}`~otto.coverage.tiers.resolve_get_tier` yourself (as `otto cov get` does,
to check the manual tier's `--ticket` requirement before fetching), so
`collect_coverage` does not resolve it a second time.

```python
import asyncio
from pathlib import Path

import otto
from otto.coverage import collect_coverage, resolve_report_inputs, run_coverage_report


async def main():
    async with otto.open_context(lab="mylab") as ctx:
        cov_dir = Path("./coverage-run/cov")

        # Fetch .gcda from every [coverage] host's instrumented products, write
        # the metadata file, and produce one capture.json per (host, product)
        # against the resolved tier.
        result = await collect_coverage(cov_dir, tier="manual", ticket="PROJ-123")
        print(f"{len(result.captures_written)} captures under {result.cov_dir}")
        for (host_id, product), product_dir in result.product_dirs.items():
            print(host_id, product, product_dir)

        # Resolve the same report inputs `otto cov report` does, then render an
        # HTML report from the collected cov/ directory. overwrite=True
        # re-renders into a directory that already holds a report (it is
        # cleared first); without it, a non-empty output_dir raises
        # DestinationError. Coverage configuration reads every parsed project,
        # as `otto cov report` does: ctx.unscoped.
        inputs = resolve_report_inputs(ctx.unscoped.projects)
        store = await run_coverage_report(
            [cov_dir], output_dir=Path("./coverage-run/report"), inputs=inputs, overwrite=True
        )
        if store is not None:
            print(f"{store.overall_pct():.1f}% overall ({store.file_count()} files)")


asyncio.run(main())
```

`ctx.unscoped` is the run's whole set of projects and hosts, beyond the
projects' scope ({ref}`project-scope-python`).

### `CollectResult`

`collect_coverage` returns a `CollectResult`:

| Field | Type | Description |
|---|---|---|
| `cov_dir` | `Path` | The directory the coverage landed in (the argument you passed) |
| `product_dirs` | `dict[tuple[str, str], Path]` | Each contributing `(host id, product)` pair and its staging directory |
| `produce` | `ProduceResult` | Every `(host, product)` pair's capture outcome: `.captured` (the pairs that captured), `.written` and `.failed`; empty when no `[coverage]` project resolved |
| `captures_written` | `list[Path]` | The `capture.json` files produced, one per captured pair (`produce.written`) |
| `clean` | `CleanReport \| None` | The counter reset after collection, when `clean_after_fetch` ran one |

### Exceptions to handle

Unlike the CLI, `collect_coverage` never swallows a failure. Wrap it if a
failed collection should not stop your script:

- `otto.coverage.CoverageConfigError` (a `ValueError`): no `[coverage]`
  section is configured for any of the resolved projects.
- `otto.coverage.NoCoverageDataError` (a `ValueError`): no `.gcda` was
  retrieved from any matched product. The message names every
  `host:product:cov_dir` it searched, or says that no host carried an
  instrumented product at all.
- `ValueError`: the tier name is ambiguous or unknown (only when `tier=` is a
  name or `None`; a `TierConfig` you pass skips that step).
- `otto.coverage.GitUnavailableError`: the project root is not inside a git
  repository, so captures cannot be tied to `base_commit`.
- `otto.coverage.CoverageCaptureError` (a `RuntimeError`): one or more products
  failed to capture. Every product was attempted; `e.result` holds every
  outcome, and `e.clean` the reset of the products that captured (when
  `clean_after_fetch` ran one). The failed products' counters stay on the
  host. Each product's message is in the combined error and in its
  `capture.failed`. A product fails when:
  - its `.gcda` no longer matches the current build's `.gcno` notes
    (`CoverageDataMismatchError`: the product was rebuilt after collection);
  - a `.gcda` cannot be paired with exactly one `.gcno` (`PairingError`, see
    {ref}`coverage-pairing-errors`);
  - the `gcov` tool cannot read the build's coverage format
    (`CoverageToolVersionError`, for example a clang build captured with GNU
    `gcov`);
  - the `gcov` the data needs is not installed (`CoverageToolMissingError`,
    which names the package);
  - gcov fails (`CaptureFailedError`).

`CoverageConfigError` and `NoCoverageDataError` both subclass `ValueError`, so
an existing `except ValueError` keeps working; catch them by name first to
tell them apart. `GitUnavailableError` and `CoverageCaptureError` both
subclass `RuntimeError`, so catch them *before* a bare `except RuntimeError`
to tell them apart. The end of `otto test --cov` logs these and leaves the
test run's verdict alone, whereas `otto cov get` reports each as a clean,
one-line error.

Every exception otto *defines* also subclasses `otto.errors.OttoError`, so one
`except OttoError` catches all of them when you don't need to tell them apart,
except `SyncPhaseInterrupt`, which is a plain `KeyboardInterrupt`.
`except OttoError` catches otto's *named* failures, not every exception otto
raises: a rejected argument is usually a plain `ValueError`, and `run_command`
and `run_tests` can raise `SystemExit`, which `except Exception` does not catch
either. {mod}`otto.errors` says which clause reaches which exceptions.

### `clean_after_fetch`

By default, once production is done, `collect_coverage` zeroes the counters of
exactly the `(host, product)` pairs that captured (Unix and container `.gcda`
and an embedded board's `reset_fn` alike), as `otto test --cov` does. A product
that failed to capture keeps its counters for the next collection.

Pass `clean_after_fetch=False` to skip that reset when you want to handle it
yourself, as `otto cov get` does with its `--clean` flag:
`clean_coverage(pairs=result.produce.captured)` resets just those pairs. To
zero the counters *before* a run instead, call `clean_coverage()`.

{doc}`../cli/cov/index` covers the whole CLI workflow, tier configuration and
the report format.

## Coverage: get, clean, report

The coverage commands are library functions first; `otto cov ...` calls them:

```python
import asyncio
from pathlib import Path

import otto
import otto.coverage


async def main() -> None:
    async with otto.open_context(lab="mylab"):
        report = await otto.coverage.get_coverage(
            output_dir=Path("coverage-out"), tier="manual", ticket="JIRA-123", clean=True
        )
        print(report.tier, report.captures, report.manual_captures)
        if not report.ok:
            for failed in report.clean.failed:
                print(failed.host, failed.product, failed.reason)

        cleared = await otto.coverage.clean_coverage()
        assert cleared.ok, cleared.failed


asyncio.run(main())
```

`get_coverage` returns a `GetReport`: `cov_dir`, `tier` (the resolved tier's
name), `captures` (one `capture.json` per collected host and product),
`manual_captures` (the copies written to the project's committed manual
store), `clean` (the reset after retrieval, when you asked for one) and `ok`.
`clean_coverage` returns a `CleanReport`, whose `failed` lists a
`FailedReset` (`host`, `product`, `result`, `reason`) for each reset that
failed, and whose `cleared` and `ok` say what worked.

Every input rule belongs to the library: an unknown tier, a manual tier
without a ticket, or an output directory that still holds counters from
another tier or commit raises
{class}`~otto.coverage.errors.CoverageInputError`, with a `field`. When you
leave `output_dir` out, it is resolved as for
[every library call](#where-a-library-call-writes-its-output). A failed counter reset is never just a
warning: `clean_coverage` reports it, and `otto test` raises
{class}`~otto.coverage.errors.CoverageCleanError`.

## Docker: build, deploy, tear down

The Docker commands are library functions first; `otto docker ...` calls
them:

```python
import asyncio

import otto
import otto.docker


async def main() -> None:
    async with otto.open_context(lab="mylab"):
        report = await otto.docker.compose_build("integration", provide={"db": "real"})
        for failed in report.failed:
            print(failed.project, failed.image, failed.result.output)

        stack = await otto.docker.deploy("integration", build=False)
        await stack.hosts["api"].run("./run-tests")

        torn = await otto.docker.teardown("integration")
        if not torn.ok:
            for host, results in torn.failed.items():
                print(host, [r.command for r in results])


asyncio.run(main())
```

- `compose_build(use_case, ...)` returns a `BuildReport`, whose `failed`
  lists each image that did not build (`project`, `image`, `result`) and whose
  `ok` is `True` when all did.
- `deploy(use_case, ...)` returns a `UseCaseStack`, whose `hosts` maps each
  service name to its container host.
- `teardown(use_case, ...)` returns a `TeardownReport`, whose `failed` maps
  each host to the commands that failed there.

`build_on(parent="test3", images=["api"])` builds one parent's images without
a use case, the way `otto docker build --parent test3 api` does; leave
`parent` out and the library picks it ({ref}`Which host <docker-which-host>`).
Every input rule belongs to the library: a missing or ambiguous parent, or an
unknown project or image name, raises
{class}`~otto.docker.observe.DockerVerbError` with a `field`.

The commands that observe a stack have the same shape:
{func}`~otto.docker.observe.list_containers`,
{func}`~otto.docker.observe.compose_logs` and the rest return an
{class}`~otto.docker.observe.ObserveReport` holding Docker's text for each
host, whole.

As a fixture, {func}`~otto.docker.deployed` deploys on entry and tears down on
exit; a failed teardown raises `HostCommandError` naming the host, so a stack
cannot be left standing without anyone noticing.
