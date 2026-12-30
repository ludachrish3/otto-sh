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

Each command has to leave exactly its `params` on the interface. A kernel can keep a
parameter of the qdisc that is there when the command does not name it, as Linux does
for a rate, corruption and reordering of `netem`. Put the names of those fields of
`ImpairmentParams` in `kept_params`. Your builder then gets such a field as an
explicit zero (`0.0`, or `"0"` for the rate) when the impairment that is there has it and
the new one does not. The default is empty.

## Custom impairers and `--port`

The scoped surface — `supports_selectors` plus the `scoped_*` command
builders and the scoped parser — is **optional** on a `LinkImpairer` (see
[Custom impairers](#custom-link-impairers)) and defaults off. A `--port`
request routed to a host whose impairer doesn't declare
`supports_selectors = True` is a loud capability error naming the impairer
and the host — never a silent fallback to whole-link impairment.

One more member of that surface is optional for an impairer that supports
selectors: `scoped_clear_progress(*, qdisc_output, filter_output, clears)`.
otto asks when it paused an `--expire` timer and `parse_scoped` found no
selectors. It gets the two outputs of `scoped_read_commands` and a set of `(band,
selector)` pairs, one for each paused timer. It returns a dictionary with every
selector on the tree: `True` for a pair that is complete, `False` for one whose
own clear removed part of it. A timer may finish a clear that is `False`, and
the timer of a complete selector is kept. The default returns an empty
dictionary, and otto then removes the paused timers.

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
| `scoped_empty_condition(*, netdev)` | returns `None` | A shell test that is true when a scoped root carries no impairment leaf. `None` says that the impairer has no such test. What the timer of a port does then is [below](#custom-impairers-and-the-expire-timer). An impairer whose guard filters stay on the root returns a test that reads its leaves. |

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

## Custom impairers and received traffic

When only one end of a link is marked `netem_capable`, otto also impairs what
that end receives (see
[Where each direction is placed](../cli/link/impair.md#where-each-direction-is-placed)).
It makes an `ifb` device, redirects the received traffic to it, and asks the
impairer for its usual commands with that device as `netdev`. So there is no new
command to build. An impairer that works on any network device sets these:

| Member | Default | What it says |
| ------ | ------- | ------------ |
| `supports_ingress` | `False` | Whether otto may use the impairer on such a device. |
| `own_roots` | `[]` | Each text that `tc qdisc show` prints for a root this impairer writes, and for no other, such as `qdisc netem 6f74: root`. |
| `own_leaf` | `""` | With `supports_selectors`: the text that `tc qdisc show` prints for every impaired leaf under that root, such as `"parent 1:"`. |

Without `supports_ingress`, a direction the host receives is refused, and
`otto link list` shows `not supported by the host's impairer` for it:

```text
refusing to impair what 'test1' receives on 'eth1.100': the host's impairer 'my_impairer' can only impair what it sends; impair only that with --from test1
```

## Custom impairers and a half-built tree

A change that stopped halfway can leave a tree that `parse_scoped` cannot read, and
somebody else can have made one too. This is so for what a host sends and for what
it receives. An optional member tells otto whose it is:
`owns_parts(*, qdisc_output, filter_output)`. otto asks it when the root is one of
[`own_roots`](#custom-impairers-and-received-traffic) and `parse_scoped` returned
`ScopedState.foreign()`. It gets the same two outputs as `parse_scoped` and returns:

- `True` when your impairer could have written every qdisc and every filter in them.
  otto may then remove the tree, for example from a device of its own that nothing uses.
- `False` when it could not have written one of them. otto leaves the tree alone.
- `None`, the default, when it cannot tell. A device of otto's that no link places, or that
  [serves no interface](../cli/link/safety.md#a-device-that-serves-no-interface), stays
  while such a tree is on it.

When otto undoes a change of its own that failed, that is not enough. It removes only what the
commands of that change can have left. A second optional member reads that:
`parse_unfinished(*, qdisc_output, filter_output, band, selector, guard)` returns an
`otto.link.Unfinished`. It holds the tree without the impairment of that change (`rest`), the
parameters of its leaf (`params`), whether some of its filters are missing (`half`), and how many
commands of the guard took effect (`guards`). `None`, the default, says that the tree cannot be
explained like this. otto then leaves it as it is, and a warning says so.

A port range can take several filters, and the first ones alone are a smaller range, which
`parse_scoped` reads without an error. When `parse_unfinished` returns `None` and otto finds another
port in the band that it was about to use, it leaves that too, and the warning names the port. So a
change that was cut off can leave an impairment behind, for you to repair.

## Custom impairers and the expire timer

An [`--expire`](../cli/link/impair.md#--expire-auto-clearing) timer runs on the host
without otto. Before it deletes anything, it reads `tc qdisc show dev <netdev>` and
looks for a root qdisc of your impairer's. Tell it what to look for:

| Member | Default | What it says |
| ------ | ------- | ------------ |
| `own_roots` | `[]` | See [received traffic](#custom-impairers-and-received-traffic). The timer goes on when it finds one of these texts. |
| `root_pattern(*, port)` | returns `None` | A pattern for the root of a whole impairment, or with `port=True` for the root of port impairments. With it, the timer of one kind leaves the other kind alone. `None` means that `own_roots` is used for that kind. |
| `own_leaf` | `""` | See [received traffic](#custom-impairers-and-received-traffic). The timer of a port deletes the root only when this text is gone. Without it, the test of `scoped_empty_condition` decides, and without that one too, the empty root stays. |

The timer puts the whole output on one line and makes each run of white space one
space, so the line can end in a space. Then it runs `grep -E` with your pattern. otto reads the same pattern with Python's
`re`, so use only what both read alike: `[a-z0-9 ]*` works, and `\d` does not.

If your impairer has no `own_roots`, and no `root_pattern` for a kind, the timer of that kind cannot look.
It deletes the root qdisc that is there when it comes due, also somebody else's. The
timer of a port does that when `scoped_empty_condition` is true, or without that test when
no filter is left.

## Custom impairers and leftover impairments

`otto link repair --all` and `otto run cleanup` also clear impairments that no
link places, for example after a link was taken out of `lab.json`. otto knows
the built-in impairer's by the marks on them. For a custom impairer, set one
member:

| Member | Default | What it says |
| ------ | ------- | ------------ |
| `supports_host_scan` | `False` | Whether otto may look for the impairer's trees on every interface of a host, and clear the ones it finds. |

Set it to `True` only when all of these hold:

- `own_roots` is filled (see above). A root with none of its texts is never
  taken for otto's.
- The filters of a tree hang on parent `1:`.
- A whole impairment without a guard is one qdisc. otto takes a qdisc under its
  root for somebody else's, and leaves the tree.
- `parse_scoped` reads the output of `tc qdisc show dev <netdev>` and
  `tc filter show dev <netdev> parent 1:`. otto calls it here also when the
  impairer sets neither `supports_selectors` nor `supports_guard`. For a tree
  otto must not touch it returns `ScopedState.foreign()`.

Without it, otto looks for such trees only on a host that has a link end with no
interface. `otto link list` then names what it finds with the command that
clears it, and `repair --all` leaves it. `otto host <id> impair`, `repair` and `impairments`
refuse such a host, because they have no link to go by.

An impairment of [received traffic](#custom-impairers-and-received-traffic) is on
otto's own device, so `repair --all` finds and clears it without this member too.
There as well, `own_roots` says whose the tree is, and a whole impairment without a
guard has to be one qdisc.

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

When otto declines to change an interface, for example because it has a qdisc of somebody
else's, `impair_link` and `repair_link` raise `otto.link.ImpairmentRefusedError`. The message
says why. It is a `ValueError`. A plain `ValueError` is about something else, such as a name
that no link has, or comes from a custom impairer that cannot read what is there. A command that failed is a `LinkCommandFailedError`, which is a
`RuntimeError`.

To take the values as the CLI spells them (`"50ms"`, `"2%"`, `"10mbit"`), let
`impair_request` read them. A value it cannot use raises
{class}`~otto.errors.InvalidOptionError` with the CLI's message:

```python
from otto.link import impair_link, impair_request

request = impair_request(delay="50ms", loss="2%", expire=60)
await impair_link(lab, ident="edge", params=request.params, expire=request.expire)
```

To impair a link only while some code runs, use `impaired_link`. It takes what `impair_link`
takes, and gives the block its report:

```python
from otto.link import ImpairmentParams, impaired_link

params = ImpairmentParams(loss_pct=2.0)
async with impaired_link(lab, ident="edge", params=params, expire=300):
    ...  # the link loses packets here
```

At the end of the block, otto puts back what each interface of the link had before. If it cannot, or
if somebody else changed the impairment, the block raises
{class}`~otto.link.ImpairmentRestoreError`. If the body raised or was cancelled, that is what you
get, and otto logs the message of the restore error as a warning. A cancellation that comes while otto
puts things back takes the place of an exception of the body. What comes back, and what that
means for timers and nested blocks, is the same as for one host: see
[Impair for the length of a block](../cli/host/capabilities/impairments.md#impair-for-the-length-of-a-block).

`selector` is the same optional keyword on all three — pass a `Selector`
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
that direction's host couldn't be read this pass. Its `placement.way` is
`Way.IN` (from `otto.link.model`) for a direction impaired where it is received;
there `leftover` says that an unused `ifb` device of otto's is on the host, and
`unsupported` that the host's impairer handles only what it sends. `kept` says
why otto cannot remove that device, and is empty when it can. `unproven` is not empty
when the device is impaired and otto cannot tell whether what the interface receives
goes through it. When `impairable` is
`False`, `by_direction` is empty and `refusal: str | None` carries the reason
— the string `list` prints — covering both the structural refusals and the
live ones.

One interface of a host can be impaired without a link, and without a lab:

```python
await host.impair(delay="50ms", interface="eth1")
report = await host.impairments()  # a HostImpairments, with a HostImpairment for each
await host.repair(interface="eth1")
```

See [From Python](../cli/host/capabilities/impairments.md#from-python) for what they return
and raise.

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
    supports_idle_timeout: ClassVar[bool] = True
    startup_seconds: ClassVar[float] = 0
    max_ports: ClassVar[int] = 1000
    preparation: ClassVar[str] = ""

    async def prepare(self, *, hops: Sequence[CarrierHop]) -> None: ...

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

The three `*_args` builders are the class's obligations: a carrier that
leaves one out cannot be instantiated. Only the protocol is positional; otto
passes the rest by keyword. `prepare` and the four members above it are
optional; see [Preparing the hops](#preparing-the-hops).

`startup_seconds` is how long a launched process may take to bind its
listener. Leave it `0` for a program that binds as it starts, like socat. A
carrier that first connects somewhere (ssh logs in) sets the longest that may
take: an add then waits up to that long for every process to listen before it
reports the tunnel up, and fails and removes what it started if one never
does.

`max_ports` is the most ports one add takes with the carrier (`--port` with a
list or a range, `add_tunnels`). Each port is a tunnel, two processes on
every hop, all launched in one pass. A carrier whose processes are costly to
start or to keep lowers it, as the ssh carrier does (32); otto then refuses a
longer list before any host is contacted. It must be at least 1.

`idle_timeout` is `None` unless the tunnel was added with `--idle-timeout`:
`None` means nothing the carrier launches may time out, and an int is the
seconds of silence after which a connection or flow may be dropped, but never
a listener. A carrier that cannot drop an idle connection sets
`supports_idle_timeout = False`; otto then refuses an add that asks for an
idle timeout, before any host is contacted, and the builders are only ever
passed `None`.

Listing `udp` in `supported_protocols` obliges a carrier to keep datagram
boundaries between hops, the way the socat carrier does; a carrier that
cannot make that guarantee should not list `udp`.

The first-party registrants are `socat` (`otto.tunnel.SocatCarrier`,
`supported_protocols = {"tcp", "udp"}`), the default, and `ssh`
(`supported_protocols = {"tcp"}`), which overrides `prepare`; both are
described for users on {doc}`../cli/tunnel/carriers`. A custom carrier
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

### Preparing the hops

A carrier whose processes need something on the hops before they can run (a
login between neighbours, a key, a directory) overrides `prepare`. otto calls
it once per add, after every hop has passed `requirements_command` and before
anything is launched, and never under a dry run. Raise to refuse the add;
name the hop in the message.

`hops` is the ordered path, one `CarrierHop` per `--hosts` entry:

| Field | What it holds |
| ----- | ------------- |
| `name` | The host id, for a message that names the hop. |
| `ip` | The hop's tunnel address: what its neighbours' processes connect to. |
| `run` | An async callable: `await hop.run("<shell command>")` runs one command on the hop and returns its output. It raises `otto.host.errors.HostUnreachableError` when the hop does not answer in time and `otto.host.errors.HostCommandError` when the command exits non-zero, both naming the hop. It is the only way `prepare` reaches a hop. |

Two rules:

- **Safe to repeat.** Every add along a path calls `prepare` again, so a
  second call must find the first one's work and change nothing.
- **Say what it changes.** Set `preparation` to what `prepare` does to the
  hops, worded as the rest of the sentence "a real run would first …". A dry
  run prints it as a `would: first …` line; leave it empty when `prepare`
  changes nothing.

```python
from collections.abc import Sequence
from typing import ClassVar

from otto.tunnel import CarrierHop


class MyPreparedCarrier(MyCarrier):  # the carrier above, with a prepare step
    supports_idle_timeout: ClassVar[bool] = False
    preparation: ClassVar[str] = "create ~/.my-tool on each hop"

    async def prepare(self, *, hops: Sequence[CarrierHop]) -> None:
        for hop in hops:
            await hop.run("mkdir -p ~/.my-tool")
```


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
