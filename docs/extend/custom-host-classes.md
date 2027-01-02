# Custom host classes

*How-to guide.*

Register a host class of your own, in Python, for a kind of host otto does not
ship: its console prompts, its own lab fields and what its verbs promise. For
bundles of lab-data defaults that need no code, see
{doc}`../configuration/os-profiles`.

A **code profile** registers a host *class*: Python that changes how otto
talks to a host, not just what the lab entry says about it.

## Code profiles

Call `register_os_profile()` from an init module listed in `settings.toml`:

```python
from otto.host import register_os_profile

register_os_profile(
    "vendor-linux",
    base="unix",
    defaults={"os_version": "5.4"},
    login_prompt=r"(?i)username: ?$",
    password_prompt=r"(?i)password: ?$",
)
```

`login_prompt` and `password_prompt` are what the `console` term's login
waits for on this OS's serial console
({ref}`console-term`); both are compiled at registration, so a bad regex
fails the init module rather than a later connect. A profile carries none
unless you pass them, even one based on `unix`; the built-in values are
listed in {doc}`../configuration/os-profiles`.

Registration also checks each `defaults` key against what the `base` class
accepts from lab data, so it imports that class if nothing has yet. The call
can therefore be the first thing an init module does: the class's modules
load whole, with everything they register, before the check reads them.

A code profile wins over a data table of the same name, whichever comes
first (see {doc}`../configuration/os-profiles`), so an `[os_profiles]`
table in `settings.toml` cannot patch a profile a library registers in code.
Registering a name that is already taken raises
{class}`~otto.registry.DuplicateRegistration`; to replace a library's
profile, import the library in your own init module and call
`register_os_profile(..., overwrite=True)` for that name afterwards, or
register the variant under a new name.

## Custom host classes

To ship a host subclass from an external project:

1. Subclass `EmbeddedHost` or `UnixHost` (whichever family fits).
2. Call `register_host_class(name, cls)` from an init module.  `os_type:
   <name>` then resolves to the class's own profile with no extra config. It
   registers no `os_type` profile: the class's profile is the lowest layer
   ({doc}`../configuration/os-profiles`), so a code profile or a project's
   data table of the same name replaces it. Pass
   `profile=ProfileFields(...)` (from `otto.host`) to give it defaults or
   console prompt patterns; without it the profile carries none — even over
   `unix` — so a `UnixHost` subclass whose hosts log in over the `console`
   term passes
   `profile=ProfileFields(login_prompt=..., password_prompt=...)`.
   Every argument after the class is keyword-only, and registering a name
   that is already taken raises {class}`~otto.registry.DuplicateRegistration`
   unless you pass `overwrite=True`.

```python
from dataclasses import dataclass, field
from otto.host import EmbeddedHost, register_host_class
from otto.host.command_frame import ZephyrFrame


@dataclass(slots=True, kw_only=True)
class MyRtosHost(EmbeddedHost):
    """Custom RTOS host with project-specific defaults."""

    os_type: str = "my-rtos"
    os_name: str | None = "MyRTOS"
    command_frame: ZephyrFrame = field(default_factory=ZephyrFrame)


register_host_class("my-rtos", MyRtosHost)
```

`kw_only=True` is what keeps the constructor the shape every otto host has:
every field by keyword, `MyRtosHost(ip=..., element=...)`.  Without it your
three overrides join a positional signature, taking `ip`, `os_type`,
`os_name` and `command_frame` in order, which no otto host has.

To change how your class runs an `exec`'s command, override `_run_exec`;
the default implementation hands the command to `_exec_on_manager`.
Such an override also has a keyword to pass on, so that otto's own commands
stay free of aliases ({ref}`the _run_exec contract <run-exec-owned>`).

If a docker container can run on a host of your class, the container's
`exec` reaches your class as one command to run, and the container expects
that command's log lines on its own log, not on yours
({ref}`docker-exec-logging`). Who the lines belong to travels with the call,
in the `exec_input` argument your `_run_exec` receives. If your class does
not override `_run_exec`, or your override passes `exec_input` on unchanged
to the base class's `_run_exec` (or to `_exec_on_manager`), the lines reach
the container and you have nothing to do. If it runs the command by its own
means and logs it itself, the command and its output are logged as your
host's. The same holds if
your class overrides `exec` itself: your override is called with the
`docker exec` line, as it would be for a command of your host's own, and
logs it as your host's.

