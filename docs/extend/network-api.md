# Link and tunnel APIs

*Reference.*

The Python surface of `otto link` and `otto tunnel`: the functions that impair,
repair and read links and that add, find and remove tunnels, and the classes
you subclass to register your own impairer or carrier. For the commands
themselves, see {doc}`../cli/link/index` and {doc}`../cli/tunnel/index`.

Two terms used throughout:

- An **impairer** builds the shell commands that add delay, loss and other
  impairments to one network interface of a link. otto ships one, `netem`,
  built on `tc`.
- A **carrier** builds the commands that move one tunnel's traffic between
  hosts. otto ships one, `socat`.

Every function on this page is a coroutine unless it says otherwise, and none
of them prints or decides an exit code: the CLI renders what they return. The
{doc}`API reference for otto.link <../api/link>` and
{doc}`for otto.tunnel <../api/tunnel>` have every signature.

## The link Python API

`otto link impair`, `repair` and `list` render the results of functions in
`otto.link` that your own code can call. Each takes the lab to act on first:
inside an instruction or test, `otto.lab.get_lab()`.

```python
from otto.lab import get_lab
from otto.link import ImpairmentParams, impair_link, read_link_states, repair_link

lab = get_lab()

report = await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
for applied in report.applied:
    print(applied.placement.host_id, applied.placement.netdev, applied.params.describe())

states = await read_link_states(lab)  # every link's current impairment: what `list` shows

await repair_link(lab, ident="edge")
```

| Function | What it does | Returns |
| --- | --- | --- |
| `impair_link(lab, *, ident, params, from_host=None, expire=None, selector=None)` | Applies `params` to link `ident` (its id or its `name`), merged over what is already applied, and reads the result back | `ImpairReport` |
| `repair_link(lab, *, ident, selector=None)` | Clears the link's impairment and cancels its expiry timers | `RepairReport` |
| `read_link_states(lab)` | Reads every static link's current impairment; never raises for one link | `list[LinkState]` |
| `repair_all(*, lab)` | Repairs every static link in `lab`; never raises | `RepairAllReport` |
| `check_link(*, lab, ident, live=False, features=None, from_host=None)` | Checks how completely `netem` works on the hosts that would impair the link | `LinkCheckReport` |
| `find_link(*, lab, ident)` | Resolves a link id or name; a plain function, not a coroutine | `Link` |

`ImpairmentParams` takes `delay_ms`, `jitter_ms`, `loss_pct`, `corrupt_pct`,
`duplicate_pct`, `reorder_pct` and `rate`, all optional. Because a new
impairment merges over the current one, a second `impair_link` with only
`loss_pct` keeps the delay already applied, and an explicit `0` clears just
that one setting.

`find_link` raises `ValueError` when the name matches no link. A link it finds
is not always one you can impair: ask
{func}`~otto.link.impairment_refusal` before you act on it.

### Impair one port's traffic

`selector` is the same optional keyword on `impair_link` and `repair_link`.
Pass a {class}`~otto.link.Selector` to impair only the traffic of one port,
and leave it out (the default) to impair or repair the whole interface. A
selector's `end` and `side` extend it to a range of ports and to one side of
the connection (`"dst"` or `"src"`), as the CLI's `--port START:END` and
`--side` do:

```python
from otto.link import ImpairmentParams, Selector, impair_link, repair_link

iperf = Selector(port=5201, proto="tcp")
report = await impair_link(
    lab, ident="edge", params=ImpairmentParams(delay_ms=200.0), selector=iperf
)
await repair_link(lab, ident="edge", selector=iperf)

block = Selector(port=5000, proto="tcp", end=5010, side="dst")
report = await impair_link(
    lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), selector=block
)
await repair_link(lab, ident="edge", selector=block)
```

A selector that overlaps another without nesting inside it raises
`ValueError`, with exactly the message the CLI prints; see
{doc}`Overlapping selectors <../cli/link/port-scoped>`.

### What `read_link_states` returns

Each `LinkState` describes one link:

| Field | What it holds |
| --- | --- |
| `link` | The `Link` itself |
| `impairable` | `False` when otto cannot impair this link |
| `refusal` | When `impairable` is `False`, the reason, as the string `otto link list` prints; covers both the structural refusals and the ones found live |
| `by_direction` | For each flow direction, a `DirectionState`, or `None` when that direction's host could not be read this time; empty when `impairable` is `False` |
| `unreachable` | `True` when a host of the link did not answer |
| `read_errors` | For each direction that could not be read, why |

