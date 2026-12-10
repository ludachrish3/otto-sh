# Async patterns

*How-to guide.*

Run commands with `asyncio`: in order with `run`, side by side with `exec` and
`asyncio.gather`, or across the whole lab with `run_on_all_hosts` and
`do_for_all_hosts`, then read what each command returned. To run several
stateful command streams on one host at once, see {doc}`sessions`.

Every host method that talks to a device is a coroutine: you `await` it from an
`async def` function, and a script runs its top-level coroutine with
`asyncio.run()`. otto does its concurrency with `asyncio` alone. Run many
commands at once by awaiting them together on one event loop, not by starting
threads: a host's connection belongs to the event loop that opened it, and
using it from another running loop raises
{class}`~otto.host.loop_owner.HostLoopError`.

The examples run on `LocalHost`, the machine otto runs on, so you can try them
anywhere. Code written for `LocalHost` runs unchanged on a lab host from
`get_host()`. The doctests use `run(...)` to drive a coroutine; in a script,
use `asyncio.run(main())`.

## Run one command

`await host.run(...)` runs a command and returns a
{class}`~otto.result.Results`, one entry for each command it ran. `.only` is the
entry of a call that ran exactly one command:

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

{meth}`~otto.host.host.Host.run` types each command into the host's persistent
shell session, so shell state such as the working directory carries over from
one call to the next:

```{doctest}
>>> from otto.host import LocalHost
>>> host = LocalHost()
>>> run(host.run("cd /tmp"))
Results([CommandResult(status=<Status.Success: 0>, msg='', output='', parsed=None, command='cd /tmp', retcode=0, timed_out=False)], status=<Status.Success: 0>, msg='')
>>> result = run(host.run("pwd")).only
>>> result.output
'/tmp'
```

A complete script looks like this. It takes a host from the lab, runs a
command, and fails loudly if the command did not succeed:

```python
import asyncio

import otto


async def main() -> None:
    async with otto.open_context(lab="bench") as ctx:
        router = ctx.get_host("router1")
        result = (await router.run("uname -r")).only
        result.raise_for_status()
        print(f"{router.id} runs kernel {result.output}")


asyncio.run(main())
```

{doc}`python-library` explains `open_context` and the other ways to load a
lab from Python.

## Run several commands in order

Pass a list to {meth}`~otto.host.host.Host.run` to run the commands one after
another in the same session. The {class}`~otto.result.Results` has an
aggregate status plus one {class}`~otto.result.CommandResult` per command, in
order:

```{doctest}
>>> import asyncio
>>> from otto.host import LocalHost
>>> host = LocalHost()
>>> result = asyncio.run(host.run(["echo first", "echo second"]))
>>> result.status
<Status.Success: 0>
>>> [cr.output for cr in result]
['first', 'second']
>>> result.output
['first', 'second']
```

For a list, `timeout=` is one budget shared by every command in it: each
command gets what is left, and once the budget runs out, the commands not yet
run are skipped with `Status.Error`. To give one command a tighter limit, wrap
it in a {class}`~otto.host.ShellCommand` with its own `timeout`:

```python
from otto.host import ShellCommand

results = await host.run(
    [
        "systemctl stop app",
        ShellCommand(cmd="systemctl start app", timeout=20.0),
        "systemctl is-active app",
    ],
    timeout=60.0,
)
```

The default timeout is 30 seconds. Pass `timeout=float("inf")` for a command
that may legitimately run for as long as it needs.

## Run commands at the same time with `exec` and `asyncio.gather`

Use {meth}`~otto.host.host.Host.exec` when commands should run side by side.
Each `exec` call runs one command on a pooled session that no other call holds
({ref}`host-exec-pool`), and shares no shell state with the calls before it
({ref}`what the exec frame isolates <exec-frame-shell-state>`), so several of
them can be awaited together. `exec` returns a single
{class}`~otto.result.CommandResult`, so there is no `.only` to read:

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

`asyncio.gather` returns the results in the order you passed the calls, not
the order they finished.

