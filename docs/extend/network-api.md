# Link & tunnel APIs

*Reference.*

Registering your own impairers and carriers, and driving links and
tunnels from Python. For the commands, see {doc}`../cli/link/index`
and {doc}`../cli/tunnel/index`.

## Custom link impairers

Impairment is pluggable the same way term/transfer backends are — see
{doc}`extending-backends` for the shared registration mechanism. A
`LinkImpairer` builds the shell commands for one placement's impairment:

```python
class LinkImpairer(ABC):
    host_families: ClassVar[frozenset[str]] = frozenset()

    @abstractmethod
    def apply_command(self, netdev: str, *, params: ImpairmentParams) -> str: ...
    @abstractmethod
    def read_command(self, netdev: str) -> str: ...
    @abstractmethod
    def clear_command(self, netdev: str) -> str: ...
    @abstractmethod
    def parse_read(self, output: str) -> ImpairmentParams | None: ...
```

The four whole-link methods are the class's obligations: a subclass that
leaves one out cannot be instantiated. The port-scoped `scoped_*` builders
and `parse_scoped` are optional, behind `supports_selectors`; a subclass
that leaves them alone keeps `--port` requests a loud capability error.

`otto.link.netem.NetEmImpairer` (`host_families = {"unix"}`) is the only
first-party registrant, built on `tc`/netem. A custom impairer registers
from an `init` module, before any lab data loads:

```python
# .otto/init.py — registered via [init] in .otto/settings.toml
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

    # parse `my-shaper show` output back into ImpairmentParams
    def parse_read(self, output: str) -> ImpairmentParams | None: ...


register_impairer("my_impairer", MyImpairer)
```

`host_families` is mandatory and non-empty — an impairer that could never
apply to any host family is rejected at registration time. Impairment is a
**Unix-host** capability today (the `impairer` field lives on the Unix host
spec; there is no embedded impairer analog).

Which impairer a placement host actually uses is resolved the same way as
`term`/`transfer`:

- The host's `valid_impairers` menu (defaults to `["netem"]`) gates what's
  selectable, the same as `valid_terms`/`valid_transfers`.
- The host's `impairer` field pins a specific selection from that menu.
- `[host_preferences]` in `.otto/settings.toml` can override the pin with an
  ordered preference list under the `impairer` key, product-wins-over-lab
  like `term`/`transfer` (see {ref}`host-preferences`):

  ```toml
  [host_preferences.".*"]
  impairer = ["my_impairer"]
  ```

- Resolution happens **per placement host** at impair time — in endpoint
  mode the link's two endpoints may legitimately resolve to different
  impairers.


## Custom impairers and `--port`

