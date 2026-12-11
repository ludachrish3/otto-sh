# Async Patterns

*How-to guide.*

Run commands with `asyncio`: in sequence with `run`, concurrently with `exec`
and `asyncio.gather`, or across the lab with `run_on_all_hosts` and
`do_for_all_hosts`. To run several stateful command streams on one host at
once, see {doc}`sessions`.

## Running a single command

The simplest pattern: run one command and inspect the result.

```{doctest}
>>> import asyncio
>>> from otto.host import LocalHost
>>> host = LocalHost()
>>> result = asyncio.run(host.run("echo hello")).only
>>> result.status
<Status.Success: 0>
>>> result.output
'hello'
```

{meth}`~otto.host.host.Host.run` uses a persistent shell session, so
state like the working directory persists between calls:

```{doctest}
>>> from otto.host import LocalHost
>>> host = LocalHost()
>>> run(host.run("cd /tmp"))
Results([CommandResult(status=<Status.Success: 0>, msg='', output='', parsed=None, command='cd /tmp', retcode=0, timed_out=False)], status=<Status.Success: 0>, msg='')
>>> result = run(host.run("pwd")).only
>>> result.output
'/tmp'
```

## Running multiple commands sequentially

Pass a list of commands to {meth}`~otto.host.host.Host.run` to run them
in order and get back a {class}`~otto.result.Results` with an
aggregate status plus individual per-command results:

```{doctest}
>>> import asyncio
>>> from otto.host import LocalHost
>>> host = LocalHost()
>>> result = asyncio.run(host.run(["echo first", "echo second"]))
>>> result.status
<Status.Success: 0>
>>> [cr.output for cr in result]
['first', 'second']
```

## Running commands concurrently with asyncio.gather

Use {meth}`~otto.host.host.Host.exec` to run commands at the same time.
Each `exec` call runs on a pooled session no other call holds
({ref}`host-exec-pool`), and shares no shell state with the calls before it
({ref}`what the exec frame isolates <exec-frame-shell-state>`). Gathered
`run` calls are safe too, but they take turns on the host's one session, one
after the other ({ref}`session-one-call-at-a-time`):

```{doctest}
>>> import asyncio
>>> from otto.host import LocalHost
>>> host = LocalHost()
>>> async def concurrent_exec():
...     results = await asyncio.gather(
...         host.exec("echo one"),
...         host.exec("echo two"),
...         host.exec("echo three"),
...     )
...     return [r.output for r in results]
>>> run(concurrent_exec())
['one', 'two', 'three']
```

### One aggregate from concurrent commands: `Results.gather`

{meth}`Results.gather <otto.result.Results.gather>` runs the same way and hands
back one {class}`~otto.result.Results`, so a batch of concurrent commands reads
like a `run` of several: one status, `first_failure`, and a `msg` naming what
failed. Each await may give a `CommandResult` (`exec`) or a `Results` (`run`,
whose commands are taken in place), and the entries keep the order of the
arguments. If one await raises, the others are cancelled and finish before the
exception reaches you, so nothing is left running:

```{doctest}
>>> from otto import Results
>>> from otto.host import LocalHost
>>> host = LocalHost()
>>> res = run(Results.gather(host.exec("echo one"), host.exec("false"), host.exec("echo three")))
>>> [cr.output for cr in res], res.status.name
(['one', '', 'three'], 'Failed')
>>> res.msg
'1 of 3 commands failed: `false` exit 1'
```

### When to use run vs exec

| | `run` | `exec` |
| --- | --- | --- |
| Session | Persistent (state carries over) | A pooled session of its own; no state carries over |
| Gathered calls | Take turns on one shell, each getting its own result | Run at the same time |
| Use case | Sequential steps that depend on shell state | Independent commands in parallel |

## Multi-host concurrent operations

A common real-world pattern is running the same command on every host in the
lab concurrently.  Otto ships two helpers for this so you don't have to
hand-roll `asyncio.gather` every time:

- {func}`~otto.fleet.run_on_all_hosts` — the simplest
  case: run one or more shell commands on every matching host.
- {func}`~otto.fleet.do_for_all_hosts` — the general
  form: call any async `UnixHost` method (including user-defined
  coroutines that take a host as their first argument).