A `DirectionState` has `whole` (the `ImpairmentParams` applied to the whole
interface, or `None`), `scoped` (a `dict` from `Selector` to the
`ImpairmentParams` applied to that port's traffic) and `foreign` (`True` when
the interface carries a queueing setup that otto did not create). At most one
of `whole` and `scoped` is ever filled in, since the two are exclusive on one
interface.

The other result types, `ImpairReport` (`link_id`, `applied`, `plan`),
`RepairReport` (`link_id`, `cleared`, `timers_cancelled`, `unreachable`,
`plan`), `ScopedState` and `RepairAllReport`, are in the
{doc}`API reference <../api/link>`. Under a dry run, `plan` holds what would
have been done and no host is changed.

## Custom link impairers

Impairment is pluggable, the same way terminal and transfer backends are; see
{doc}`extending-backends` for the shared registration rules. A
{class}`~otto.link.LinkImpairer` builds the shell commands for one interface's
impairment. Its four whole-interface methods are required: a subclass that
leaves one out cannot be instantiated.

```python
class LinkImpairer(ABC):
    host_families: ClassVar[frozenset[str]] = frozenset()
    supports_selectors: ClassVar[bool] = False

    @abstractmethod
    def apply_command(self, netdev: str, *, params: ImpairmentParams) -> str: ...
    @abstractmethod
    def read_command(self, netdev: str) -> str: ...
    @abstractmethod
    def clear_command(self, netdev: str) -> str: ...
    @abstractmethod
    def parse_read(self, output: str) -> ImpairmentParams | None: ...
```

| Member | What it does |
| --- | --- |
| `host_families` | The host families the impairer works on, such as `{"unix"}`. Required and non-empty: an impairer that could never apply to any host is refused when it is registered. |
| `apply_command(netdev, *, params)` | The command that applies `params` to interface `netdev` |
| `read_command(netdev)` | The command that prints the interface's current impairment |
| `clear_command(netdev)` | The command that removes it |
| `parse_read(output)` | Turns `read_command`'s output back into `ImpairmentParams`, or `None` when nothing is applied |

{class}`~otto.link.NetEmImpairer` (`host_families = {"unix"}`) is the only
built-in impairer. Register your own from an `init` module, before any lab
data loads:

```python
# .otto/init.py, listed under [init] in .otto/settings.toml
from typing import ClassVar

from otto.link import ImpairmentParams, LinkImpairer, register_impairer


class MyImpairer(LinkImpairer):
    host_families: ClassVar[frozenset[str]] = frozenset({"unix"})

    def apply_command(self, netdev: str, *, params: ImpairmentParams) -> str:
        return f"my-shaper set {netdev} {params.describe()}"

    def read_command(self, netdev: str) -> str:
        return f"my-shaper show {netdev}"

    def clear_command(self, netdev: str) -> str:
        return f"my-shaper clear {netdev}"

    def parse_read(self, output: str) -> ImpairmentParams | None:
        # Turn `my-shaper show` output back into ImpairmentParams.
        ...


register_impairer("my_impairer", MyImpairer)
```

`register_impairer(name, cls, *, overwrite=False)` raises `TypeError` when
`cls` is not a `LinkImpairer` subclass, `ValueError` when its
`host_families` is empty, and {class}`~otto.registry.DuplicateRegistration`
when the name is taken and `overwrite` is `False`. `cls` can also be a
`"module:Class"` string, imported and checked when it is first used.

Impairment is a capability of Unix hosts today: the `impairer` field is on the
Unix host entry, and embedded hosts have no impairer.

### Which impairer a host uses

otto picks the impairer for each host it impairs the same way it picks `term`
and `transfer`:

- The host's `valid_impairers` list (`["netem"]` by default) limits what can
  be chosen, like `valid_terms` and `valid_transfers`.
- The host's `impairer` field picks one from that list.
- `[host_preferences]` in `.otto/settings.toml` can override that choice with
  an ordered preference list under the `impairer` key; the project's value
  wins over the lab's, as for `term` and `transfer` ({ref}`host-preferences`):

  ```toml
  [host_preferences.".*"]
  impairer = ["my_impairer"]
  ```

- The choice is made **for each host** when it is impaired, so in endpoint
  mode the two ends of one link may use different impairers.

## Custom impairers and `--port`

Impairing one port's traffic is optional for an impairer, and off by default.
An impairer that supports it sets `supports_selectors = True` and implements
the port-scoped builders: `scoped_root_command`, `scoped_band_command`,
`scoped_filter_commands`, `scoped_clear_selector_commands`,
`scoped_read_commands` and `parse_scoped`.

A `--port` request (or a `selector=`) that reaches a host whose impairer does
not set `supports_selectors = True` fails with an error naming the impairer and
the host. otto never quietly falls back to impairing the whole interface.