On a host with a single console, such as an embedded board, `exec` shares the
one session and is not safe to call concurrently. What each kind of host's
`exec` shares with `run` is in {ref}`exec-session`.

### Choose between `run` and `exec`

| | `run` | `exec` |
| --- | --- | --- |
| Session | The host's persistent session; state carries over | A pooled session of its own; no state carries over |
| Safe to await concurrently | No (one shared shell) | Yes, on hosts with a session pool |
| Takes | One command or a list | Exactly one command |
| Returns | `Results` | `CommandResult` |
| Good for | Steps that depend on shell state (`cd`, `export`) | Independent commands in parallel |

Both take the same keyword arguments: `expects=`, `timeout=`, `log=`, `sudo=`,
`user=`, `terminal=` and `parse=`.

## Run a command on every host in the lab

Running the same work on every host at once is common enough that otto ships
two helpers for it, so you don't have to write the `asyncio.gather` yourself:

- {func}`~otto.fleet.run_on_all_hosts` runs one or more shell commands on every
  matching host.
- {func}`~otto.fleet.do_for_all_hosts` calls any async callable whose first
  argument is a host: a host method such as `UnixHost.put`, or a coroutine of
  your own.

Both return a `dict` keyed by host id. A host whose call raised contributes its
exception as its value instead of cancelling the other hosts, so every value is
either the call's result or a `BaseException`. Check each value before you
use it, as the examples below do.

Both helpers take the same selection options as `all_hosts()`: a `filter=`
function, the `pattern=` id regex, `include_containers=` and `include_local=`.
They reach exactly the hosts `all_hosts()` would yield, so you can target part
of the lab without filtering it yourself; {doc}`../setup/selecting-hosts` has
the rules. By default the calls run concurrently; pass `concurrent=False` to
run them one host at a time, for example when the hosts share a resource you
don't want hit in parallel.

### `run_on_all_hosts`: one or more commands, everywhere

```python
from otto.lab import run_on_all_hosts


async def check_all_hosts() -> None:
    """Run `uname -a` on every host at once."""
    results = await run_on_all_hosts("uname -a")
    for host_id, result in results.items():
        if isinstance(result, BaseException):
            print(f"{host_id}: error: {result}")
        else:
            print(f"{host_id}: {result.only.output}")


async def check_routers_only() -> None:
    """Run two commands, only on hosts whose id starts with `router`."""
    results = await run_on_all_hosts(
        ["uname -a", "uptime"],
        filter=lambda h: h.id.startswith("router"),
        timeout=10.0,
    )
    for host_id, result in results.items():
        if isinstance(result, BaseException) or not result.is_ok:
            print(f"{host_id}: failed")
```

Each value is the {class}`~otto.result.Results` of that host's `run`, so a
list of two commands gives two entries per host.

### `do_for_all_hosts`: any async callable

`do_for_all_hosts` takes an unbound async method, or any async callable whose
first argument is a host, and calls it on every matching host. Use it when the
work is more than a shell command: a file transfer, a multi-step workflow, or
a helper of your own. Extra positional and keyword arguments are passed on to
the callable after the host:

```python
from pathlib import Path

from otto.host import UnixHost
from otto.lab import do_for_all_hosts


async def deploy_firmware() -> None:
    """Copy a firmware file to every host at once."""
    results = await do_for_all_hosts(
        UnixHost.put,
        src_files=[Path("firmware.bin")],
        dest_dir=Path("/tmp"),
    )
    for host_id, result in results.items():
        match result:
            case BaseException():
                print(f"{host_id}: transfer failed: {result}")
            case _ if result.is_ok:
                print(f"{host_id}: transfer succeeded")
            case _:
                print(f"{host_id}: {result.status.name}: {result.msg}")
```

A coroutine of your own works the same way, as long as it takes the host
first:

```python
from otto.host import Host
from otto.lab import do_for_all_hosts


async def install_and_verify(host: Host, package: str) -> str:
    await host.exec(f"apt-get install -y {package}", sudo=True, timeout=300.0)
    result = await host.exec(f"dpkg -s {package}")
    return result.output


results = await do_for_all_hosts(install_and_verify, "nginx")
```