A method of yours that overrides an `otto host` verb, such as `reboot` or
`exec`, stays that verb on the command line with no decorator, and
`@cli_hidden` takes one off your class's menu ({ref}`overriding-a-verb`).

Your class must also declare a `capabilities`
({class}`~otto.host.capability_grid.HostCapabilities`) saying what its verbs
promise for `user=`, `sudo=`, `expects=`, progress and session identity —
`register_host_class` refuses a class that does not.  Subclassing
`EmbeddedHost` or `UnixHost` inherits theirs; redeclare only where yours
differs.

`sudo` and `expects` are each an {class}`~otto.host.capability_grid.OptionSupport`:
`OptionSupport.honoured()`, or `OptionSupport.refused(limitation=...)` with the
{class}`~otto.host.limitation.Limitation` (kind `device`, with its
measurement) that says why the device cannot do it.  `user_refusal` is that
limitation for `user=`, set exactly when `run_user` or `exec_user` is
`refused`, `None` otherwise.  `run` and `exec` then refuse a declared option
for you, above their dry-run arm, with
{class}`~otto.host.errors.UnsupportedOptionError` (a `NotImplementedError`)
naming the option, the host and the limitation's reason; the command contract
pages list each declared refusal as an exception ({doc}`../command-contracts/index`).
`EmbeddedHost`'s refusals of `sudo=` and `user=` are measured on Zephyr's
shell: a family for another RTOS redeclares them with its own measurement, as
below, even where the answer is the same.

```python
import dataclasses

from otto.host import EmbeddedHost, OptionSupport
from otto.host.limitation import Limitation

NO_SUDO = Limitation(
    kind="device",
    affects="`sudo=` on `run` and `exec`",
    reason="The RTOS shell has no privilege levels.",
    measured_on=["2026-11-18, my-rtos 1.2: `sudo` answers `command not found`"],
)


class MyRtosHost(EmbeddedHost):
    capabilities = dataclasses.replace(
        EmbeddedHost.capabilities, sudo=OptionSupport.refused(limitation=NO_SUDO)
    )
```

`ZephyrHost` in `otto.host.embedded_host` is the in-tree worked example — it
re-declares `os_type`, `os_name`, and `command_frame` as class-level field
defaults and is registered under `"zephyr"` at module load.

(own-commands-in-an-override)=

### Keep otto's own commands alias-free in an override

otto types its own commands so that no alias of the host's shell reaches them
({ref}`otto-own-exec`).

A class that overrides `exec` or `run` still receives otto's own commands,
through that override. To keep them free of aliases, declare a keyword-only
`_own: bool = False` and pass it on to `super()`. An override of `run` does
it the same way as this override of `exec`:

```python
from otto.host import UnixHost


class AuditedHost(UnixHost):
    async def exec(self, cmd, *, _own: bool = False, **options):
        self.metadata.setdefault("commands", []).append(cmd)
        return await super().exec(cmd, _own=_own, **options)
```

Naming `_own` is what counts: a `**options` alone, which would carry it on,
is not. An override that does not name it gets otto's commands without the
protection, typed as your own commands are, with your aliases. That is the
overriding class's choice.

`_own` is all that a class overriding `exec` or `run` needs. The keyword
`owned` concerns only an override of `_run_exec`
({ref}`the _run_exec contract <run-exec-owned>`). `_own` is not an option of
`otto host <id> exec`.

### An `open_session` override owns its name rule

The base `open_session` refuses a name a live session holds. An override that
calls `super().open_session(...)` keeps that rule. One that builds its
sessions without calling the base owns the rule itself: nothing of otto's
checks a name it never sees.

### Fields of your own need a `HostSpec`

