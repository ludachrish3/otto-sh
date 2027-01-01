# Extending otto with custom connection and transfer backends

*Reference.*

The contracts for the connection, file-transfer, login-proxy, session-setup and
power-controller backends a project registers, with a worked example. For new
embedded shells, filesystems and loaders, see {doc}`extending-embedded`.

otto reaches a host over a **connection** (the interactive shell transport) and
moves files with a **transfer** backend (the file-copy protocol). Both are
selected by a registered string in lab data, and both are open the same way
command frames and filesystems are (see {doc}`extending-embedded`): your project
registers a class from an `init` module listed in `.otto/settings.toml`, so the
registration runs before any lab data loads. The two seams are:

- {func}`~otto.host.connections.register_term_backend` — the **connection** for
  a host (`term` in lab data). The built-ins are `ssh`, `telnet` and
  `console`, all {class}`~otto.host.connections.ConnectionManager`. Each term
  declares the host families it serves (see below): `ssh` serves `{'unix'}`;
  `telnet` and `console` (a serial console behind a telnet server,
  {ref}`console-term`) serve `{'unix', 'embedded'}`.
- {func}`~otto.host.transfer.register_transfer_backend` — the **file transfer**
  backend (`transfer` in lab data), which spans both host families. The built-ins are
  the unix protocols `scp` / `sftp` / `ftp` / `nc` and the embedded `console`
  (plus the reserved `tftp`).

For the lab-data fields that select them (`term`, `transfer`), see
{doc}`../configuration/lab-config`; for the host classes that carry them, see {doc}`custom-host-classes`.

## Registration errors and replacing a built-in

Both seams (and every other extension point in otto — host classes, lab
repositories, CLI commands) share one registry engine
({class}`~otto.registry.Registry` and {class}`~otto.registry.BackendRegistry`
tables).
An unknown selector doesn't just fail — the error lists every registered name
for that seam and, when your typo is close to a real one, suggests it:

```text
ValueError: Unknown transfer backend 'sftpp'. Did you mean 'sftp'? Registered: console, ftp, nc, scp, sftp, tftp. Custom entries can be added via otto.host.transfer.register_transfer_backend().
```

Registering the *same* name twice is a hard failure by default, naming both
modules. If you deliberately want to replace a built-in (for example,
swapping in your own `json` lab-repository backend, or overriding otto's
stock `ssh` term with a hardened variant), pass `overwrite=True` to the
`register_*` function:

```python
from otto.host import register_transfer_backend

register_transfer_backend("scp", MyHardenedScp, overwrite=True)
```