Both return a `dict[host_id, result | BaseException]`, with
`return_exceptions=True` baked in so one failing host cannot cancel the
others.  Per-host failures are always isolated — a host that raises
contributes its exception as that host's dict value instead of propagating,
so every value is either the callable's result or an exception.  That is
why the examples below `isinstance`-check (or `match` on) each value before
using it.  Both helpers take the same selection options as `all_hosts()` (a
`filter=` function, the `pattern=` id regex, `include_containers=` and
`include_local=`) and reach exactly the hosts it would yield, so you can
target a subset of the lab without pre-filtering yourself; see
{doc}`../setup/selecting-hosts` for the rules.

### `run_on_all_hosts` — one or more commands, everywhere

```python
from otto.lab import run_on_all_hosts


async def check_all_hosts():
    """Run 'uname -a' on every host concurrently."""
    results = await run_on_all_hosts("uname -a")
    for host_id, result in results.items():
        if isinstance(result, BaseException):
            print(f"{host_id}: ERROR - {result}")
        else:
            print(f"{host_id}: {result.only.output}")


async def check_routers_only():
    """Target just hosts whose id starts with 'router'."""
    results = await run_on_all_hosts(
        ["uname -a", "uptime"],
        filter=lambda h: h.id.startswith("router"),
    )
    ...
```

Pass `concurrency=False` to execute serially instead — useful when hosts
share a resource you don't want hammered in parallel. Left out, the walk
follows the run's own setting: at once, unless the run was started with
`--no-concurrency` ({doc}`../cli/concurrency`).

### `do_for_all_hosts` — any async callable

`do_for_all_hosts` takes an unbound async method (or any async callable
whose first argument is a host) and dispatches it across the lab.  This
is the right tool when the operation you need isn't just a shell command
— for example, a file transfer, a multi-step workflow, or a helper of
your own.

```python
from pathlib import Path
from otto.lab import do_for_all_hosts
from otto.host import UnixHost


async def deploy_firmware():
    """Push a firmware file to all hosts concurrently."""
    results = await do_for_all_hosts(
        UnixHost.put,
        src_files=[Path("firmware.bin")],
        dest_dir=Path("/tmp"),
    )
    for host_id, result in results.items():
        match result:
            case BaseException():
                print(f"{host_id}: transfer failed - {result}")
            case _ if result.is_ok:
                print(f"{host_id}: transfer succeeded")
            case _:
                print(f"{host_id}: {result.status} - {result.msg}")
```

You can also pass a user-defined coroutine that takes a host as its first
argument — handy for multi-step workflows:

```python
async def install_and_verify(host: UnixHost, package: str) -> str:
    await host.exec(f"sudo apt-get install -y {package}")
    result = await host.exec(f"dpkg -s {package}")
    return result.output


results = await do_for_all_hosts(install_and_verify, "nginx")
```

### When to fall back to raw `asyncio.gather`

The helpers cover the overwhelming majority of cases.  Drop down to
`asyncio.gather` directly only when you need something they don't
express — e.g. dispatching *different* commands to different hosts, or
coordinating cross-host synchronization inside the same task graph.
Your own `asyncio.gather` always runs its awaits at once: `--no-concurrency`
reaches otto's helpers and `Results.gather`, not a gather you write.

```python
import asyncio
from otto.lab import all_hosts


async def mixed_workload():
    hosts = list(all_hosts())
    # Each host runs a different command
    cmds = {"switch-a": "show vlan", "switch-b": "show mac"}
    results = await asyncio.gather(
        *(h.exec(cmds[h.id]) for h in hosts if h.id in cmds),
        return_exceptions=True,
    )
```

## Handling CommandResult results

{class}`~otto.result.CommandResult` is a frozen dataclass with a
`status`/`msg` base plus `output`, `parsed`, `command` and `retcode`:

```{doctest}
>>> from otto import CommandResult, Status
>>> result = CommandResult(status=Status.Success, output="hi", command="echo hi", retcode=0)
>>> result.command
'echo hi'
>>> result.status.is_ok
True
>>> result.retcode
0
```

Check the {attr}`~otto.utils.Status.is_ok` property to determine if a
command succeeded:

```{doctest}
>>> from otto import Status
>>> Status.Success.is_ok
True
>>> Status.Failed.is_ok
False
>>> Status.Error.is_ok
False
```