```{note}
Port-scoped impairment applies to links only: there is no way to impair a
tunnel. You can still impair the whole interface of a link that tunnel traffic
happens to cross, since `tc` cannot tell which tunnel a port belongs to.
```

## Custom impairers and the guard

On an interface otto depends on, otto builds a guarded tree: the
impairment sits behind a band that carries otto's login traffic unimpaired
(see {doc}`../cli/link/safety`). Building that tree is a second optional
surface on a `LinkImpairer`, behind `supports_guard`. It is absent by
default:

| Member | Default | What it returns |
| ------ | ------- | --------------- |
| `supports_guard` | `False` | Whether the impairer implements the members below. |
| `guarded_root_command(*, netdev, shape)` | raises `NotImplementedError` | The command that creates the classful root of a guarded `"whole"` or `"scoped"` tree. |
| `guard_filter_commands(*, netdev, guard)` | raises `NotImplementedError` | The commands that send the traffic of `guard` (an `otto.link.Guard`) to the unimpaired band, ahead of every selector. |
| `guarded_leaf_command(*, netdev, params)` | raises `NotImplementedError` | The command that applies `params` as the impaired leaf of a guarded whole tree. It must be idempotent. |
| `link_read_command(*, netdev)` | raises `NotImplementedError` | The command that reads the device's link line. otto refuses a guarded tree on a transmit queue length of 0. |
| `scoped_empty_condition(*, netdev)` | returns `None` | A shell test that is true when a scoped root carries no impairment leaf. `None` keeps the plain test, which checks for filters. An impairer whose guard filters stay on the root returns a test that reads its leaves. |

otto reads an interface back with `scoped_read_commands` and `parse_scoped`
whenever the impairer sets `supports_selectors` or `supports_guard`, and
`parse_scoped` returns the guard it found in `ScopedState.guard`. So an
impairer with `supports_guard = True` implements those two as well.

A custom impairer without `supports_guard` keeps working as before on
every interface that otto does not depend on. On an interface that otto
depends on, the impairment is refused before any host is changed:

```text
refusing to impair 'eth0' on 'test2': it carries otto's session (TCP port 22), and the host's impairer 'my_impairer' cannot build a guard
```

## The tunnel Python API

Every `otto tunnel` command has a counterpart in `otto.tunnel`:

```python
from otto.instructions import instruction
from otto.lab import get_lab
from otto.tunnel import add_tunnel, discover_tunnels, remove_tunnel


@instruction()
async def add_multi_hop_tunnel():
    lab = get_lab()
    added = await add_tunnel(
        lab, hosts=[("test1", None), ("test3", None), ("test2", None)], port=6001
    )
    print(added.tunnel.id, added.created)

    live = await discover_tunnels(lab)  # every tunnel on the hosts in scope
    for tunnel in live.tunnels:
        print(tunnel)

    report = await remove_tunnel(lab, tunnel_id=added.tunnel.id)
    print(report.removed_ids, report.unreachable)
```

| Function | What it does | Returns |
| --- | --- | --- |
| `add_tunnel(lab, *, hosts, port, protocol="tcp", dest=None, carrier="socat", idle_timeout=None, exist_ok=False, ensure=False)` | Builds a two-way tunnel along `hosts` and checks it came up; any failure removes everything it started | `AddedTunnel` |
| `add_tunnels(lab, *, hosts, ports, ...)` | The same for several ports along one path | `list[AddedTunnel]` |
| `discover_tunnels(lab)` | Finds the live otto tunnels on the hosts in scope; reports unreachable hosts rather than raising | `TunnelDiscovery` |
| `remove_tunnel(lab, *, tunnel_id)` | Stops one tunnel's processes and checks they are gone | `RemovedReport` |
| `remove_all_tunnels(*, lab)` | Stops every otto tunnel, whoever started it | `RemovedReport` |
| `check_tunnel(*, lab, hosts, port, protocol="both", dest=None, carrier="socat")` | Checks that a tunnel over `hosts` would work, by building a throwaway one on a scratch port and using it | `TunnelCheckReport` |

Each entry of `hosts` is a pair of a host id and an address to use for that
hop, or `None` for the host's own. `idle_timeout=None` keeps every connection
up until the tunnel is removed; a number drops a connection or UDP flow that
has been quiet for that many seconds, never the tunnel itself. With
`exist_ok=True`, a healthy tunnel that is already up with the same id and
settings is returned with `added.created` set to `False`; `ensure=True` also
rebuilds a matching tunnel whose processes are missing. Under a dry run,
`add_tunnel` and the remove functions return a plan (`plan`) and start or stop
nothing.

