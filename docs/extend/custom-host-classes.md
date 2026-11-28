# Custom host classes
A **code profile** registers a host *class*: Python that changes how otto
talks to a host, not just what the lab entry says about it. Data profiles —
named bundles of lab-data defaults — are configuration and live in
{doc}`../configuration/os-profiles`.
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

(otto-own-exec)=
### The commands otto runs

otto runs commands of its own on a host: file operations such as `rm`,
transfers, probes, module and power commands, the monitor's parser commands,
reboot and shutdown, and the survey's scripts. No alias of the host's shell
reaches them: otto types each one so that the shell reads it with every alias
cleared, for that command alone (with the limits listed below). Your own
`run()` and `exec()` keep your aliases wherever the shell expands them. With
`alias rm='rm -i'` in the shell's startup files, `host.rm("f")` removes the
file. `host.exec("rm f")` asks its question and keeps the file under a
terminal ({ref}`what a command meets <terminal-what-a-command-meets>`), but
removes it on bash with `terminal=False`, where no alias is expanded
({ref}`the table in Moving from 0.20 <exec-moving-from-0-20>`).

Two other things change for otto's own commands:

- **When otto runs one of its commands with `run()`, it runs in a
  subshell.** A `cd`, `export`, `set` or variable that the command sets does
  not reach the next command. It can still read the shell's variables and
  functions. Put setup that must persist in your own `run()` or in a
  session-setup hook ({ref}`per-host-session-setup`).
- **otto types its own command as a longer line than the command.** The
  terminal holds one typed line in a buffer of fixed size, so a long command
  of otto's has less room left. The
  [line-length record](../architecture/subsystems/busybox-support.md#run-command-line-length)
  gives the figure.

**Commands you write in configuration.** A command that you write but otto
runs under a fixed contract is otto's own, because an alias would break
that contract. A power command (`power_control.on_cmd`, `off_cmd`,
`status_cmd`, {ref}`lab-power-control`) must drive the device, and a monitor
parser's command must print the text its parser reads. A command whose
effect is your own business is yours, and it runs as you would type it, with
your aliases. That covers a product's `install_cmd`, `uninstall_cmd` and
`check_cmd`, and your hooks.

**If you relied on an alias.** An alias that otto's commands, a power
command or a parser command used to pick up no longer applies
(`alias base64='busybox base64'`, say). Put an executable or a wrapper
script of that name on `PATH`, or spell the command out in full.

**Limits.** otto clears aliases, and only for the line it types. These still
reach otto's own commands, or still change them:

- **Shell functions still run.** A function named like a utility that otto
  runs (`rm`, `ls`, `base64`) runs in its place. A function named `eval` or
  `unalias` defeats the protection itself. `otto host <id> probe` names each
  such function it finds ({ref}`own-commands-survey`).
- **zsh suffix aliases** (`alias -s`) are not cleared. A zsh global alias
  (`alias -g`) on one of the words otto adds, `-a` or `:`, still expands.
- **A shell that the command starts is not covered.** That is sudo's
  `sh -c`, `su -c`, or a script's `#!` line. An alias that this shell's own
  startup files define applies inside it.
- **A shell with no `unalias`** runs otto's command anyway, with no refusal
  and no warning, and its aliases still apply. `otto host <id> probe` is how
  you find out: its aliases line reads `failed` there
  ({ref}`own-commands-survey`).
- **The shell's own aliases are cleared too.** mksh defines some of its
  builtins as aliases (`local`, `type`, `hash` and `integer` among them), and
  older ksh93 releases define `type` that way. otto's command loses them with
  every other alias, so a power or parser command of yours must spell them
  out: `typeset` for `local`, `whence -v` for `type`. On such a shell the
  probe's functions line reads `not checked`.
- **Caught signal handlers are reset** when otto runs one of its commands
  with `run()`. A handler that the shell set with `trap` goes back to the
  signal's default in the subshell, and an ignored signal stays ignored.
- **A command that catches Ctrl-C can outlive otto's stop on dash and
  BusyBox ash.** There, a command of otto's that traps INT and is slow to
  exit can still be running for a moment after otto stops it, and briefly
  overlap the next command. Only a power or parser command of yours that
  traps INT can do this.
- **otto's session lines are not covered.** These are the lines that open,
  recover and close a session and switch user with `su`, and the words otto
  puts around each command: the BEGIN and END `echo`, `case`, `set`, `unset`
  and the `stty` that restores the terminal. An alias named like one of
  these still reaches it.

`otto host <id> probe` checks, on the host's own shell, that no alias
reaches otto's commands ({ref}`own-commands-survey`).

#### How otto's commands reach an `exec`

A user's `exec` with `terminal` unset runs under a terminal where the host
offers one ({ref}`terminal-switch`). otto's own commands take their mode in
one of two ways:

- On a host whose `exec` is `BaseHost.exec` (most built-in classes, and a
  subclass that does not override it), they run without a terminal wherever
  the same call with `terminal=False` would be
  {ref}`accepted <terminal-false-per-host>`. Anywhere else they run under a
  terminal, as a user's command does.
- On a host whose class overrides `exec`, or an instance whose `exec` was
  replaced, they are calls to that public `exec`, with `terminal` unset. So
  there they follow the public default: a terminal where the host offers one.

A power command is otto's own (above) and has no `terminal` choice, so it
runs on the controller the way otto's other commands do: on a direct ssh
controller of a stock class, without a terminal, as before.

#### An override of `exec` or `run` opts in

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

### Migrating a subclass written before the bases became dataclasses

Three things moved when the bases became dataclasses:

- **Hosts are value-compared and unhashable.** The bases generate `__eq__`, so
  `__hash__` is `None` on every host class, decorated or not.  A host can no
  longer be a dict key or a set member — key on `host.id` instead.
- **`element` is keyword-only on the embedded family.** It used to be the
  second positional argument of `EmbeddedHost`; pass `element=` now.
- **The `Host` protocol names four more members** — `app_shell`, `as_user`,
  `switch_user` and the `current_user` property.  They were always there on
  `BaseHost`; now the contract says so, and
  {func}`~otto.testing.assert_host_conforms` checks each by its shape:
  `switch_user` must be an `async def`; `as_user` and `app_shell` may not be
  a coroutine function or an undecorated async generator, the two shapes
  `async with` can never enter (an `@asynccontextmanager` method is the usual
  form); all three must accept the protocol's keywords; and `current_user`
  must be a property.
  `BaseHost.as_user`'s refusal is an async context manager that raises
  `NotImplementedError` on `__aenter__`, so a family that cannot switch
  identity refuses at `async with host.as_user(...)`, not at the call.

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