A `lab.json` entry reaches your class through a boundary spec, a
{class}`~otto.host.HostSpec` subclass that validates the entry and
refuses any key it does not declare.  `register_host_class` takes it as
`spec=`.  Left out, it is the spec registered for the nearest registered
ancestor — {class}`~otto.host.UnixHostSpec` under `UnixHost`,
{class}`~otto.host.EmbeddedHostSpec` under `EmbeddedHost` and
`ZephyrHost` — so a class that only re-declares inherited fields, like
`MyRtosHost` above, needs none.

A class that **adds** a field needs its own spec: subclass the inherited one
and declare the field there too.  The class and its spec must cover each
other: `register_host_class` refuses a class field the spec lacks, and a spec
field the class lacks, naming each — at registration (with `spec=` left out,
the inherited spec is checked then too), or at the first lookup for a class
given by `Ref`.  It also refuses a constructor parameter with no default that
nothing supplies: make it a required spec field, or give it a default.  How
each spec field reaches the constructor is its field kind, declared beside it;
{mod}`otto.host.construction` lists the kinds.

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

The spec has no `to_host`.  The stock builder,
{meth}`~otto.host.HostSpec.build_kwargs`, walks its fields by kind: `widget`
reaches `GadgetHost` as the entry wrote it, and `buffer_bytes`, written in
KiB, reaches it in bytes.  A field the entry leaves out is not passed, so the
class's own default applies.

- A plain field needs a class field and a spec field of the same name.
- A converted field adds `Convert(fn)`: `fn(value, build)` returns the
  constructor argument, or {data}`~otto.host.Omit` to pass none.  The
  field's type constrains its input — here `PositiveInt` refuses `0` before
  the conversion runs — so the conversion never checks it, and `otto init`'s
  doctor reports a bad value like any other.
- A check that needs the entry's context overrides `check_in` (below).
- Override `to_host` for construction that is not keyword arguments, or to
  act on the built host before it leaves the factory; build through
  `build_kwargs` either way.

Here a bench variant marks each host it builds with the address it was built
for:

```python
class BenchGadgetSpec(GadgetSpec):
    def to_host(self, *, ready):
        kw = self.build_kwargs(ready)
        host = ready.cls(**kw)
        host.metadata["bench"] = kw["ip"]
        return host
```

`ready` is the readiness record {meth}`~otto.host.HostSpec.validate_in`
issued for this spec, and it names the class to build.  `build_kwargs`
consumes it, so an override builds once per record and reads what it needs
from the arguments `build_kwargs` returned, never from `self` afterwards.
Under `create_host_from_dict` the factory scopes the build, so an override
keeps the data profile's console prompts; a host built by hand through
`host_context` gets them only from the stock `to_host`.

A constructor field that no lab entry supplies — your code fills it in after
construction — stays off the spec and says why on the class, with
{class}`~otto.host.construction.RuntimeOnly` (from `otto.host`). Here a
subclass of `GadgetHost` above adds one:

```python
from dataclasses import dataclass, field

from otto.host import RuntimeOnly


@dataclass(slots=True, kw_only=True)
class LoggedGadgetHost(GadgetHost):
    readings: list = field(
        default_factory=list, metadata={"otto": RuntimeOnly(reason="filled by our tests")}
    )
```

otto works on a copy of the host for `--term`, `--transfer` and any override
given to `get_host()`, such as `term=`. The copy keeps every constructor field. A
field declared `init=False` starts afresh in the copy, which is right for state
such as an open connection. If yours says which host this is, have the copy keep it:

```python
from dataclasses import dataclass, field

from otto.host import RuntimeOnly


@dataclass(slots=True, kw_only=True)
class TaggedGadgetHost(GadgetHost):
    asset_tag: str = field(
        default="",
        init=False,
        metadata={"otto": RuntimeOnly(reason="read by our setup code", kept_on_copy=True)},
    )
```

The copy then holds the very same object as the original, set after the copy's
own `__post_init__` has run.

A family with its own `__post_init__` calls `RemoteHost.__post_init__(self)`,
or that of the class it extends: it checks the fields that every remote host has,
such as `release_quiet`.

A class that sets an inherited field itself, as `field(init=False)` filled in
`__post_init__`, takes no constructor argument for it, so its spec re-declares
that field {class}`~otto.host.construction.Consume`: an entry may still carry
it, and it is validated but never passed on:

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

