# Selecting hosts

*How-to guide.*

Pick the hosts an instruction or test works on: every host, a group narrowed
by a filter or an id pattern, or one particular device. To share one host's connection across tests, see
{doc}`host-scopes`.

An {term}`instruction` or a test reaches the lab's hosts through two calls from
{mod}`otto.lab`: {func}`~otto.fleet.all_hosts` for a group, and
{func}`~otto.lab.get_host` for one particular device.

## One call for every host

```python
from otto.lab import all_hosts


async def uptime_everywhere() -> None:
    for host in all_hosts():
        await host.run("uptime")
```

Prefer this to naming each host. The code is the same whatever the lab holds:
a lab with two routers and a lab with twenty run it unchanged, and a host
added later is picked up without an edit. "Every host" means the {term}`fleet`: the
hosts this run's projects select from the lab ([What the fleet
holds](#what-the-fleet-holds) has the detail).

## Narrowing with a filter function

`filter=` takes a function that receives each host and returns whether to keep
it. It can read anything the host carries: its class, products, resources,
element or id:

```python
from otto.lab import all_hosts

routers = list(all_hosts(filter=lambda h: h.id.startswith("router")))
gpu_hosts = list(all_hosts(filter=lambda h: "gpu" in h.resources))
```

A filter that rejects every host leaves an empty walk: the loop body never
runs, and {func}`~otto.fleet.run_on_all_hosts` and
{func}`~otto.fleet.do_for_all_hosts` return `{}`. The filter is called lazily,
as the walk yields, so it must not depend on how many hosts it saw before.

(allow-empty)=
### Refusing an empty selection

By default an empty selection is an empty loop, not an error. A step that needs at
least one host says so with `allow_empty=False`, a keyword-only option on
`all_hosts()`, `run_on_all_hosts()` and `do_for_all_hosts()`. The walk then
raises {class}`otto.lab.EmptySelectionError <otto.config.scope.EmptySelectionError>`
before it yields its first host, naming what emptied it: the filter function,
the pattern, or the `include_containers` / `include_local` flag:

```python
from otto.lab import all_hosts

for host in all_hosts(filter=lambda h: h.id.startswith("router"), allow_empty=False):
    ...  # reached only when at least one router exists
```

With `allow_empty=False` the filter is called once for every candidate host
before the first yield, because the walk must know the selection is non-empty.

## Narrowing by id regex

`pattern=` is the id-regex shorthand: a compiled regex fully matched against
each host's id. A {term}`host's id <host id>` is composed from its lab entry's
{term}`element`, board and slot ({ref}`host-identity` shows how), and
`host.id` is what patterns match; `host.name` is only a display name:

```python
import re

from otto.lab import all_hosts

routers = list(all_hosts(pattern=re.compile(r"router.*")))
```

The match is `re.fullmatch`, never `re.search`: `router` selects only the host
whose id is exactly `router`, so write `router.*` to select by prefix. A
pattern that matches nothing, or one whose every match is held out by
`include_containers` or `include_local` (see
[What the fleet holds](#what-the-fleet-holds)), is an empty walk too;
`allow_empty=False` ([above](#allow-empty)) refuses it.

Both may be given; a host must pass both. The walk applies its options in one
order: the fleet, then `pattern=`, then `include_containers` /
`include_local`, then `filter=`, so the filter sees exactly the hosts the walk
would otherwise yield.

A list comprehension over `all_hosts()` selects the same hosts, with one
difference: neither is an error when it keeps nothing, only an empty list.
Code that needs at least one host says so itself, or passes `allow_empty=False`
to the walk:

```python
from otto.lab import all_hosts

servers = [h for h in all_hosts() if h.id.startswith("server")]
assert servers, "this test needs at least one server in the lab"
```

## Grouping recipes

A `filter=` function can read any attribute of a host. Each recipe below is
one walk with one filter.

By kind:

```python
from otto.host import UnixHost
from otto.lab import all_hosts

unix_hosts = list(all_hosts(filter=lambda h: isinstance(h, UnixHost)))
```

By element, the device a host belongs to ({doc}`../configuration/lab/elements`
defines elements in the lab file):

```python
from otto.lab import all_hosts

gateway_hosts = list(all_hosts(filter=lambda h: h.element.name == "gateway"))
```

By element metadata, the free-form table the lab author wrote on the element
(a host has its own `metadata` table too):

```python
from otto.lab import all_hosts

rev2 = list(all_hosts(filter=lambda h: h.element.metadata.get("hw_version") == "rev2"))
```

Two groups from one walk, where a plain loop is the simpler tool:

```python
from otto.lab import all_hosts

servers, others = [], []
for h in all_hosts():
    (servers if h.id.startswith("server") else others).append(h)
```

A regex and a filter together, the regex narrowing by id and the filter by
anything else:

```python
import re

from otto.host import UnixHost
from otto.lab import all_hosts

unix_servers = list(
    all_hosts(pattern=re.compile(r"server.*"), filter=lambda h: isinstance(h, UnixHost))
)
```

`all_hosts()` is annotated as yielding {class}`~otto.host.host.Host`: with the
flags it can yield a container or the built-in `local` host as well as a
remote host.

## Remote hosts only, typed

Code that reads an attribute only a remote host has (`ip`, `creds`,
`lab_entry`) walks {func}`~otto.fleet.all_remote_hosts` instead. It is the
same walk, typed as yielding {class}`~otto.host.RemoteHost`, so a type checker
accepts `h.ip` with no `isinstance` in between:

```python
from otto.lab import all_remote_hosts

addresses = {h.id: h.ip for h in all_remote_hosts()}
routers = list(all_remote_hosts(filter=lambda h: h.ip.startswith("10.1.")))
```

It takes `pattern=`, `filter=`, `allow_empty=` and the per-call overrides,
and forwards them to `all_hosts()`, so for the same arguments it yields the
same hosts: the default fleet holds only remote hosts. The filter is only
ever called with a remote host. It has no `include_local=` or
`include_containers=`, because the `local` host and a container are not remote
hosts. Through a project's own view (`self.ctx.all_remote_hosts()`), it leaves
out the containers that project owns, which `self.ctx.all_hosts()` yields.

With `allow_empty=False` it raises
{class}`~otto.lab.EmptySelectionError` as `all_hosts()` does. If every host
the selection named was a container or the `local` host, the error's
`narrowed_to` is `"RemoteHost"` and its message says to use `all_hosts()` with
the flags to walk them.

`h.element` is set on every host of the default walk. A walk that opts in to
`local` or containers, or one through a project's own view (below), can yield
a host with no element, so guard the recipes that read it:
`h.element is not None and ...`.

## Acting on a group at once

{func}`~otto.fleet.run_on_all_hosts` runs the same commands on every matching
host concurrently, and {func}`~otto.fleet.do_for_all_hosts` calls any async
host method the same way (`UnixHost.exec` below is passed unbound, and runs
one command on a connection the host does not keep). Both take the same
selection options as `all_hosts()` (`filter=`, `pattern=`,
`include_containers=`, `include_local=`) and reach exactly the hosts it would
yield; neither takes a list you built yourself, so to act on one, loop over
it as in the `for` loop of the first section:

```python
from otto.host import UnixHost
from otto.lab import do_for_all_hosts, run_on_all_hosts


async def survey() -> None:
    versions = await run_on_all_hosts("uname -r", filter=lambda h: h.id.startswith("router"))
    uptimes = await do_for_all_hosts(UnixHost.exec, "uptime")
```

Each returns a dict from host id to the result or to the exception that host
raised, so one unreachable host never costs you the others' results. Check a
value with `isinstance(value, BaseException)` before using it. The
[async patterns page](../extend/async-patterns.md) covers both in full.

(what-the-fleet-holds)=
## What the fleet holds

`all_hosts()` walks the run's fleet of interest, which leaves out the built-in
`local` host and Docker container hosts. `all_hosts()`,
`do_for_all_hosts()` and `run_on_all_hosts()` all take `include_local=True`
and `include_containers=True` to add them. A walk through a project's own view
(`self.ctx.all_hosts()` in a `ProjectActions` override) also yields the
containers that project owns, without the flag. When the fleet admits no host,
the walk raises {class}`~otto.bootstrap.ProjectScopeError` rather than
touching nothing. {ref}`project-scope-hosts` says which hosts are in the fleet,
and [The fleet of interest](../cli/run/defaults.md#the-fleet-of-interest) how
a walk reaches them. {doc}`host-scopes` is about something else: how widely a
host's connection is shared.

## One specific host

```python
from otto.lab import get_host


async def reboot_dut() -> None:
    dut = get_host("dut1")
    await dut.run("reboot")
```

Use `get_host()` when you mean that device: a test pinned to one board. It
reaches any host the run may target, and `get_host("local")` always resolves
the {term}`local host`. A lab host outside the run's scope raises
`otto.lab.HostOutOfScopeError`, a `KeyError` naming the settings file to widen
({ref}`project-scope-hosts`). An id the lab does not hold raises
`UnknownHostError`, also a `KeyError`, naming the ids the run may target.
