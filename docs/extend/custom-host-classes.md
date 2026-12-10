# Custom host classes

*How-to guide.*

Teach otto a kind of device it does not ship, in Python: its console prompts,
lab fields of its own, its own `otto host` verbs and what its verbs promise.
To bundle lab-data defaults that need no code, see
{doc}`../configuration/os-profiles` instead.

otto picks the class for each host from the host's `os_type`. Out of the box
that is `unix`, `embedded`, `zephyr` or `busybox`. You can add a name of your
own in two ways:

- a **code profile** reuses an existing class and changes only its defaults
  and console prompts;
- a **host class** is a Python subclass that changes how otto talks to the
  device, adds lab fields, or adds verbs.

Both are registered from an `init` module: a module of your project that
`.otto/settings.toml` lists under `init`, which otto imports before any lab
data loads ({doc}`../configuration/settings`).

## Choose a profile or a class

| You need to | Use |
| --- | --- |
| Give an existing family new defaults (`os_version`, `filesystem`, `term`) | a data profile in `settings.toml` ({doc}`../configuration/os-profiles`) |
| Give an existing family new console login prompts | a code profile, with `register_os_profile` |
| Add lab fields, verbs or behaviour, or change what a family promises | a host class, with `register_host_class` |
| Ship per-build variants of your own class | a code profile over your class ([below](#layer-profiles-over-your-class)) |

## Register a code profile

A code profile names an existing host class as its `base` and adds defaults and
prompts on top. Call {func}`~otto.host.register_os_profile` from an init
module:

```python
# pylib/acme_otto/__init__.py
from otto.host import register_os_profile

register_os_profile(
    "vendor-linux",
    base="unix",
    defaults={"os_version": "5.4"},
    login_prompt=r"(?i)username: ?$",
    password_prompt=r"(?i)password: ?$",
)
```

A host then selects it in lab data:

```json
{ "ip": "192.0.2.30", "os_type": "vendor-linux",
  "creds": [{ "login": "admin", "password": "changeme" }] }
```

The arguments after the name are keyword-only, except `base`:

`base`
: The name of a registered host class: `unix`, `embedded`, `zephyr`,
  `busybox`, or one you registered.

`defaults`
: Field values merged beneath each host's own fields; a host's `lab.json`
  entry always wins. Each key is checked against what the base class accepts
  from lab data, so a typo, or a field lab data cannot set such as `products`,
  fails at registration. The check imports the base class if nothing has yet,
  so the call can be the first line of an init module.

`login_prompt`, `password_prompt`
: Regular expressions the `console` term's login waits for on this OS's serial
  console ({ref}`console-term`). Both are compiled at registration, so a bad
  pattern fails the init module rather than a later connection. A profile has
  no prompts unless you pass them, even one based on `unix`; the built-in
  values are listed in {doc}`../configuration/os-profiles`.

`overwrite`
: Registering a name that is already taken raises
  {class}`~otto.registry.DuplicateRegistration`. Pass `overwrite=True` to
  replace it deliberately. Shadowing a built-in name logs a warning.

A code profile wins over a project's `[os_profiles]` data table of the same
name, whichever loads first, so a data table cannot patch a profile that a
library registers in code. To replace a library's profile, import the library
in your own init module and then call `register_os_profile(..., overwrite=True)`
for that name, or register your variant under a new name.

## Write a host class

### A complete example

These init modules add an Acme gateway: a Linux box with a vendor `acmectl`
tool, a `fan_profile` field in lab data, its own login prompt, and an
`otto host <id> set-fans` verb.

```python
# pylib/acme_otto/hosts.py
from dataclasses import dataclass
from typing import Annotated, Literal

from otto.host import (
    ProfileFields,
    UnixHost,
    UnixHostSpec,
    is_dry_run,
    register_host_class,
)
from otto.result import Result
from otto.utils import Arg, Opt, Status, cli_exposed

FanProfile = Literal["quiet", "balanced", "max"]


@dataclass(slots=True, kw_only=True)
class AcmeGatewayHost(UnixHost):
    """An Acme gateway: Linux, with the vendor `acmectl` tool for its fans."""

    os_name: str | None = "AcmeOS"
    fan_profile: str = "balanced"

    @cli_exposed(help_="Set the gateway's fan profile.", dry_run_preview=True)
    async def set_fans(
        self,
        profile: Annotated[FanProfile, Arg(help="quiet, balanced or max.")],
        *,
        persist: Annotated[bool, Opt(help="Keep the profile across reboots.")] = False,
        timeout: Annotated[float, Opt(help="Seconds to wait for the CLI.", min=0.0)] = 10.0,
    ) -> Result:
        """Apply *profile* with ``acmectl``; *persist* writes it to flash."""
        cmd = f"acmectl fans set {profile}" + (" --persist" if persist else "")
        if is_dry_run():
            return Result(status=Status.NotRun, msg=f"[DRY RUN] would run: {cmd}")
        return (await self.run(cmd, sudo=True, timeout=timeout)).only


class AcmeGatewaySpec(UnixHostSpec):
    fan_profile: FanProfile = "balanced"


register_host_class(
    "acme-gateway",
    AcmeGatewayHost,
    spec=AcmeGatewaySpec,
    profile=ProfileFields(
        login_prompt=r"(?i)acme login: ?$",
        password_prompt=r"(?i)password: ?$",
    ),
)
```

```python
# pylib/acme_otto/__init__.py
from . import hosts, rtos  # noqa: F401  (importing them registers the classes)
```

```toml
# .otto/settings.toml
libs = ["pylib"]
init = ["acme_otto"]
```

```json
{
  "name": "gw", "labs": ["bench"],
  "hosts": [{ "ip": "192.0.2.20", "os_type": "acme-gateway", "fan_profile": "quiet",
              "creds": [{ "login": "admin", "password": "changeme" }] }]
}
```

The new verb appears only on hosts of this class:

```console
$ otto --lab bench host gw --help
...
│ set-fans                 Set the gateway's fan profile.                              │
╰──────────────────────────────────────────────────────────────────────────────────────╯
$ otto --lab bench -n host gw set-fans max --persist
[DRY RUN] would run: acmectl fans set max --persist
```

How the method's signature becomes the verb's arguments, and how to write its
help, is in {doc}`cli-exposed-verbs`. What the dry-run branch is for is in
{doc}`dry-run-contract`. The `rtos` module is the second example on this page,
in [Declare what your verbs promise](#declare-what-your-verbs-promise).

### What each part does

`@dataclass(slots=True, kw_only=True)`
: otto's host classes are dataclasses whose fields are all keyword-only, so
  every host is built as `AcmeGatewayHost(ip=..., element=...)`. `kw_only=True`
  keeps your class that shape. Without it, the fields you declare join a
  positional signature, which no otto host has.

The base class
: Subclass {class}`~otto.host.UnixHost` for a host with a POSIX shell over SSH
  or Telnet, or {class}`~otto.host.EmbeddedHost` for an RTOS or bare-metal
  target over Telnet or a serial console ({doc}`extending-embedded`). You
  inherit every field, verb and capability of the family.

The spec
: A {class}`~otto.host.HostSpec` subclass validates the `lab.json` entry and
  refuses any key it does not declare. A class that adds a field needs one
  ([Add lab fields of your own](#add-lab-fields-of-your-own)).

`register_host_class(name, cls, *, spec=None, profile=None, overwrite=False)`
: Makes `os_type: <name>` select the class. Every argument after the class is
  keyword-only.

`profile=ProfileFields(...)`
: The class's own defaults (`defaults=`) and console prompts (`login_prompt=`,
  `password_prompt=`). Without it the class has none, even over `unix`, so a
  `UnixHost` subclass whose hosts log in over the `console` term passes its
  prompts here. This profile is the lowest layer: a code profile or a project's
  data table of the same name replaces it ({doc}`../configuration/os-profiles`).
  Registering a class registers no code profile.

### What registration checks

`register_host_class` refuses a class, with a `ValueError` naming the problem,
when:

- the class is not a {class}`~otto.host.RemoteHost` subclass;
- it declares no `capabilities` ([Declare what your verbs promise](#declare-what-your-verbs-promise));
- `spec=` is given but is not a `HostSpec` subclass, or is left out and no
  registered ancestor has a spec;
- `profile` defaults a field the spec does not accept, or holds a prompt that is
  not a valid regular expression;
- the class and its spec do not cover each other: a field on one and not on the
  other.

A name that is already taken raises {class}`~otto.registry.DuplicateRegistration`
unless you pass `overwrite=True`; overriding a built-in name logs a warning. A
class given as a {class}`~otto.registry.Ref` (`"module:Class"`) needs `spec=`,
and is checked at its first lookup instead of at registration.

For example, a field the spec forgot:

```text
ValueError: register_host_class('bad'): Bad and GadgetSpec do not cover each other:
Bad.extra is neither a GadgetSpec field nor marked RuntimeOnly; declare it on the
spec, or mark it field(metadata={'otto': RuntimeOnly(reason=...)})
```

## Declare what your verbs promise

Every registered class carries a `capabilities` class attribute, a
{class}`~otto.host.HostCapabilities` that states what its `run`, `exec`, `put`
and `get` do with `user=`, `sudo=` and `expects=`, whether its transfers report
progress, and where a session's identity comes from. otto publishes it on
{doc}`../cli/host/families`, and the conformance check probes your class
against it. A subclass of `UnixHost` or `EmbeddedHost` inherits its family's
declaration; redeclare it only where your device differs.

| Field | Type | Meaning |
| --- | --- | --- |
| `run_user`, `exec_user`, `put_user`, `get_user` | {class}`~otto.host.UserSupport` | How each verb answers `user=`: `authenticate`, `chown`, `switch`, `ignored` or `refused` |
| `show_progress` | `bool` | Whether this family's own transfer leg reports progress |
| `session_identity` | {class}`~otto.host.SessionIdentity` | `as_user_scoped`, `bound_at_open` or `none` |
| `sudo`, `expects` | {class}`~otto.host.OptionSupport` | `OptionSupport.honoured()`, or `OptionSupport.refused(limitation=...)` |
| `user_refusal` | `Limitation` or `None` | Why `user=` is refused; set exactly when `run_user` or `exec_user` is `refused` |
| `transfer_family` | `str` | The transfer-backend family the host offers, such as `"unix"` or `"embedded"` |
| `transfer` | `str` | What moves the bytes when no registered backend does; set exactly one of this and `transfer_family` |
| `note` | `str` | One sentence of caveats, published beside your row |

What each value means is on {doc}`../cli/host/families`.

A refused option carries a {class}`~otto.host.limitation.Limitation` of kind
`"device"` that says why the device cannot do it and what you measured.
`HostCapabilities` refuses any other kind, because a gap otto could close is a
bug, not a limitation. `run` and `exec` then refuse that option for you, before
their dry-run branch, with {class}`~otto.host.errors.UnsupportedOptionError`
(a `NotImplementedError`) naming the option, the host and your reason. The
command contract pages list each declared refusal as an exception
({doc}`../command-contracts/index`).

`EmbeddedHost`'s refusals of `sudo=` and `user=` were measured on Zephyr's
shell. A family for another RTOS redeclares them with its own measurement, even
where the answer is the same:

```python
# pylib/acme_otto/rtos.py
import dataclasses
from dataclasses import dataclass, field

from otto.host import EmbeddedHost, OptionSupport, ZephyrFrame, register_host_class
from otto.host.limitation import Limitation

NO_SUDO = Limitation(
    kind="device",
    affects="`sudo=` on `run` and `exec`",
    reason="The Acme RTOS shell has no privilege levels.",
    measured_on=["2026-11-18, acme-rtos 1.2: `sudo` answers `command not found`"],
)
NO_USERS = Limitation(
    kind="device",
    affects="`user=` on `run` and `exec`",
    reason="The Acme RTOS shell has a single, built-in identity.",
    measured_on=["2026-11-18, acme-rtos 1.2: the shell has no `login` or `su`"],
)


@dataclass(slots=True, kw_only=True)
class AcmeRtosHost(EmbeddedHost):
    """An Acme RTOS board: a Zephyr-like shell, without users or privileges."""

    capabilities = dataclasses.replace(
        EmbeddedHost.capabilities,
        sudo=OptionSupport.refused(limitation=NO_SUDO),
        user_refusal=NO_USERS,
    )
    os_type: str = "acme-rtos"
    os_name: str | None = "AcmeRTOS"
    command_frame: "ZephyrFrame | None" = field(default_factory=ZephyrFrame)


register_host_class("acme-rtos", AcmeRtosHost)
```

`AcmeRtosHost` adds no field, so it needs no spec of its own: it inherits
`EmbeddedHost`'s. Asking it for `sudo=` fails before anything is sent:

```console
$ otto --lab bench host mote exec --sudo "reboot"
host 'mote' does not support 'exec': mote: sudo= is not supported on this host: The Acme
RTOS shell has no privilege levels.
```

`ZephyrHost` in `otto.host` is the in-tree worked example of a registered
embedded class: it re-declares `os_type`, `os_name` and `command_frame` as
field defaults and is registered under `"zephyr"` when its module loads. It is
final, so subclass `EmbeddedHost` rather than `ZephyrHost`.

## Add lab fields of your own

A `lab.json` entry reaches your class through its spec, a
{class}`~otto.host.HostSpec` subclass that validates the entry and refuses any
key it does not declare. When you leave out `spec=`, `register_host_class` uses
the spec of the nearest registered ancestor: {class}`~otto.host.UnixHostSpec`
under `UnixHost`, and {class}`~otto.host.EmbeddedHostSpec` under `EmbeddedHost`
and `ZephyrHost`. A class that only changes inherited defaults needs no spec.
A direct {class}`~otto.host.RemoteHost` subclass has no registered ancestor, so
`register_host_class` refuses it without `spec=`, whatever its fields.

A class that **adds** a field needs its own spec. Subclass the inherited spec
and declare the field there too. The class and its spec must cover each other:
registration refuses a class field the spec lacks and a spec field the class
lacks, naming each. It also refuses a constructor parameter with no default
that nothing supplies: make it a required spec field, or give it a default.

```python
from dataclasses import dataclass
from typing import Annotated

from pydantic import PositiveInt

from otto.host import Convert, UnixHost, UnixHostSpec, register_host_class


@dataclass(slots=True, kw_only=True)
class GadgetHost(UnixHost):
    widget: str = "sprocket"
    buffer_bytes: int = 1024


class GadgetSpec(UnixHostSpec):
    widget: str = "sprocket"
    buffer_bytes: Annotated[PositiveInt, Convert(lambda kib, build: kib * 1024)] = 1


register_host_class("gadget", GadgetHost, spec=GadgetSpec)
```

The spec needs no `to_host`. The stock builder,
{meth}`~otto.host.HostSpec.build_kwargs`, walks the spec's fields by their
**kind**: `widget` reaches `GadgetHost` as the entry wrote it, and
`buffer_bytes`, written in KiB, reaches it in bytes. A field the entry leaves
out is not passed, so the class's own default applies. The kinds, all
importable from `otto.host`, are:

| Kind | Declared as | What reaches the constructor |
| --- | --- | --- |
| `Pass` (the default) | a plain spec field | the entry's value under the same name, when the entry sets it |
| `Convert(fn)` | `Annotated[T, Convert(fn)]` on the spec | `fn(value, build)` when the entry sets it; return {data}`~otto.host.Omit` to pass nothing |
| `Resolve(fn=...)` | `Annotated[T, Resolve(fn=...)]` on the spec | `fn(build)`, always, whether or not the entry sets it |
| `Consume(reason)` | `Annotated[T, Consume("...")]` on the spec | nothing: the field is validated and used before construction |
| `RuntimeOnly(reason=...)` | `field(metadata={"otto": RuntimeOnly(...)})` on the class | a class field no spec field supplies |

The field's type constrains its input, so a conversion never needs to check it.
Here `PositiveInt` refuses `0` before the conversion runs, and `otto init`'s
doctor reports the bad value like any other. {mod}`otto.host.construction`
describes each kind in full.

### Fields your code fills in

A constructor field that no lab entry supplies, because your code fills it in
after construction, stays off the spec and says why on the class with
{class}`~otto.host.construction.RuntimeOnly`:

```python
from dataclasses import dataclass, field

from otto.host import RuntimeOnly


@dataclass(slots=True, kw_only=True)
class LoggedGadgetHost(GadgetHost):
    readings: list = field(
        default_factory=list, metadata={"otto": RuntimeOnly(reason="filled by our tests")}
    )
```

A class that sets an inherited field itself, as `field(init=False)` filled in
`__post_init__`, takes no constructor argument for it. Its spec re-declares that
field as {class}`~otto.host.construction.Consume`, so an entry may still carry
it and it is validated, but never passed on:

```python
from typing import Annotated

from pydantic import Field

from otto.host import Consume, UnixHostSpec
from otto.models import CredSpec


class SelfCredHostSpec(UnixHostSpec):
    creds: Annotated[list[CredSpec], Consume("the class sets its own creds")] = Field(
        default_factory=list
    )
```

### Check an entry against its context

A field validator sees the entry alone. A check that needs the entry's context
(its element, its resolved profile, its host id, its preferences) goes in
`check_in(self, ctx)`, where `ctx` is a {class}`~otto.host.HostContext`:

```python
class GuardedGadgetSpec(GadgetSpec):
    def check_in(self, ctx):
        allowed = ctx.element.metadata.get("widgets")
        if allowed is not None and self.widget not in allowed:
            raise ValueError(f"widget {self.widget!r} is not one of {allowed}")
```

{meth}`~otto.host.HostSpec.validate_in` calls `check_in` once, after the spec's
structural checks and otto's own contextual checks pass. Raise any exception to
refuse the entry: `validate_in` raises it again as a
{class}`~otto.host.HostValidationError` naming the host, and a
`HostValidationError` you raise yourself passes through unchanged:

```text
host 'dev': check_in failed: ValueError: widget 'cog' is not one of ['sprocket']
```

`otto init`'s doctor reports that message as a problem, host listing records it
as a dropped host, and lab loading includes it in its own error.

### Build the host yourself

Override `to_host` for construction that is not keyword arguments, or to act on
the built host before it leaves the factory. Build through `build_kwargs`
either way. Here a bench variant marks each host it builds with its address:

```python
class BenchGadgetSpec(GadgetSpec):
    def to_host(self, *, ready):
        kw = self.build_kwargs(ready)
        host = ready.cls(**kw)
        host.metadata["bench"] = kw["ip"]
        return host
```

`ready` is the readiness record `validate_in` issued for this spec, and it
names the class to build. `build_kwargs` consumes it, so an override builds
once per record and reads what it needs from the arguments `build_kwargs`
returned, never from `self` afterwards. Under `create_host_from_dict` the
factory scopes the build, so an override keeps the data profile's console
prompts; a host built by hand through `host_context` gets them only from the
stock `to_host`.

## Change an inherited default

{class}`~otto.host.BaseHost` and {class}`~otto.host.RemoteHost` are
`@dataclass(kw_only=True)` bases, and each shared field (its type, its
docstring, its default) is declared there once. `BaseHost` holds what every
family answers; `RemoteHost` holds what the networked families add. A subclass
inherits them all with their defaults in place, so there is no field you must
re-declare. The field-by-field reference is on `BaseHost` and `RemoteHost` in
the API pages. A direct `BaseHost` subclass can conform to the `Host` contract
but cannot be registered.

Re-declare a base field only to change its value policy: a different default,
`init=False`, or "required here". Do it keyword-only, under a `kw_only=True`
class or as `field(kw_only=True, ...)` on that one line, so the override cannot
shift the positional signature. Leave the docstring off: it lives with the
field's one home.

To change a class's default term, transfer or impairer, redeclare its list with
the default first and leave the pin field alone. The first entry of the
class's list is its default:

```python
from dataclasses import dataclass, field

from otto.host import UnixHost


@dataclass(slots=True, kw_only=True)
class FtpFirstHost(UnixHost):
    valid_transfers: list[str] = field(default_factory=lambda: ["ftp", "scp"])
```

A lab entry's or a caller's own list still wins over the class's
({ref}`the selection rule <selection-rule>`). Do not redeclare
`transfer: str = "ftp"` for this: a redeclared pin is a pin, exactly as if every
caller had passed it, and a list written without `ftp` is then refused. The
same holds for `term` and `impairer`.

## Override how commands run

### Change how an `exec` runs

To change how your class runs an `exec`'s command, override `_run_exec`. The
default hands the command to `_exec_on_manager`. Such an override also has a
keyword to pass on, so that otto's own commands stay free of aliases
({ref}`the _run_exec contract <run-exec-owned>`).

If a docker container can run on a host of your class, the container's `exec`
reaches your class as one command to run, and the container expects that
command's log lines on its own log, not on yours ({ref}`docker-exec-logging`).
Who the lines belong to travels with the call, in the `exec_input` argument
your `_run_exec` receives:

- If your class does not override `_run_exec`, or your override passes
  `exec_input` on unchanged to the base class's `_run_exec` (or to
  `_exec_on_manager`), the lines reach the container and you have nothing to
  do.
- If your override runs the command by its own means and logs it itself, the
  command and its output are logged as your host's.
- If your class overrides `exec` itself, your override is called with the
  `docker exec` line, as it would be for a command of your host's own, and logs
  it as your host's.

(own-commands-in-an-override)=

### Keep otto's own commands alias-free in an override

otto types its own commands so that no alias of the host's shell reaches them
({ref}`otto-own-exec`). A class that overrides `exec` or `run` still receives
otto's own commands, through that override. To keep them free of aliases,
declare a keyword-only `_own: bool = False` and pass it on to `super()`. An
override of `run` does it the same way as this override of `exec`:

```python
from otto.host import UnixHost


class AuditedHost(UnixHost):
    async def exec(self, cmd, *, _own: bool = False, **options):
        self.metadata.setdefault("commands", []).append(cmd)
        return await super().exec(cmd, _own=_own, **options)
```

Naming `_own` is what counts: a `**options` alone, which would carry it on, is
not enough. An override that does not name it gets otto's commands without the
protection, typed as your own commands are, with your aliases. That is the
overriding class's choice.

`_own` is all that a class overriding `exec` or `run` needs. The keyword
`owned` concerns only an override of `_run_exec`
({ref}`the _run_exec contract <run-exec-owned>`). `_own` is not an option of
`otto host <id> exec`.

### Override `open_session`

The base `open_session` refuses a name a live session holds. An override that
calls `super().open_session(...)` keeps that rule. One that builds its sessions
without calling the base owns the rule itself: nothing of otto's checks a name
it never sees.

## Test your class

Two helpers in `otto.testing` answer two different questions:

```python
import asyncio

from otto.host import Element
from otto.testing import assert_host_conforms, assert_host_registrable

from acme_otto.hosts import AcmeGatewayHost, AcmeGatewaySpec
from acme_otto.rtos import AcmeRtosHost


def test_gateway_conforms():
    host = AcmeGatewayHost(ip="192.0.2.1", element=Element(name="dev"))
    try:
        assert_host_conforms(AcmeGatewayHost, instance=host)
    finally:
        asyncio.run(host.close())


def test_gateway_registers():
    assert_host_registrable(AcmeGatewayHost, spec=AcmeGatewaySpec)


def test_rtos_registers():
    assert_host_registrable(AcmeRtosHost)
```

**Conformance** is whether a class keeps the `Host` contract.
{func}`~otto.testing.assert_host_conforms` checks the call shapes otto depends
on, read off the `Host` protocol itself, so a parameter added there is asked of
your class rather than skipped. Given an `instance`, it also probes each verb
against your `capabilities`:

- a verb declared `refused` must raise `NotImplementedError` (on `run` and
  `exec`, `UnsupportedOptionError`), and one declared anything else must not;
- a `sudo` or `expects` declared refused must raise `UnsupportedOptionError` on
  `run` and `exec`, live and under a dry run, before any command is sent; one
  declared honoured must not be refused.

The probes run inside a dry-run context, so nothing connects and no bytes move.
Call the helper from a synchronous test, because the probes drive their own
event loop, and close the `instance` afterwards: the helper leaves that to you.

Your `capabilities` are read per **class**, while behaviour can depend on the
**instance**. A class whose answer varies with a host's configuration conforms
on one instance and reports a violation on another, both truthfully. Probe the
configuration your declaration speaks for, and put the conditions in your
`note`, so a reader of {doc}`../cli/host/families` sees them too.

**Registrability** is whether `register_host_class` would accept the class: a
`RemoteHost` subclass that declares `capabilities`, with a spec it can resolve.
Any {class}`~otto.host.BaseHost` can conform (`LocalHost` and
`DockerContainerHost` do), yet neither of those can be registered.
{func}`~otto.testing.assert_host_registrable` runs `register_host_class`'s own
checks and registers nothing; pass it the same `spec=` you pass to
`register_host_class`. The checks include field coverage, so a field your class
adds and your spec forgets fails here, not at load.

To build a host in a test without the factory, validate the entry in its
context with {func}`~otto.host.host_context` and build from the record that
issues. `create_host_from_dict` is the same route plus the product providers:

```python
from otto.host import Element, host_context


def test_a_gadget_converts_its_buffer():
    hc = host_context(
        {"ip": "192.0.2.1", "os_type": "gadget", "buffer_bytes": 2},
        element=Element(name="dev"),
    )
    host = hc.spec.to_host(ready=hc.spec.validate_in(hc.context))
    assert host.buffer_bytes == 2048
```

## Layer profiles over your class

A code profile can name your class as its `base`, to give per-build defaults
without another subclass:

```python
from otto.host import register_os_profile

# "acme-rtos" is registered as a host class above.
register_os_profile(
    "acme-rtos-v1",
    base="acme-rtos",
    defaults={
        "os_version": "1.0",
        "filesystem": "fat-ram",
        "max_filename_len": 32,
    },
)
```

Lab entries then select the bundle with `"os_type": "acme-rtos-v1"`. The
profile's defaults are merged beneath each host's own fields, and the host's
fields always win.

## Upgrade a subclass written for older otto

Four things changed when the host bases became dataclasses:

- **Hosts are compared by value and cannot be hashed.** The bases generate
  `__eq__`, so `__hash__` is `None` on every host class, decorated or not. A
  host can no longer be a dict key or a set member; key on `host.id` instead.
- **`element` is keyword-only on the embedded family.** It used to be the
  second positional argument of `EmbeddedHost`; pass `element=` now.
- **The `Host` protocol names three more members:** `as_user`, `switch_user`
  and the `current_user` property. `BaseHost` always had them; now
  {func}`~otto.testing.assert_host_conforms` checks each by its shape.
  `switch_user` must be an `async def`. `as_user` may not be a coroutine
  function or an undecorated async generator, the two shapes `async with` can
  never enter; an `@asynccontextmanager` method is the usual form. Both must
  accept the protocol's keywords, and `current_user` must be a property.
  `BaseHost.as_user` refuses with an async context manager that raises
  `NotImplementedError` on entry, so a family that cannot switch identity
  refuses at `async with host.as_user(...)`, not at the call.
- **A host no longer defines `app_shell`.** An application shell is entered as
  `async with MyApp(host, user=..., timeout=...)`: the shell opens its own
  session through the host's `open_session`, so a custom host needs nothing for
  it beyond a working `open_session`. Delete an `app_shell` override; otto
  never calls a leftover one and the conformance check ignores it.

## See also

- {doc}`cli-exposed-verbs`: turn a method of your class into an `otto host` verb
- {doc}`dry-run-contract`: what your verbs must do under `otto -n`
- {doc}`extending-embedded`: a command frame, filesystem or binary loader for a new target
- {doc}`../cli/host/families`: what every family promises, generated from `capabilities`
- {doc}`../configuration/lab-config`: the `lab.json` schema and project-level host defaults
- {doc}`../cli/host/embedded`: embedded host classes, command frames and filesystems
- {doc}`../configuration/settings`: `init` modules and the `settings.toml` reference