A class with no registered ancestor — a direct
{class}`~otto.host.remote_host.RemoteHost` subclass — has no spec to inherit,
so `register_host_class` refuses it unless you pass `spec=`, whatever its
fields.

### Checking an entry in its context: `check_in`

A field validator sees the entry alone. A check that needs the entry's context
— its element, its resolved profile, its host id, its preferences — goes in
`check_in(self, ctx)`, where `ctx` is a {class}`~otto.host.HostContext`.
Here a subclass of `GadgetSpec` above adds one:

```python
class GuardedGadgetSpec(GadgetSpec):
    def check_in(self, ctx):
        allowed = ctx.element.metadata.get("widgets")
        if allowed is not None and self.widget not in allowed:
            raise ValueError(f"widget {self.widget!r} is not one of {allowed}")
```

{meth}`~otto.host.HostSpec.validate_in` calls `check_in` once, after the
spec's structural checks and otto's own contextual checks pass. Raise any
exception to refuse the entry: `validate_in` raises it as a
{class}`~otto.host.HostValidationError` naming the host
(`host 'lab1': check_in failed: ValueError: …`), and a
`HostValidationError` you raise yourself passes through unchanged. `otto
init`'s doctor, host listing and lab loading report that message, naming the
host: the doctor as a problem, host listing as a recorded drop, and lab
loading inside its own error.

### What you inherit, and what you may re-declare

{class}`~otto.host.host.BaseHost` and {class}`~otto.host.remote_host.RemoteHost`
are `@dataclass(kw_only=True)` bases, and each shared field — its type, its
docstring, its default — is declared there exactly once.  `BaseHost` holds what
all five families answer; `RemoteHost` holds what the networked families add.
A subclass inherits the lot with its defaults already in place, whether it
subclasses `EmbeddedHost`, `UnixHost`, or `RemoteHost`/`BaseHost` directly
(a direct `BaseHost` subclass conforms but cannot be registered):
there is nothing to copy, and no field you must re-declare to make it exist.
The field-by-field reference is on {class}`~otto.host.host.BaseHost` and
{class}`~otto.host.remote_host.RemoteHost` in the API pages.

Re-declare a base field only to change its *value policy*: a different default,
`init=False`, or "required here".  Do it keyword-only — either under a
`kw_only=True` class as above, or as `field(kw_only=True, ...)` on that one
line — so the override cannot shift the positional signature.  An override
carries **no docstring**: the docstring lives with the field's one home.

To change a class's default term, transfer or impairer, redeclare its list
with the default first and leave the pin field alone. The first entry of the
class's list is its default:

```python
from dataclasses import dataclass, field

from otto.host import UnixHost


@dataclass(slots=True, kw_only=True)
class MyHost(UnixHost):
    valid_transfers: list[str] = field(default_factory=lambda: ["ftp", "scp"])
```

A lab entry's or a caller's own list still wins over the class's
({ref}`the selection rule <selection-rule>`). Do not redeclare `transfer: str = "ftp"` for this:
a redeclared pin is a pin, exactly as if every caller had passed it, and a
list written without `ftp` is then refused. The same holds for `term` and
`impairer`.

### Overriding `impair`

`host.impaired(…)`, the block form of `host.impair(…)`, does not call `impair`. A class that
overrides `impair` to do something more, such as telling a dashboard, has to override
`impaired` as well. A class that overrides neither has both, with its own impairer and
interfaces.

### Migrating a subclass written before the bases became dataclasses

Three things moved when the bases became dataclasses:

- **Hosts are value-compared and unhashable.** The bases generate `__eq__`, so
  `__hash__` is `None` on every host class, decorated or not.  A host can no
  longer be a dict key or a set member — key on `host.id` instead.
- **`element` is keyword-only on the embedded family.** It used to be the
  second positional argument of `EmbeddedHost`; pass `element=` now.
