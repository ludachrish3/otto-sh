# Selecting hosts

*How-to guide.*

Pick the hosts an instruction or a test works on: every host, a group narrowed
by a filter or an id pattern, or one particular device. To share one host's
connection across tests instead, see {doc}`host-scopes`.

An {term}`instruction` or a test reaches the lab's hosts through two functions
in {mod}`otto.lab`:

- {func}`~otto.fleet.all_hosts` walks a group of hosts. Use it whenever the
  code should work the same however many hosts the lab holds.
- {func}`~otto.lab.get_host` returns one host by its id. Use it when the code
  means one particular device.

Both read the lab that `otto --lab <name>` loaded, so the same code runs
unchanged against any lab.

## One call for every host

```python
from otto.lab import all_hosts


async def uptime_everywhere() -> None:
    for host in all_hosts():
        await host.run("uptime")
```

Prefer a walk to a list of host names. A lab with two routers and a lab with
twenty run the same code, and a host added to the lab later is picked up
without an edit.

"Every host" means the {term}`fleet`: the hosts this run's projects select
from the lab. It leaves out the built-in `local` host and Docker container
hosts unless you ask for them; [What the fleet holds](#what-the-fleet-holds)
has the details.

The same walk works inside a test:

```python
from otto.lab import all_hosts


async def test_every_host_has_a_shell() -> None:
    for host in all_hosts():
        result = (await host.run("echo ok")).only
        assert result.output == "ok", f"{host.id} answered {result.output!r}"
```

## Narrowing with a filter function

`filter=` takes a function that receives each host and returns whether to keep
it. The function can read anything the host carries: its class, its products,
its resources, its {term}`element` or its id.

```python
from otto.lab import all_hosts

routers = list(all_hosts(filter=lambda h: h.id.startswith("router")))
gpu_hosts = list(all_hosts(filter=lambda h: "gpu" in h.resources))
with_agent = list(all_hosts(filter=lambda h: any(p.name == "agent" for p in h.products)))
```

A filter can be a named function too, which reads better once the rule grows:

```python
from otto.host import UnixHost
from otto.lab import all_hosts


def is_rack_b2_switch(host) -> bool:
    """Unix hosts on a switch element in rack b2."""
    return (
        isinstance(host, UnixHost)
        and host.element.metadata.get("role") == "switch"
        and host.element.metadata.get("rack") == "b2"
    )


async def save_switch_configs() -> None:
    for switch in all_hosts(filter=is_rack_b2_switch):
        await switch.run("cp /etc/switch.conf /var/backups/switch.conf")
```

A filter that rejects every host gives an empty walk: the loop body never
runs, and {func}`~otto.fleet.run_on_all_hosts` and
{func}`~otto.fleet.do_for_all_hosts` return `{}`. The filter is called
lazily, as the walk yields each host, so it must not depend on how many hosts
it has already seen.

(allow-empty)=
### Refusing an empty selection

By default an empty selection is an empty loop, not an error. When your code
needs at least one host, pass `allow_empty=False`. It is a keyword-only
option on `all_hosts()`, `run_on_all_hosts()` and `do_for_all_hosts()`.

```python
from otto.lab import all_hosts

for host in all_hosts(filter=lambda h: h.id.startswith("router"), allow_empty=False):
    ...  # reached only when at least one router exists
```

The walk then raises
{class}`otto.lab.EmptySelectionError <otto.config.scope.EmptySelectionError>`
before it yields its first host. The message names what emptied the
selection, so you know what to change: the filter function, the pattern, or
the `include_containers` / `include_local` flag. For a pattern that matched
nothing in a four-host fleet, it reads:

```text
pattern 'router' fullmatches none of the 4 host(s) this run may walk,
so the selection is empty and nothing would be contacted.

Host patterns are FULL matches, never substring searches. To match by prefix,
append a wildcard — 'router.*' — wrapping any alternation first, as
'(router).*'.
```

For a named filter function that turned every host down, it names the
function and sends you to it:

```text
the filter 'is_rack_b2_switch' rejected all 4 host(s) the walk would have yielded,
so the selection is empty and nothing would be contacted. They are every one of the 4 host(s) this run may walk.

The filter function is the next edit: it returned a false value for every host
it was given.
```

A lambda is named "the filter". `EmptySelectionError` is a `ValueError`, so
code that wants to carry on without the hosts can catch it:

```python
import logging

from otto.lab import EmptySelectionError, all_hosts

logger = logging.getLogger(__name__)


async def restart_routers() -> None:
    try:
        for router in all_hosts(filter=lambda h: h.id.startswith("router"), allow_empty=False):
            await router.run("systemctl restart frr")
    except EmptySelectionError as exc:
        logger.warning(f"no router to restart: {exc}")
```

With `allow_empty=False`, the filter is called once for every candidate host
before the first host is yielded, because the walk must know that the
selection is not empty.

## Narrowing by id regex

`pattern=` is a shorthand for selecting by id. It takes a compiled regular
expression and matches it against each host's id in full. A
{term}`host's id <host id>` is built from its lab entry's element, board and
slot ({ref}`host-identity` shows how). `host.id` is what patterns match;
`host.name` is only a display name.

```python
import re

from otto.lab import all_hosts

routers = list(all_hosts(pattern=re.compile(r"router.*")))
edge_or_core = list(all_hosts(pattern=re.compile(r"(edge|core)-\d+")))
```

The match is `re.fullmatch`, never `re.search`. `router` selects only the host
whose id is exactly `router`; write `router.*` to select by prefix. A pattern
that matches nothing, or whose every match is held out by `include_containers`
or `include_local` (see [What the fleet holds](#what-the-fleet-holds)), is an
empty walk too, and `allow_empty=False` ([above](#allow-empty)) refuses it.

You can pass both `pattern=` and `filter=`; a host must pass both. The walk
applies its options in this order:

1. the fleet;
2. `pattern=`;
3. `include_containers` and `include_local`;
4. `filter=`.

So the filter sees exactly the hosts the walk would otherwise yield.

A list comprehension over `all_hosts()` selects the same hosts as a filter.
Neither raises when it keeps nothing; each gives an empty list. Code that
needs at least one host checks for it itself, or passes `allow_empty=False`
to the walk:

```python
from otto.lab import all_hosts

servers = [h for h in all_hosts() if h.id.startswith("server")]
assert servers, "this test needs at least one server in the lab"
```

## Grouping recipes

A `filter=` function can read any attribute of a host. Each recipe below is
one walk with one filter.

By kind, using the host's class:

```python
from otto.host import EmbeddedHost, UnixHost
from otto.lab import all_hosts

unix_hosts = list(all_hosts(filter=lambda h: isinstance(h, UnixHost)))
boards = list(all_hosts(filter=lambda h: isinstance(h, EmbeddedHost)))
```

By element, the device a host belongs to
({doc}`../configuration/lab/elements` defines elements in the lab file):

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

By an installed {term}`product`, from the products the lab puts on each host:

```python
from otto.lab import all_hosts

agent_hosts = list(all_hosts(filter=lambda h: any(p.name == "agent" for p in h.products)))
```

By whether otto can collect metrics from it, using
{func}`~otto.monitor.factory.is_monitorable`, which takes the host by keyword:

```python
from otto.lab import all_hosts
from otto.monitor import is_monitorable

sampled = list(all_hosts(filter=lambda h: is_monitorable(host=h)))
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

`all_hosts()` is annotated as yielding {class}`~otto.host.host.Host`, because
with its flags it can yield a container or the built-in `local` host as well
as a remote host. Type-checked code that uses an attribute only a remote host
has narrows with `isinstance(h, RemoteHost)` (or `UnixHost`) first.

`h.element` is set on every host of the default walk. A walk that opts in to
`local` or containers, or one through a project's own view (below), can yield
a host with no element, so guard the recipes that read it:
`h.element is not None and ...`.

## Acting on a group at once

{func}`~otto.fleet.run_on_all_hosts` runs the same commands on every matching
host at the same time, and {func}`~otto.fleet.do_for_all_hosts` calls any async
host method the same way. Both take the same selection options as
`all_hosts()` (`filter=`, `pattern=`, `include_containers=`, `include_local=`
and `allow_empty=`) and reach exactly the hosts it would yield. Neither takes
a list you built yourself; to act on one, loop over it as in the first section.

```python
from otto.host import UnixHost
from otto.lab import do_for_all_hosts, run_on_all_hosts


async def survey() -> None:
    versions = await run_on_all_hosts("uname -r", filter=lambda h: h.id.startswith("router"))
    uptimes = await do_for_all_hosts(UnixHost.exec, "uptime")
```

`UnixHost.exec` is passed unbound: `do_for_all_hosts` calls it as
`method(host, *args, **kwargs)` for each host. `exec` runs one command on a
connection apart from the host's shell session, so it carries no shell state
between calls.

Each call returns a dict from host id to that host's result, or to the
exception that host raised. One unreachable host never costs you the others'
results. Check each value before you use it:

```python
import logging
import re

from otto.lab import run_on_all_hosts

logger = logging.getLogger(__name__)


async def kernel_versions() -> dict[str, str]:
    results = await run_on_all_hosts("uname -r", pattern=re.compile(r"node.*"))
    versions = {}
    for host_id, value in results.items():
        if isinstance(value, BaseException):
            logger.warning(f"{host_id}: {value}")
        elif value.is_ok:
            versions[host_id] = value.only.output
    return versions
```

`run_on_all_hosts` gives each host a {class}`~otto.result.Results`, one entry
per command, so a list of commands runs in order on each host:

```python
from otto.lab import run_on_all_hosts


async def reset_agents() -> None:
    await run_on_all_hosts(
        ["systemctl stop agent", "rm -rf /var/lib/agent/cache", "systemctl start agent"],
        filter=lambda h: any(p.name == "agent" for p in h.products),
        timeout=60,
    )
```

`timeout` is each host's budget for its commands, 30 seconds by default. Pass
`concurrent=False` to either function to work through the hosts one after
another, for example to restart a cluster one node at a time:

```python
import re

from otto.lab import run_on_all_hosts


async def rolling_restart() -> None:
    await run_on_all_hosts("systemctl restart db", pattern=re.compile(r"db-\d"), concurrent=False)
```

The [async patterns page](../extend/async-patterns.md) covers both functions
in full.

(what-the-fleet-holds)=
## What the fleet holds

`all_hosts()` walks the run's fleet of interest. The fleet leaves out two
kinds of host:

- the built-in `local` host, the machine otto runs on;
- Docker container hosts.

`all_hosts()`, `do_for_all_hosts()` and `run_on_all_hosts()` all take
`include_local=True` and `include_containers=True` to add them:

```python
from otto.host import DockerContainerHost
from otto.lab import all_hosts

containers = [h for h in all_hosts(include_containers=True) if isinstance(h, DockerContainerHost)]
```

A walk through a project's own view (`self.ctx.all_hosts()` in a
`ProjectActions` override) also yields the containers that project owns,
without the flag.

When the fleet admits no host at all, the walk raises
{class}`~otto.bootstrap.ProjectScopeError` rather than touching nothing. That
error points at a project's settings, not at your selection.
{ref}`project-scope-hosts` says which hosts are in the fleet, and
[The fleet of interest](../cli/run/defaults.md#the-fleet-of-interest) how a
walk reaches them. {doc}`host-scopes` covers something else: how widely a
host's connection is shared.

## One specific host

```python
from otto.lab import get_host


async def reboot_dut() -> None:
    dut = get_host("dut1")
    await dut.run("reboot")
```

Use `get_host()` when you mean that device, such as a test written for one
board. It reaches any host the run may target, and `get_host("local")` always
returns the {term}`local host`. `get_host()` does not connect: the connection
opens on the host's first command. It returns the same object every time for
the same id, so every caller shares one connection ({doc}`host-scopes`).

Two lookups fail, both with a `KeyError`:

- A lab host outside the run's scope raises
  {class}`otto.lab.HostOutOfScopeError <otto.config.scope.HostOutOfScopeError>`.
  Its message names the settings file to widen ({ref}`project-scope-hosts`).
- An id the lab does not hold raises `UnknownHostError`, whose message names
  the lab and the ids the run may target:

  ```text
  No host 'dut9' in lab 'bench'. Available: ['dut1', 'dut2', 'gateway1']
  ```

An existing `except KeyError` catches both.