The scoped surface — `supports_selectors` plus the `scoped_*` command
builders and the scoped parser — is **optional** on a `LinkImpairer` (see
[Custom impairers](#custom-link-impairers)) and defaults off. A `--port`
request routed to a host whose impairer doesn't declare
`supports_selectors = True` is a loud capability error naming the impairer
and the host — never a silent fallback to whole-link impairment.

```{note}
**Tunnels are out of scope.** Port-scoped impairment is a link-only
feature: it operates on `otto.link` placements exclusively, and
`otto.tunnel` is untouched by it — there is no "impair a tunnel" surface.
Impairing a link that tunnel traffic happens to ride is still possible, as a
whole-link impairment (`tc` cannot know what a port belongs to).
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


## The link Python API

`otto link impair`/`repair`/`list` render the results of four functions in
`otto.link`, which your own code can call directly:

```python
from otto.link import ImpairmentParams, impair_link, read_link_states, repair_link

report = await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
for applied in report.applied:
    print(applied.placement.host_id, applied.placement.netdev, applied.params.describe())

states = await read_link_states(lab)  # every link's current impairment, list's feed

await repair_link(lab, ident="edge")
```

`selector` is the same optional keyword on both mutators — pass a `Selector`
to route through the port-scoped path instead of the whole-interface one;
omitted (the default), the whole interface is impaired or repaired. `end`
and `side` extend a selector to a port range and/or one port side (`dst` or
`src`), the same as the CLI's `--port START:END` and `--side`:

```python
from otto.link import Selector, impair_link, repair_link

report = await impair_link(
    lab,
    ident="edge",
    params=ImpairmentParams(delay_ms=200.0),
    selector=Selector(port=5201, proto="tcp"),
)
await repair_link(lab, ident="edge", selector=Selector(port=5201, proto="tcp"))

report = await impair_link(
    lab,
    ident="edge",
    params=ImpairmentParams(delay_ms=50.0),
    selector=Selector(port=5000, proto="tcp", end=5010, side="dst"),
)
await repair_link(
    lab, ident="edge", selector=Selector(port=5000, proto="tcp", end=5010, side="dst")
)
```

An overlapping selector that doesn't nest raises `ValueError` with exactly
the message the CLI prints — see
{doc}`Overlapping selectors <../cli/link/port-scoped>`.

`read_link_states`'s result shape follows: each `LinkState.by_direction`
value is a `DirectionState` (`whole: ImpairmentParams | None`, `scoped: dict[Selector,
ImpairmentParams]`, `foreign: bool` — at most one of `whole`/`scoped` is
ever populated, since the two are exclusive per placement) or `None` when
that direction's host couldn't be read this pass. When `impairable` is
`False`, `by_direction` is empty and `refusal: str | None` carries the reason
— the string `list` prints — covering both the structural refusals and the
live ones.

`find_link`, `repair_all`, and the
`ImpairReport`/`RepairReport`/`LinkState`/`Selector`/`DirectionState`/`ScopedState`
result types round out the surface. Nothing in this layer prints or knows
about exit codes — see the {doc}`API reference <../api/link>` for full
signatures.

## Custom tunnel carriers

Tunnel transport is pluggable the same way link impairment is — see
{doc}`extending-backends` for the shared registration mechanism. A
`TunnelCarrier` builds the argv for one tagged process's role:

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

All three are the class's obligations: a carrier that leaves one out cannot
be instantiated. Only the protocol is positional; otto passes the rest by
keyword.

`idle_timeout` is `None` unless the tunnel was added with `--idle-timeout`:
`None` means nothing the carrier launches may time out, and an int is the
seconds of silence after which a connection or flow may be dropped, but never
a listener.

Listing `udp` in `supported_protocols` obliges a carrier to keep datagram
boundaries between hops, the way the socat carrier does; a carrier that
cannot make that guarantee should not list `udp`.

`otto.tunnel.socat.SocatCarrier` (`supported_protocols = {"tcp", "udp"}`) is
the only first-party registrant, built on `socat`. A custom carrier
registers from an `init` module, before any lab data loads:

```python
# .otto/init.py — registered via [init] in .otto/settings.toml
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

`supported_protocols` is mandatory and non-empty — a carrier that could
never validate any tunnel is rejected at registration time. Select it per
tunnel with `otto tunnel add --carrier my_carrier`; the carrier applies
chain-wide (every hop in that one tunnel), and the choice isn't part of a
tunnel's identity or wire format — `remove` reaps a tunnel's processes by
pid regardless of which carrier built them.


## The tunnel Python API

Every `otto tunnel` command has a callable counterpart in `otto.tunnel` — see the
{doc}`API reference <../api/tunnel>` for full signatures:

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
    live = await discover_tunnels(lab)  # every tunnel on the hosts in scope
    report = await remove_tunnel(lab, tunnel_id=added.tunnel.id)
```

`get_lab()` is the run's scoped view ({ref}`project-scope-python`): `add_tunnel`
refuses a host outside the scope, and `discover_tunnels` and `remove_tunnel`
search only the hosts in it. To find or remove a tunnel on a host that has
since left the scope, pass `otto.context.get_context().unscoped.lab`, as
`otto tunnel list` and `remove` do.