- **The `Host` protocol names three more members** — `as_user`,
  `switch_user` and the `current_user` property.  They were always there on
  `BaseHost`; now the contract says so, and
  {func}`~otto.testing.assert_host_conforms` checks each by its shape:
  `switch_user` must be an `async def`; `as_user` may not be a coroutine
  function or an undecorated async generator, the two shapes `async with` can
  never enter (an `@asynccontextmanager` method is the usual form); both must
  accept the protocol's keywords; and `current_user` must be a property.
  `BaseHost.as_user`'s refusal is an async context manager that raises
  `NotImplementedError` on `__aenter__`, so a family that cannot switch
  identity refuses at `async with host.as_user(...)`, not at the call.
- **A host no longer defines `app_shell`.** An application shell is entered
  as `async with MyApp(host, user=..., timeout=...)`: the shell opens its own
  session through the host's `open_session`, so a custom host needs nothing
  for it beyond a working `open_session`. Delete an `app_shell` override;
  otto never calls a leftover one and the conformance check ignores it.

### Proving it

```python
from otto.host import Element
from otto.testing import assert_host_conforms, assert_host_registrable


def test_my_rtos_host_conforms():
    assert_host_conforms(
        MyRtosHost, instance=MyRtosHost(ip="192.0.2.1", element=Element(name="dev"))
    )


def test_my_rtos_host_registers():
    assert_host_registrable(MyRtosHost)
```

To build a host in a test without the factory, validate the entry in its
context with {func}`~otto.host.host_context` and build from the record
that issues; `create_host_from_dict` is the same route plus the product
providers:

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

{func}`~otto.testing.assert_host_conforms` checks the call shapes production
depends on — read off the `Host` protocol itself, so a parameter added there is
asked of your class rather than silently skipped — and, given an `instance`,
probes each verb against what your `capabilities` promise for it: a verb
declared `refused` must raise `NotImplementedError` (on `run` and `exec`,
`UnsupportedOptionError`), and one declared anything else must not.  A
`sudo` or `expects` declared refused must raise `UnsupportedOptionError` on
`run` and `exec`, live and under a dry run, before any command is sent; one
declared honoured must not be refused.  The probes run inside a dry-run
context (the live refusal probe stops the call before it sends anything), so
nothing connects and no bytes move; what each value means is in {doc}`../cli/host/families`.  Call
it from a synchronous test — the probes drive their own event loop — and
close the `instance` afterwards (`asyncio.run(instance.close())`): the helper
leaves that to the caller.

Your `capabilities` are read per **class**, while behaviour can depend on the
**instance**: there is no dimension in the declaration for a host's own
configuration.  A class whose answer varies that way conforms on one instance
and reports a violation on another, both truthfully.  Probe the configuration
your declaration speaks for, and put the conditions in your row's `note` so a
reader of {doc}`../cli/host/families` sees them too.

The second test asks a different question.  **Conformance** is whether a class
keeps the `Host` contract, and any {class}`~otto.host.host.BaseHost` can:
`LocalHost` and `DockerContainerHost` conform, yet neither can be registered.
**Registrability** is whether `register_host_class` would accept the class: a
`RemoteHost` subclass declaring `capabilities`, with a spec it can resolve.
{func}`~otto.testing.assert_host_registrable` runs `register_host_class`'s own
checks and registers nothing; pass it the `spec=` you pass to
`register_host_class`.  Those checks include the coverage rule above, so a
field your class adds and your spec forgets fails here, not at load.

## Composition

Layer a defaults bundle over a custom class to create per-build profiles
without writing a new subclass:

```python
from otto.host import register_os_profile

# "my-rtos" is already registered as a host class (see above).
register_os_profile(
    "my-rtos-v1",
    base="my-rtos",
    defaults={
        "os_version": "1.0",
        "filesystem": "fat-ram",
        "max_filename_len": 32,
    },
)
```

Lab-data entries can then use `os_type: "my-rtos-v1"` to select this bundle.
The profile's defaults are merged beneath the host's own fields; host fields
always win.

## See also

- {doc}`../configuration/lab-config` — `lab.json` schema and project-level host defaults
- {doc}`../cli/host/embedded` — embedded host classes, command frames, and filesystems
- {doc}`extending-embedded` — writing a custom command frame or filesystem
- {doc}`../configuration/settings` — `init` modules and `settings.toml` field reference