`get_lab()` is the run's scoped view of the lab ({ref}`project-scope-python`):
`add_tunnel` refuses a host outside the scope, and `discover_tunnels` and
`remove_tunnel` search only the hosts inside it. To find or remove a tunnel on
a host that has since left the scope, pass
`otto.context.get_context().unscoped.lab`, as `otto tunnel list` and `remove`
do.

## Custom tunnel carriers

Tunnel transport is pluggable the same way link impairment is; see
{doc}`extending-backends` for the shared registration rules. A
{class}`~otto.tunnel.TunnelCarrier` builds the argument list (argv) for each
process of a tunnel: the **ingress** on the first host accepts the client's
traffic, a **relay** on each middle host passes it on, and the **egress** on
the last host delivers it to the service.

```python
class TunnelCarrier(ABC):
    supported_protocols: ClassVar[frozenset[str]] = frozenset()
    requirements_command: ClassVar[str] = ""
    tools_description: ClassVar[str] = ""

    @abstractmethod
    def ingress_args(
        self, protocol, *, service_port, bind_ip, next_ip, carrier_port, idle_timeout=None
    ) -> list[str]: ...
    @abstractmethod
    def relay_args(self, protocol, *, carrier_port, next_ip, idle_timeout=None) -> list[str]: ...
    @abstractmethod
    def egress_args(
        self, protocol, *, service_port, deliver_ip, carrier_port, idle_timeout=None
    ) -> list[str]: ...
```

| Member | What it does |
| --- | --- |
| `supported_protocols` | The protocols the carrier can move, such as `{"tcp", "udp"}`. Required and non-empty: a carrier that could never serve any tunnel is refused when it is registered. |
| `requirements_command` | A shell command that checks a host has the carrier's tools |
| `tools_description` | A short description of those tools, used in the error when they are missing |
| `ingress_args(...)` | The argv that accepts client traffic on `service_port` and sends it on to `next_ip:carrier_port` |
| `relay_args(...)` | The argv for a middle hop, which passes the carrier port through |
| `egress_args(...)` | The argv that accepts the carrier traffic and delivers it to `deliver_ip:service_port` |

All three argv methods are required: a carrier that leaves one out cannot be
instantiated. Only `protocol` is positional; otto passes the rest by keyword.

`idle_timeout` is `None` unless the tunnel was added with `--idle-timeout`.
`None` means nothing the carrier launches may time out; a number is the
seconds of silence after which a connection or flow may be dropped, but never
a listener.

A carrier that lists `udp` in `supported_protocols` must keep datagram
boundaries between hops, as the `socat` carrier does. A carrier that cannot
guarantee that should not list `udp`.

{class}`~otto.tunnel.SocatCarrier` (`supported_protocols = {"tcp", "udp"}`) is
the only built-in carrier. Register your own from an `init` module, before any
lab data loads:

```python
# .otto/init.py, listed under [init] in .otto/settings.toml
from typing import ClassVar

from otto.tunnel import TunnelCarrier, register_carrier


class MyCarrier(TunnelCarrier):
    supported_protocols: ClassVar[frozenset[str]] = frozenset({"tcp"})
    requirements_command: ClassVar[str] = "command -v my-tool >/dev/null 2>&1 && echo ok || echo no"
    tools_description: ClassVar[str] = "my-tool"

    def _timeout_opts(self, idle_timeout):
        return [] if idle_timeout is None else ["--timeout", str(idle_timeout)]

    def ingress_args(
        self, protocol, *, service_port, bind_ip, next_ip, carrier_port, idle_timeout=None
    ):
        return [
            "my-tool",
            "listen",
            *self._timeout_opts(idle_timeout),
            f"{bind_ip}:{service_port}",
            f"{next_ip}:{carrier_port}",
        ]

    def relay_args(self, protocol, *, carrier_port, next_ip, idle_timeout=None):
        return ["my-tool", "relay", *self._timeout_opts(idle_timeout), str(carrier_port), next_ip]

    def egress_args(self, protocol, *, service_port, deliver_ip, carrier_port, idle_timeout=None):
        return [
            "my-tool",
            "deliver",
            *self._timeout_opts(idle_timeout),
            str(carrier_port),
            f"{deliver_ip}:{service_port}",
        ]


register_carrier("my_carrier", MyCarrier)
```

`register_carrier(name, cls, *, overwrite=False)` raises the same errors as
`register_impairer`, for a carrier whose `supported_protocols` is empty.

Choose the carrier for each tunnel with
`otto tunnel add --carrier my_carrier`, or `carrier="my_carrier"` in Python.
The carrier applies to every hop of that tunnel. It is not part of the
tunnel's identity: `otto tunnel remove` stops a tunnel's processes by process
id, whichever carrier started them.