Without `overwrite=True` this raises
`DuplicateRegistration: transfer backend 'scp' is already registered by 'otto.host.transfer.registry'; ...`
(a `ValueError`).
CLI top-level commands follow the same rule; see
[Collisions](extending-cli-reference.md#collisions).

A built-in may instead *yield* its name: your registration of that name
replaces it without `overwrite=True`, and otto logs one warning naming both
modules (otto's own backend of that name is then unavailable in the process).

(configured-backends)=
## Configured backends: one wrapper shape

A backend that takes its own options from a settings table is a
*configured* backend. Lab sources ({doc}`lab-source-backends`), inventories
({doc}`inventory-backends`), creds stores ({doc}`creds-backends`),
reservation backends ({doc}`reservation-backends`) and power controllers
({ref}`power-controllers`) are configured backends. Every configured seam
registers with the same wrapper shape (an inventory backend also takes
`snapshot_cache=`):

```python
register_<seam>(name, *, config, factory, overwrite=False)
```

`config`
: The model that parses one declaration's options: a pydantic model, or any
  class with a `model_validate(raw, context=...)` classmethod and a
  `model_dump(mode="json")` method. Otto calls
  `config.model_validate(options, context={"env": env})` once per
  declaration, where `env` is the seam's environment (a
  {class}`~otto.labs.LabSourceEnv`, {class}`~otto.inventory.InventoryEnv`,
  {class}`~otto.creds.CredsEnv`, {class}`~otto.reservations.ReservationEnv`
  or {class}`~otto.host.PowerEnv`); a validator reads `info.context["env"]`
  to anchor a relative path. A validator's error message is shown to users
  verbatim, so never interpolate the value into it: name the field and the
  rule instead (`"must name the inventory file"`, never `f"bad path {value}"`),
  because the value may be a token. The parsed configuration
  must be **deep-copyable**: otto hands the factory a fresh copy at every
  build, so a factory that changes its configuration cannot change the next
  build.

`factory`
: A callable that receives one {class}`~otto.registry.Configured` (its
  `config` is the parsed configuration, its `env` the seam's environment) and
  returns the backend.

Either may be a {class}`~otto.registry.Ref` (`"module:attr"`), which otto
imports the first time it needs it, so registering costs no import.

Otto **prepares** a declaration (parses its options, once) and then
**builds** it (calls the factory) as two stages, after every project's `init`
modules have run, so a backend registered by any project serves a declaration
in any project. Each stage's failure raises the seam's construction error (a
`ValueError` beneath the seam's domain error), and the message names the
stage (`lookup`, `resolution`, `parse`, `stale preparation`, `construction`
or `result`), the backend, the module that registered it and the file that
declared it. A parse failure names the field and why; it never quotes the
value it rejected, which may be a token.

A config model may also define `prepared_facts()`, which otto reads after
parsing. A lab source uses it to say which files it reads; see
{doc}`lab-source-backends`.

## `host_families` applicability

A backend declares which host families it serves. For a **transfer** backend
this is the class attribute {class}`~otto.host.transfer.BaseFileTransfer`'s
`host_families` — a `frozenset[str]` subset of `{'unix', 'embedded'}`. For a
**term** backend, where ssh/telnet share a single `ConnectionManager` class, the
families are recorded per registered name (the `host_families` keyword on
{func}`~otto.host.connections.register_term_backend`): `ssh` serves `{'unix'}`,
`telnet` serves `{'unix', 'embedded'}`.

This is not advisory. The host spec's `field_validator` checks two things for
every entry in `valid_terms` / `valid_transfers` before the host is constructed:
that the selector is **registered**, and that the host's family is **in** the
backend's families. A misapplied selector — `console` on a unix host, or `ssh`
on an embedded host — fails with a clear error naming the families the backend
actually serves, rather than blowing up at connect time. A backend registered
with **empty** families can never validate on any host, so both
`register_transfer_backend` and `register_term_backend` reject it at
registration time.

## `progress_granularity` — what the backend promises the bar

`register_transfer_backend` refuses a class in the same way for a second
missing declaration: {class}`~otto.host.transfer.BaseFileTransfer`'s
`progress_granularity`, a {class}`~otto.host.transfer.base.ProgressGranularity`
stating, per direction, the most `bytes_done` may advance between two
consecutive progress events. A backend that reads its source in 8 KiB blocks
and reports once per block declares `ProgressGranularity(put=8192, get=8192)`.

A direction that emits exactly **one** event, at completion — a whole-file
transfer with no intermediate observation, as `console`'s get is — declares
that arm `None` and **must** explain itself in `note`; the dataclass refuses a
`None` arm with an empty note, and refuses a stride that is not a positive
byte count, so a bad declaration cannot even be constructed. The note appears
beside the promise on {doc}`../cli/host/families`, so write it for a user
reading it there.

A backend whose stride is configured per instance declares its DEFAULT on the
class and overrides
{meth}`~otto.host.transfer.BaseFileTransfer.effective_progress_granularity` to
answer the configured value — `scp` does exactly this, reading the `block_size`
that its options hand to `asyncssh.scp` (including one set through `extra`, which
is applied last and therefore wins). Such a backend must read the INSTANCE
wherever the promise has to hold for a live host, because its class attribute is
only the default. A backend whose stride is FIXED has nothing to override and
reads its own class attribute freely — `sftp` passes
`self.progress_granularity.put` / `.get` straight to asyncssh as
`block_size`.

## `authenticates` — whether the backend logs in with a cred

A backend states whether it performs its **own** login. For a transfer backend
this is the class attribute {class}`~otto.host.transfer.BaseFileTransfer`'s
`authenticates` (default `False`); for a term backend it is the required
`authenticates` keyword on
{func}`~otto.host.connections.register_term_backend`, beside `host_families`.
`ssh`, `telnet` and `ftp` declare `True`; the `scp`, `sftp`, `nc`, `shell`
and `console` *transfer* backends ride a term session and inherit its
identity, so they stay `False`. (The `console` *term* backend is a different
registration and declares `True`.)

The declaration has one consumer: a cred's `protocols` scope
({ref}`cred-protocols`) may only name an authenticating backend. Both
registration functions refuse a non-bool. A transfer backend that does not
log in has nothing to write: the inherited `False` is its declaration.

## `supports_mode` — whether the backend can set permission bits

A transfer backend states whether it can apply a permission `mode` to the
files it uploads: {class}`~otto.host.transfer.BaseFileTransfer`'s
`supports_mode` (default `False`). `put_files` reads it before any byte moves
and refuses a `mode` the backend could never honour. A backend that declares
`True` overrides {meth}`~otto.host.transfer.BaseFileTransfer.apply_mode`:

```python
from pathlib import Path

from otto.result import Result


async def apply_mode(self, dest_paths: list[Path], *, mode: int) -> Result: ...
```

`put_files` calls it once, after the transfer and only when the caller gave a
mode. `dest_paths` holds the destination paths of the files that landed —
never a file that failed or was skipped — and the call is skipped when none
landed. `mode` is already parsed to an `int`. Apply it in one batched
operation ({func}`~otto.host.transfer.chmod_command` builds one `chmod` for the
whole list) and run it through the `exec_cmd` your `create` captured from the
context, then return a `Result`: on failure, every landed file's entry
becomes an `Error` that keeps `value=dest_path`, because its bytes did land.
The unix backends share one implementation, a single `chmod` over the host's
shell; the embedded backends leave `supports_mode` `False`, since a Zephyr
filesystem has no permission bits. The base `apply_mode` raises, so a backend
that declares `True` without overriding it fails every put given a mode.

## The `create(ctx)` construction contract

Both seams construct through a uniform classmethod. The host assembles a frozen
DTO — a {class}`~otto.host.transfer.TransferContext` (or a
{class}`~otto.host.connections.TermContext`) — carrying everything any backend in
that family needs at its call site, and hands it to the registry:
{func}`~otto.host.transfer.build_transfer_backend` (or
{func}`~otto.host.connections.build_term_backend`) takes the selected name and
the context, calls the registered class's `create(ctx)`, and returns the built
backend. A custom backend overrides `create` and reads only the fields it needs:

- every transfer backend can read `transfer` (the selected name), `host_name`
  and `max_filename_len` (the host's longest file name, 255 unless the host
  declares one);
- a **unix** transfer backend reads `connections`, `exec_cmd`, `nc_options`,
  `scp_options`, `sftp_options` (the host's SFTP option table, or `None`),
  `get_local_ip`, `userland` — the host's shared capability
  resolver, whose answers are only readable after `await ctx.userland.resolve()`
  — and `exec_line_room`, a callable that takes a command and answers how many
  characters a quote-free payload inserted into its line may add on this host,
  otto's framing and its quoting of the command counted (`None` when nothing
  bounds it), which a
  backend that puts its payload *in* the command line needs and one that opens
  its own data channel does not. It may also read `spawn_cmd`: awaited with a
  command, it starts it as `exec_cmd` would and returns its task once the
  command has been typed, so a backend can time a long-running remote command
  from that moment rather than from its session opening (`None` where the host
  offers none, and on a host whose class overrides `exec`, so the override sees
  that command too);
- an **embedded** transfer backend reads `exec_cmd` and `filesystem`.

Selector validation runs before construction, so a backend never sees a ctx
missing the fields its family supplies. The registered string is the **only**
way to select a backend: unix and embedded hosts both build their term backend
through `build_term_backend(name=term, ctx=ctx)` and their transfer backend through
`build_transfer_backend(name=transfer, ctx=ctx)`, so a replacement registered over a
built-in name with `overwrite=True` reaches every host that selects that name,
a test double included. The options an embedded host forces are listed on
{class}`~otto.host.connections.TermContext`.

A failed build raises the seam's construction error,
{class}`~otto.host.connections.TermConstructionError` or
{class}`~otto.host.transfer.TransferConstructionError` (each a `ValueError`),
with the cause chained. Its message names the stage — `lookup` (the name is
not registered; registered names and a near miss are listed), `resolution`
(the class failed to import, or a built-in's class disagrees with the
declarations stated for it), `construction` (`create` raised) or `result`
(`create` returned something that is not a `ConnectionManager` or a
`BaseFileTransfer`) — the backend, and the module that registered it.

Each registration also records its declarations as metadata, a
{class}`~otto.host.connections.TermMetadata` or a
{class}`~otto.host.transfer.TransferMetadata`, which is read without
importing the backend: `TERM_BACKENDS.peek(name).metadata.host_families`
answers for a backend registered by reference without loading its module.
`register_transfer_backend` copies the three class declarations into the
metadata; `register_term_backend` takes them as keywords, and its class may be
a {class}`~otto.registry.Ref` (`Ref(target="my_pkg.terms:MyTerm")`), imported the
first time a host builds the term.

## `tftp` is reserved

`tftp` is registered and applicable to embedded hosts, so it validates
cleanly in lab data. Its transfer body, however, raises `NotImplementedError`
— it reserves the name and is not a working backend.

## A worked example

A custom transfer backend subclasses
{class}`~otto.host.transfer.BaseFileTransfer`, declares its `host_families`
and its `progress_granularity` (XMODEM logs in to nothing, so it keeps the
inherited `authenticates = False`), overrides `create`, and implements the two
abstract hooks {meth}`~otto.host.transfer.BaseFileTransfer.run_put` /
{meth}`~otto.host.transfer.BaseFileTransfer.run_get` (each must call
`progress_factory()` once per source file so the transfer reports progress, in
steps no larger than the granularity it declared). otto calls them from
`put_files`/`get_files`; nothing else should.

`run_put`/`run_get` return `dict[Path, Result]` — one entry per source
file, keyed exactly as passed (no resolution). The public `put`/`get`
methods fold that mapping into an aggregate `Result` via
{func}`~otto.host.transfer.aggregate_transfer`: `value=dest_path` on a
per-file success and a per-file `msg` on failure. Every source is attempted,
whatever its siblings do — a backend that carries one file at a time still
moves on to the next after a failure, rather than answering for the files it
has not tried:

```python
# .otto/init.py — registered via [init] in .otto/settings.toml
from pathlib import Path

from otto.host import register_transfer_backend
from otto.host.transfer import BaseFileTransfer, ProgressGranularity, TransferContext
from otto.result import Result
from otto import Status


class XmodemTransfer(BaseFileTransfer):
    host_families = frozenset({"unix", "embedded"})
    # XMODEM moves 128-byte data blocks; this backend reports one per block.
    progress_granularity = ProgressGranularity(put=128, get=128)
    # authenticates and supports_mode are declarations too: this backend makes them
    # by inheriting BaseFileTransfer's defaults (False, False).

    @classmethod
    def create(cls, ctx: TransferContext) -> "XmodemTransfer":
        return cls(name=ctx.host_name, max_filename_len=ctx.max_filename_len)

    async def run_put(self, src_files, dest_dir, progress_factory, *, concurrent: bool = True):
        async def _put_one(src: Path) -> Result:
            progress = progress_factory() if progress_factory is not None else None
            ...  # send src over XMODEM; drive `progress` as bytes move
            return Result(status=Status.Success, value=dest_dir / src.name)

        return await self.dispatch_per_file(src_files, transfer_one=_put_one, concurrent=concurrent)

    # same shape as run_put, reading from the device instead
    async def run_get(self, src_files, dest_dir, progress_factory, *, concurrent: bool = True):
        async def _get_one(src: Path) -> Result:
            ...  # receive src over XMODEM
            return Result(status=Status.Success, value=dest_dir / src.name)

        return await self.dispatch_per_file(src_files, transfer_one=_get_one, concurrent=concurrent)


register_transfer_backend("xmodem", XmodemTransfer)
```

Both hooks hand one per-file coroutine to the base's
{meth}`~otto.host.transfer.BaseFileTransfer.dispatch_per_file`
rather than writing the loop themselves: it honours `concurrent` and the
instance's `concurrency_limit`, and an exception out of `_put_one` becomes
that file's own `Error` entry while its siblings keep moving.
`concurrency_limit` defaults to 1 — override it only if the protocol really
can carry more than one file at once (XMODEM cannot). The rules the flag obeys are documented
once, in {ref}`concurrent-transfers`.

Callers see the aggregate, not the per-backend hooks — `put`/`get` still
return a single `Result` whose `value` is the per-file mapping:

```python
result = await host.put(src_files=[Path("a.bin"), Path("b.bin")], dest_dir=Path("/tmp"))
assert result.is_ok
assert result.value[Path("a.bin")].value == Path("/tmp/a.bin")
```

A host then selects it with `"transfer": "xmodem"` on its `lab.json` entry,
inside the element that holds it:

```json
{
  "name": "mote", "labs": ["embedded"],
  "hosts": [{ "ip": "192.0.2.7", "os_type": "embedded", "transfer": "xmodem" }]
}
```

Because the selector validator and `otto schema export` both read the **live
registry** after init modules load, the new `xmodem` name is accepted in lab
data, appears in shell completion, and is included in the generated JSON Schema
automatically — there is nothing else to wire up. (For the schema export, see
{doc}`../cli/schema/editors`.)

A custom `term` backend follows the same shape against
{class}`~otto.host.connections.ConnectionManager` and
{class}`~otto.host.connections.TermContext`, registered via
{func}`~otto.host.connections.register_term_backend` and selected with
`"term": "..."`. Because ssh/telnet share one `ConnectionManager` class, a
term's applicable families are passed as a **required** keyword argument to
`register_term_backend` rather than declared as a class attribute the way a
transfer backend does:

```python
register_term_backend("my_term", MyTerm, host_families=frozenset({"unix"}), authenticates=True)
# host_families and authenticates are required (no default) — omitting either raises TypeError
```

`TermContext` does not carry `user`; a backend that needs the session
identity asks the manager it builds for `login_target_for(protocol=ctx.term)`.
A backend with its own `create` passes every field of `ctx` on that its manager
takes. A manager built without `release_quiet=ctx.release_quiet` uses otto's
default, whatever the host says ({ref}`how long the line must be silent <release-quiet>`).

A backend that opens a telnet stream of its own with
`otto.host.telnet.open_telnet_connection` says two things for
{ref}`faster commands through a hop <telnet-through-a-hop>`: `forwarded=True`
when it dials a forward through a hop, and `accepts_iac_nop` from the options
table of that connection (`telnet_options` or `console_options`). Without them
the stream is opened as a direct one, and otto sends nothing extra on it.

### Reporting the session's ends

otto can ask a host where its own session arrives: the host's address and
port, and the address the session came from. The answer is a
{class}`~otto.host.SessionEnds`, from
{meth}`~otto.host.RemoteHost.session_ends`. Behind NAT, a port forward or a
hop, it differs from the lab's `ip` and port.

A term reports its ends through one optional method,
{meth}`~otto.host.connections.ConnectionManager.session_ends_command`. It
returns a shell command, or `None` when the term cannot report them. The
built-in `ssh` term prints `SSH_CONNECTION`. Every other term, yours
included, returns `None` unless its class overrides the method, so a custom
term keeps working without it.

To report the ends, return a command that prints one line of four fields,
the same form as `SSH_CONNECTION`: the client's address, the client's port,
the host's address and the host's port.

```python
class MyTerm(ConnectionManager):
    def session_ends_command(self) -> str | None:
        return 'printf "%s\\n" "$MY_SESSION_ENDS"'
```

otto runs the command in the session's own shell, never with `sudo`, since
`sudo` and `su` drop such variables. A failed command, an empty line or a
line it cannot read means the ends are unknown.

### Proving it

```python
from otto.testing import assert_transfer_backend_conforms


def test_xmodem_conforms():
    assert_transfer_backend_conforms(XmodemTransfer)
```

{func}`~otto.testing.assert_transfer_backend_conforms` runs every rule above:
the three declarations `register_transfer_backend` demands (`host_families`,
`progress_granularity` and `authenticates`), an async `apply_mode` override
when `supports_mode` is `True`, an overriding `create`, nothing left abstract,
and the call shapes the host and the base class rely on — read off
`BaseFileTransfer`'s own definitions, so a keyword added there is asked of
your backend rather than silently skipped.  It raises once, listing every
violation.

## Login proxies

Some accounts can't be reached by direct authentication — the classic case is
a service user with no login shell. A `creds` entry for one of these names a
**login proxy**: {func}`~otto.host.login_proxy.register_login_proxy` registers
a small async callable, from an `init` module, that drives whatever steps
*become* that user (`su`, `sudo -u`, entering a container, ...) after otto has
already authenticated as a different, directly-loginable account. It is the
same named-registry seam as the term/transfer backends above — registration
runs before any lab data loads, duplicate names fail loud unless
`overwrite=True`, and an unknown name at lookup time lists what's registered —
just keyed by proxy name instead of `term`/`transfer`, and selected from a
cred entry instead of a host entry.

### The callable contract

```python
async def proxy(io: ProxyIO, ctx: ProxyContext) -> None: ...
```

{class}`~otto.host.login_proxy.ProxyIO` is the minimal handle a proxy drives —
`send`/`expect` — satisfied alike by the raw session used at session
establishment, the `login --user` bridge, and the `switch_user`/`as_user`
elevation path, so one proxy function runs unmodified over all three.
{class}`~otto.host.login_proxy.ProxyContext` carries `target` (the
{class}`~otto.host.login_proxy.Cred` being become — its `login`/`password`/`params`), `via`
(the cred currently in control), and `host_id` (for error messages) —
**not** the host object itself: calling `run()` mid-proxy on the very session
being established would deadlock. Host-specific data rides in
`target.params`; a proxy that needs more of its host reads it
{ref}`the way a session-setup hook does <session-setup-host-attributes>`.

The built-in `"su"` proxy — the default for any cred with no `proxy` field —
is a proxy like any other, registered the same way:

```python
async def _su_proxy(io: ProxyIO, ctx: ProxyContext) -> None:
    login = ctx.target.login
    dash = " -" if bool(ctx.target.params.get("login_shell", True)) else ""
    cmd = f"su{dash}" if not login else f"su{dash} {shlex.quote(login)}"
    await io.send(cmd + "\n")


register_login_proxy("su", _su_proxy, prompt=r"[Pp]assword:")
```

It sends the switch line and stops. Notice what is *not* there: the proxy
never waits for a password prompt and never sends one. It declares the prompt
its mechanism can raise, and the engine answers it.

Every hop ends with a shell resync that settles, then probes until the new
shell answers. On a hop otto expects to be challenged, the settle *watches*
for the declared prompt and every probe afterwards can still recognise one. A
password is sent only when it is wanted, and exactly **once** when it is; a
cred with no password gets an error naming the account that asked.

otto expects a challenge on every hop whose via account is not `root`, for
every proxy that declares `prompt=`; a cred's `expect_prompt` param overrides
that prediction either way (see `params` in
{doc}`../configuration/host-sources`).

The probe reads back `id -un` as well as `$?`, so the resync also proves
**who** answered. A rejected password — `su` reports the failure and exits
back to the calling shell, which still answers a liveness probe — becomes
a clear error instead of a session that quietly runs the block as the
wrong user.

:::{warning}
Declare `prompt=` only if your proxy does **not** answer the prompt itself. If
it does both, the engine finds the prompt already gone, and the password it
sends next is read by the new shell as a *command* — landing in shell history
and in `ps`. A proxy that handles its own credentials simply omits `prompt=`.
:::

Note the `log=LogMode.NEVER` otto puts on every password send — the
password-hygiene convention for logged output applies inside a proxy step
exactly as it does everywhere else a credential is sent. `ctx.target.password`
and `ctx.via.password` are pydantic `SecretStr`s, so a traceback's locals show
only a mask. Send one as it is: `io.send` writes a `SecretStr` as its value and
a newline, unwrapping it only inside the transport's own write, so no frame of
your proxy or of otto holds the raw password:
`await io.send(ctx.target.password, log=LogMode.NEVER)`. Never wrap a formatted
string (`SecretStr(f"{pw}\n")`): formatting a `SecretStr` gives its mask.

It sends the **login-shell** form, `su - <login>`: the target's environment
is set up from its own profile, the new shell starts in the **target's home
directory**, not the caller's cwd, and the environment is reset rather than
inherited. A cred that needs the inheriting form sets
`params={"login_shell": false}`, so you rarely need a custom proxy just to
drop the dash.

Register your own the same way, with an optional `undo=` that reverses the
steps for `as_user` restore. The default reversal (used by `"su"`) sends a
bare `exit`, correct for any su/sudo-style nested shell; only an exotic proxy
needs to override it:

```python
# .otto/init.py — registered via [init] in .otto/settings.toml
from otto.host.login_proxy import ProxyContext, ProxyIO, register_login_proxy


async def enter_container(io: ProxyIO, ctx: ProxyContext) -> None:
    container = ctx.target.params["container"]
    await io.send(f"docker exec -it {container} sh\n")


register_login_proxy("docker-shell", enter_container)
```

A runnable version of this pattern — construction, registration, and
{func}`~otto.host.login_proxy.resolve_chain` resolving the directly-loginable
cred a proxied one becomes — lives in `otto.examples.login_proxy`
(`src/otto/examples/login_proxy.py`).

### Selecting a proxy from `creds`

A cred entry's `proxy` field names the registered proxy; `via` names another
entry in the same host's `creds` list to authenticate as first (omit it to
default to the first directly-loginable entry):

```json
"creds": [
    {"login": "admin", "password": "hunter2"},
    {"login": "appuser", "proxy": "docker-shell", "via": "admin",
     "params": {"container": "app1"}}
]
```

`proxy` names are validated against the registry at lab-load time, in the same
place and the same way as `term`/`transfer` selectors — a typo'd proxy name
fails loud at load, listing the registered proxies, rather than failing later
mid-connection. See {doc}`../configuration/host-sources` for the full `creds` field reference,
including the ownership consequences of proxying (which transfer paths land
files owned by the via-user vs. the proxied target user).

## Session setup hooks

A **session setup** is arbitrary async code otto runs once on every shell
session it opens, after the readiness handshake and after every login-proxy
hop, with a real {class}`~otto.host.session.HostSession` in hand. It is the
seam for everything a host needs before its shell is fit to use: exporting
variables, provisioning through an {class}`~otto.host.app_shell.AppShell`, or manoeuvring
from the shell otto lands in into the application the host's
`command_frame` describes. Registration is the same named-registry seam as
the backends above.

### The callable contract

```python
async def setup(session: HostSession, ctx: SetupContext) -> None: ...
```

`session` is a real session: `run()` returns results with exit codes through
the session's *current* frame, `send`/`expect` are raw, and
an {class}`~otto.host.app_shell.AppShell` constructed on it works. {class}`~otto.host.session_setup.SetupContext`
carries `host_id`, `host_name`, `user` (the identity the session is in —
leave it alone; becoming someone is a login proxy's job), `params` (the
table's other keys) and `kind`: `"default"`, `"named"`, `"exec_pool"` or
`"bridge"`, so work that must happen once is done on the default session
only. The hook does **not** receive the host: a call back into it would
wait for the session being opened, and otto refuses it by name
({ref}`session-setup-reentry`). A hook that leaves a session opened for a
user (an `"exec_pool"` or `as_user=` session) as someone else is refused
the same way; switch inside `session.as_user(...)` instead.

(session-setup-host-attributes)=
A hook that needs its host's attributes (its lab metadata, say) looks the
host up by id in the whole lab:
`otto.context.get_context().unscoped.lab.hosts[ctx.host_id]`. Not
`get_host`: the hook also runs for a hop, and a hop may be outside the run's
scope ({ref}`project-scope-hosts`). Read attributes only, and never call the
host's session methods (`run`, `exec`, `send`) from a hook, for the reason
above.

```python
# .otto/init.py — registered via [init] in .otto/settings.toml
import shlex

from otto import SetupContext, register_session_setup
from otto.host import HostSession


async def provision_app(session: HostSession, ctx: SetupContext) -> None:
    await session.run(f"export APP_ENV={shlex.quote(ctx.params.get('env', 'lab'))}")
    if ctx.kind == "default":
        await session.run("app-admin create-db otto_test")


register_session_setup("provision-app", provision_app)
```

The param is quoted because it is lab data going into a shell command: an
`env` with a space in it would otherwise export the first word and run the
rest.

A runnable version — registration, the name-or-table coercion, and the
did-you-mean error — lives in `otto.examples.session_setup`.

### Landing and target dialects, and `enter_frame()`

Until the hook returns, the session's frame is the **landing** frame
(`landing_frame`, defaulting to `command_frame`). A hook that has moved the
console into a different application uses `send`/`expect` for that stretch,
then either calls `await session.enter_frame()` to switch to the
`command_frame` now — useful to verify the application in its own dialect
before returning, and it takes a `timeout=` for a slow start — or simply
returns. Either way otto runs frame entry once more after the hook,
unconditionally: that repeat is the confirmation, the target frame's own
handshake with fresh markers, and it is what turns "the hook returned" into
"the shell answers". A hook that returns parked somewhere that cannot
answer the frame fails there with the host and hook named.

In a `"raw"` landing there is no landing dialect: `run()` raises
{class}`~otto.host.errors.RawLandingError` until `enter_frame()`, and the
hook works with `send`/`expect` alone. On a `console` host with
`console_options.login: false`, the hook logs in with
`await session.console_login()` once it has the line at `login:`
({ref}`console-term`). A cancelled `expect()` is fatal
there — a raw frame has no recovery probe to render, so the session is
marked dead and the open fails — so give the hook's `expect` timeouts
generous budgets rather than tight ones.

In a **framed** landing, calling `run()` after navigating away without
entering the frame fails slowly: the framed command waits out its timeout,
recovery fails, and the open fails as
{class}`~otto.host.errors.SessionSetupError`.

### Consequences

- A hooked Unix host, like one whose login is proxied, has no session
  without a terminal: the hook is written for a terminal, so a session without
  one cannot run it. Every `exec` there, otto's own commands included, takes a pooled
  session with a terminal, and `terminal=False` is refused
  ({ref}`terminal-switch`).
- `close()` on the handle refuses while the session is being established.
- On the `login` bridge, the hook runs before the pumps start; the landing
  frame's echo is restored before the hook (so a hook that leaves the landing
  shell does not strand the pty echo-off), and the target frame's
  `restore_interactive()` runs after frame entry. On an embedded host that
  line is sent with or without a hook. Login-proxy hops are
  replayed over that framed session, so each hop line is written into the
  session log — where the plain `--user` replay on a host without a hook
  logs nothing.
- For frame authors: `CommandFrame.restore_interactive()` returns the line
  that undoes what your handshake did to a terminal (`None` if nothing). On
  a console, whose line outlives the session, a frame can also save the
  settings it found (`save_terminal(m)`) and put exactly those back
  (`restore_terminal(saved)`); the defaults save nothing and restore with
  `restore_interactive()`. Where the console's shell outlives the session
  too, a frame can offer a work shell that the session runs in and leaves
  at close (`work_shell(prefix=)`, {ref}`frame-work-shell`).

### Selecting a hook from lab data

`"session_setup": "provision-app"` or
`"session_setup": {"type": "provision-app", "env": "lab"}` on the host entry;
`"landing_frame"` beside it when the landing shell differs. Both are
validated at lab load. See {ref}`per-host-session-setup`.

### A landing dialect of your own, shared by a fleet

`landing_frame` names any registered frame, so a landing otto does not
ship — a bootloader, a vendor's maintenance shell — is a
{class}`~otto.host.command_frame.CommandFrame` subclass registered with
{func}`~otto.host.command_frame.register_command_frame`, exactly like a target frame
({doc}`extending-embedded` walks through the methods). Give it a real
handshake when the landing answers one (U-Boot has a prompt and an `echo`),
and a hook can `run()` bootloader commands framed before it `send`s `boot`
and waits for the kernel's login. Subclass {class}`~otto.host.command_frame.RawFrame`
only to keep raw semantics under a name of your own: every `RawFrame` is
raw to the session, `run()` included.

When many hosts share the same landing and the same manoeuvre, bundle both
in an {func}`~otto.host.os_profile.register_os_profile` and let each host select the
bundle with one key:

```python
register_os_profile(
    "uboot-linux",
    base="unix",
    defaults={
        "landing_frame": "uboot",
        "session_setup": {"type": "uboot-to-linux", "kernel": "zImage"},
    },
)
```

A host entry then says `"os_type": "uboot-linux"` and inherits both fields;
a host that sets either key itself wins over the profile, field by field.

(power-controllers)=
## Power controllers

A power controller powers a host on and off from somewhere the host can be
reached: a hypervisor, a PDU, a BMC. The built-in `command` controller runs
configured shell commands on a controller host
({doc}`../cli/host/capabilities/power`). A controller of your own is a
configured backend ({ref}`configured-backends`): a config model parses the
host's `power_control` table (every key but `type`), and a factory builds the
{class}`~otto.host.PowerController` from it. Register it from an `init`
module:

```python
# .otto/init.py — registered via [init] in .otto/settings.toml
from pydantic import ConfigDict

from otto.host import Host, PowerController, PowerEnv, register_power_controller
from otto.models import OttoModel
from otto.registry import Configured
from otto.result import Result


class PduConfig(OttoModel):
    model_config = ConfigDict(frozen=True)

    pdu: str
    outlet: int


class PduController(PowerController):
    def __init__(self, config: PduConfig) -> None:
        self.config = config

    async def on(self, host: Host) -> Result: ...

    async def off(self, host: Host) -> Result: ...


def pdu(c: Configured[PduConfig, PowerEnv]) -> PduController:
    return PduController(c.config)


register_power_controller("pdu", config=PduConfig, factory=pdu)
```

A host then selects it in lab data:

```json
{
    "power_control": {"type": "pdu", "pdu": "pdu-rack1", "outlet": 3}
}
```

The config model parses a host's table when otto validates the host, and the
factory runs only when otto builds it; both receive a
{class}`~otto.host.PowerEnv` naming that host (the factory as `c.env`).
{ref}`lab-power-control` says when each runs and how a failure is reported.

The host to act on is passed to every call (`on(host)`, `off(host)`,
`status(host)`, `cycle(host)`), so a controller holds only its configuration.
`status` returns `None` unless you override it (the host then cannot toggle),
and `cycle` runs `off` then `on` unless you override it with a native reset.
Pass `overwrite=True` to replace the built-in `command`.

## See also

- {doc}`extending-embedded` — custom command frames and embedded filesystems
- {doc}`custom-host-classes` — registering a custom host class that bundles these
- {doc}`../configuration/lab/host-fields` — the `term` / `transfer` lab-data fields
- {doc}`../configuration/host-sources` — the `creds` field reference and login-proxy ownership
  consequences
- {doc}`creds-backends` — a creds store of your own
- {doc}`../cli/schema/editors` — `otto schema export` for editor autocompletion