### When to write `asyncio.gather` yourself

The helpers cover most needs. Write the `gather` yourself only when they can't
express what you need, for example sending a *different* command to each host,
or coordinating several hosts inside one task graph:

```python
import asyncio

from otto.lab import all_hosts


async def mixed_workload() -> None:
    commands = {"switch-a": "show vlan", "switch-b": "show mac"}
    hosts = [h for h in all_hosts() if h.id in commands]
    results = await asyncio.gather(
        *(h.exec(commands[h.id]) for h in hosts),
        return_exceptions=True,
    )
    for host, result in zip(hosts, results):
        print(host.id, result)
```

Pass `return_exceptions=True` whenever one failing host should not cancel the
others.

## Read a command's result

Every command comes back as a {class}`~otto.result.CommandResult`, a frozen
dataclass. These are its fields and the helpers you read most:

| Attribute | What it holds |
| --- | --- |
| `status` | A {class}`~otto.utils.Status`: `Success`, `Failed`, `Error`, `Unstable`, `Skipped` or `NotRun` |
| `msg` | A human-readable reason when the command did not succeed; empty on success |
| `output` | The text the command printed, with exactly one trailing line end removed ({ref}`command-output-contract`) |
| `parsed` | What `parse=` made of `output`, else `None` ({doc}`parse-command-output`) |
| `command` | The command as it was issued |
| `retcode` | The command's exit status; `-1` when the command never ran |
| `timed_out` | `True` when the command was stopped by its timeout rather than exiting |
| `is_ok` | `True` when `status` counts as passing (`Success` or `Skipped`); `bool(result)` is the same |
| `exit_code` | The exit code the CLI would report: `0` when ok, the command's own `retcode` otherwise, `255` when it never ran |
| `raise_for_status()` | Returns the result when it is ok; raises {class}`~otto.result.HostCommandError` naming the command otherwise |

```{doctest}
>>> from otto import CommandResult, Status
>>> result = CommandResult(status=Status.Success, output="hi", command="echo hi", retcode=0)
>>> result.command
'echo hi'
>>> result.status.is_ok
True
>>> result.retcode
0
>>> result.timed_out
False
```

Check `is_ok` to decide whether a command succeeded. Only `Success` and
`Skipped` count as passing:

```{doctest}
>>> from otto import Status
>>> Status.Success.is_ok
True
>>> Status.Failed.is_ok
False
>>> Status.Error.is_ok
False
>>> Status.NotRun.is_ok
False
```

A {class}`~otto.result.Results`, what `run` returns, is itself a result and a
sequence of its commands' results:

| Attribute | What it holds |
| --- | --- |
| `status`, `msg`, `is_ok` | The aggregate: `Success` when every command is ok, otherwise the first failing command's status |
| `only` | The one entry when exactly one command ran; raises `ValueError` otherwise |
| `output`, `parsed` | Lists of every command's `output` and `parsed`, in order |
| `first_failure` | The first entry that is not ok, or `None` |
| `exit_code` | `0` when ok, otherwise the first failing command's `exit_code` |
| `raise_for_status()` | Returns the `Results` when every command is ok; raises for the first failure otherwise |

Iterate over a `Results`, index it (`results[0]`) or take its `len()` like a
list.

A command that fails returns a result rather than raising, so a script that
must stop on failure calls `raise_for_status()`:

```{doctest}
>>> from otto.host import LocalHost
>>> from otto.result import HostCommandError
>>> host = LocalHost()
>>> result = run(host.exec("exit 3"))
>>> result.status, result.retcode, result.is_ok
(<Status.Failed: 1>, 3, False)
>>> try:
...     result.raise_for_status()
... except HostCommandError:
...     print("stopped")
stopped
```

Under a dry run, `run` and `exec` return a {class}`~otto.result.NotRunResult`
with status `NotRun`; reading its `output` or `parsed` raises
{class}`~otto.result.CommandNotRunError` ({doc}`dry-run-contract`).
