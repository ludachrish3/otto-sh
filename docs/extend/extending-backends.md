# Extending otto with custom connection and transfer backends

*Reference.*

Add your own file-transfer protocol, connection backend, login proxy, session
setup hook or power controller, and test it with otto's conformance helpers.
For new embedded shells, filesystems and loaders, see {doc}`extending-embedded`.

otto reaches a host through a few small, swappable pieces. Each one is chosen
by a name in lab data, and each name comes from a **registry**: a table that
maps names to implementations. otto fills those tables with its built-ins, and
your project adds to them from Python code that runs at startup.

## What you can plug in

This page covers the backends that sit on a host:

| Backend | What it does | Register it with | Selected by |
| ------- | ------------ | ---------------- | ----------- |
| File transfer | Moves files to and from a host | {func}`~otto.host.transfer.register_transfer_backend` | `transfer` on a host entry |
| Connection (term) | Opens the interactive shell transport | {func}`~otto.host.connections.register_term_backend` | `term` on a host entry |
| Login proxy | Becomes a user that cannot log in directly | {func}`~otto.host.login_proxy.register_login_proxy` | `proxy` on a `creds` entry |
| Session setup | Prepares every new shell session | {func}`~otto.host.session_setup.register_session_setup` | `session_setup` on a host entry |
| Power controller | Powers a host on and off | {func}`~otto.host.register_power_controller` | `power_control` on a host entry |

The other backends otto reads through have pages of their own:

- {doc}`lab-source-backends`: read hosts and labs from a CMDB or an API.
- {doc}`inventory-backends`: read machine facts (addresses, interfaces,
  versions) from an asset database.
- {doc}`creds-backends`: read logins and passwords from a vault.
- {doc}`reservation-backends`: read who holds which lab from your team's
  scheduler.
- {doc}`product-providers`: compute a host's products and dev tools in Python.

For the lab-data fields that select a backend (`term`, `transfer`), see
{doc}`../configuration/lab/host-fields`; for host classes that carry these
choices as defaults, see {doc}`custom-host-classes`.

## Where registration code lives

Every registration runs from an **init module**: a Python module your project
lists under `init` in `.otto/settings.toml`. otto imports each init module at
startup, before it reads any lab data, so a name you register is valid in lab
data from the first command. Put the module in one of your `libs`
directories, which otto adds to the import path:

```toml
# .otto/settings.toml
name = "bench"
version = "0.1.0"
libs = ["libs"]
init = ["bench_backends"]   # libs/bench_backends.py
```

```python
# libs/bench_backends.py
from otto.host import register_transfer_backend

from bench_xmodem import XmodemTransfer

register_transfer_backend("xmodem", XmodemTransfer)
```

A name registered by any project is available to every project loaded in the
same run.

## Registration errors and replacing a built-in

All of otto's registries share one engine
({class}`~otto.registry.Registry` and {class}`~otto.registry.BackendRegistry`),
so they fail the same way.

**An unknown name** lists every registered name for that seam and, when the
name is close to a real one, suggests it:

```text
TransferConstructionError: transfer backend 'sftpp' (not registered): lookup failed: Unknown transfer backend 'sftpp'. Did you mean 'sftp'? Registered: console, ftp, nc, scp, sftp, shell, tftp. Custom entries can be added via otto.host.transfer.register_transfer_backend().
```

**A second registration of the same name** fails by default and names both
modules. It raises {class}`~otto.registry.DuplicateRegistration`, a
`ValueError`:

```text
DuplicateRegistration: transfer backend 'scp' is already registered by 'otto.host.transfer.registry'; second registration from 'bench_backends'. Pass overwrite=True to replace it deliberately.
```

**To replace a built-in on purpose**, for example to swap otto's `scp` for a
hardened variant, pass `overwrite=True`:

```python
from otto.host import register_transfer_backend

register_transfer_backend("scp", HardenedScp, overwrite=True)
```

A few built-ins instead *yield* their name: registering that name replaces
the built-in without `overwrite=True`, and otto logs one warning naming both
modules. otto's own backend of that name is then unavailable for the rest of
the process. CLI top-level commands follow the same duplicate rule; see
[Collisions](extending-cli-reference.md#collisions).

(configured-backends)=
## Configured backends: one wrapper shape

Some backends take options from a settings table: lab sources
({doc}`lab-source-backends`), inventories ({doc}`inventory-backends`), creds
stores ({doc}`creds-backends`), reservation backends
({doc}`reservation-backends`) and power controllers
({ref}`power-controllers`). These are **configured backends**, and every one
registers with the same shape:

```python
register_<seam>(name, *, config, factory, overwrite=False)
```

An inventory backend also takes `snapshot_cache=`.

`config`
: The model that parses one declaration's options: a pydantic model, or any
  class with a `model_validate(raw, context=...)` classmethod and a
  `model_dump(mode="json")` method. otto calls
  `config.model_validate(options, context={"env": env})` once per
  declaration. `env` is the seam's environment: a
  {class}`~otto.labs.LabSourceEnv`, {class}`~otto.inventory.InventoryEnv`,
  {class}`~otto.creds.CredsEnv`, {class}`~otto.reservations.ReservationEnv`
  or {class}`~otto.host.PowerEnv`. A validator reads `info.context["env"]`,
  for example to anchor a relative path.

`factory`
: A callable that receives one {class}`~otto.registry.Configured` and returns
  the backend. Its `config` attribute is the parsed configuration and its
  `env` attribute is the seam's environment.

Either may be a {class}`~otto.registry.Ref`, such as
`Ref(target="bench_backends.cmdb:CmdbConfig")`. otto imports a `Ref` the first
time it needs it, so registering costs no import.

Three rules apply to every config model:

- **Never quote the value in an error.** A validator's message is shown to
  users as written. Name the field and the rule (`"must name the inventory
  file"`), never the value (`f"bad path {value}"`), because the value may be a
  token.
- **The parsed configuration must be deep-copyable.** otto hands the factory
  a fresh copy at every build, so a factory that changes its configuration
  cannot affect the next build.
- **An optional `prepared_facts()` method** lets a model tell otto more about
  the declaration after parsing. A lab source uses it to say which files it
  reads; see {doc}`lab-source-backends`.

otto handles a declaration in two stages, after every project's init modules
have run: it **prepares** the declaration (parses its options, once), then
**builds** it (calls the factory). A failure in either stage raises the
seam's construction error, a `ValueError` below the seam's own error class.
The message names the stage (`lookup`, `resolution`, `parse`,
`stale preparation`, `construction` or `result`), the backend, the module
that registered it and the file that declared it. A parse failure names the
field and the reason, never the rejected value.

## File-transfer backends

A **transfer backend** moves files between the machine running otto and a
host. otto ships these:

| Name | Host families | Logs in itself | Notes |
| ---- | ------------- | -------------- | ----- |
| `scp` | `unix` | no | Rides the host's SSH connection |
| `sftp` | `unix` | no | Rides the host's SSH connection |
| `ftp` | `unix` | yes | Opens its own control channel and logs in |
| `nc` | `unix` | no | Netcat over a port the host opens |
| `shell` | `unix` | no | Chunked base64 or uuencode over plain commands |
| `console` | `embedded` | no | Over the embedded shell's console |
| `tftp` | `embedded` | no | Reserved name; not a working backend |

`tftp` is registered and valid for embedded hosts, so it validates cleanly in
lab data, but its transfer body raises `NotImplementedError`.

### When you need one

Write a transfer backend when a device moves files over a protocol otto does
not ship: XMODEM over a serial line, a vendor's upload API, an object store
the device mounts. To change how a built-in protocol behaves on one host
(block size, port, concurrency), set its options instead
({doc}`../configuration/host-options`).

### The class you implement

A transfer backend subclasses {class}`~otto.host.transfer.BaseFileTransfer`.
It makes four class-level declarations, overrides one classmethod, and
implements two hooks:

| Member | Required | What it says |
| ------ | -------- | ------------ |
| `host_families` | yes | The host families the backend serves: a non-empty `frozenset` drawn from `{"unix", "embedded"}`. |
| `progress_granularity` | yes | A {class}`~otto.host.transfer.ProgressGranularity`: the most bytes a progress event may advance, per direction. |
| `authenticates` | inherited `False` | Whether the backend performs its own login with a cred. |
| `supports_mode` | inherited `False` | Whether the backend can set permission bits on uploaded files. |
| `create(ctx)` | yes | Classmethod that builds the backend from a {class}`~otto.host.transfer.TransferContext`. |
| `run_put(...)` | yes | Uploads files. Called only by `put_files`. |
| `run_get(...)` | yes | Downloads files. Called only by `get_files`. |
| `apply_mode(...)` | when `supports_mode` is `True` | Applies a permission mode to the files that landed. |

{func}`~otto.host.transfer.register_transfer_backend` refuses a class whose
`host_families` is empty, whose `progress_granularity` is missing, or whose
`authenticates` is not a `bool`. It copies the three declarations into the
entry's {class}`~otto.host.transfer.TransferMetadata`, so otto can read them
without building the backend.

#### `host_families`: which hosts may select it

`host_families` is not advisory. Before otto constructs a host, it checks
every entry in the host's `valid_transfers`: the name must be registered, and
the host's family must be in the backend's `host_families`. A misapplied
selector, such as `console` on a unix host, fails at lab load with an error
naming the families the backend serves, rather than at transfer time. An
empty set could never validate on any host, so registration refuses it.

#### `progress_granularity`: what it promises the progress bar

`progress_granularity` states, per direction, the most that `bytes_done` may
advance between two consecutive progress events. A backend that reads its
source in 8 KiB blocks and reports once per block declares:

```python
from otto.host.transfer import ProgressGranularity

progress_granularity = ProgressGranularity(put=8192, get=8192)
```

A direction that emits exactly **one** event, at completion, declares that
arm `None` and must explain why in `note`. The note is shown beside the
promise on {doc}`../cli/host/families`, so write it for a user reading that
page:

```python
from otto.host.transfer import ProgressGranularity

progress_granularity = ProgressGranularity(
    put=512,
    get=None,
    note="The device sends a whole file in one reply, so a get reports once, at the end.",
)
```

`ProgressGranularity` refuses a `None` arm with an empty note and a stride
that is not a positive byte count, so a bad declaration cannot be built.

A backend whose stride is set per instance declares its default on the class
and overrides
{meth}`~otto.host.transfer.BaseFileTransfer.effective_progress_granularity`
to answer the configured value. `scp` does this: it reads the `block_size` its
options hand to the SSH library, including one set through `extra`, which is
applied last and wins. Such a backend reads the instance wherever the promise
must hold for a live host, because the class attribute is only the default. A
backend with a fixed stride reads its own class attribute freely: `sftp`
passes `self.progress_granularity.put` and `.get` to the SSH library as its
block size.

#### `authenticates`: whether it logs in with a cred

Set `authenticates = True` only when the backend performs its **own** login.
`ftp` does; `scp`, `sftp`, `nc`, `shell` and `console` ride a connection's
session and inherit its identity, so they keep the inherited `False`. The
declaration has one consumer: a cred's `protocols` scope ({ref}`cred-protocols`)
may only name an authenticating backend.

#### `supports_mode` and `apply_mode`: permission bits

`put_files` reads `supports_mode` before any byte moves and refuses a `mode`
the backend could never honour. A backend that declares `True` overrides
{meth}`~otto.host.transfer.BaseFileTransfer.apply_mode`:

```python
from pathlib import Path

from otto.result import Result


async def apply_mode(self, dest_paths: list[Path], *, mode: int) -> Result: ...
```

`put_files` calls it once, after the transfer, and only when the caller gave
a mode:

- `dest_paths` holds the destination paths of the files that landed, never a
  file that failed or was skipped. otto skips the call when no file landed.
- `mode` is already parsed to an `int`.
- Apply it in one batched operation:
  {func}`~otto.host.transfer.chmod_command` builds one `chmod` for the whole
  list. Run it through the `exec_cmd` your `create` captured from the
  context.
- Return a `Result`. On failure, otto turns every landed file's entry into an
  error that keeps `value=dest_path`, because its bytes did land.

The unix backends share one implementation, a single `chmod` over the host's
shell. The embedded backends leave `supports_mode` at `False`, because a
Zephyr filesystem has no permission bits. The base `apply_mode` raises, so a
backend that declares `True` without overriding it fails every put given a
mode.

#### `create(ctx)`: how otto builds it

otto never calls your constructor directly. The host assembles a frozen
{class}`~otto.host.transfer.TransferContext` that carries everything any
backend in its family could need, and
{func}`~otto.host.transfer.build_transfer_backend` passes it to your
`create` classmethod. Read only the fields you need:

| Field | Family | Meaning |
| ----- | ------ | ------- |
| `transfer` | any | The selected backend name. |
| `host_name` | any | The host's display name. |
| `max_filename_len` | any | The host's longest file name; 255 unless the host declares one. |
| `exec_cmd` | any | A coroutine function that runs a command on the host and returns its result. |
| `spawn_cmd` | unix | Awaited with a command, starts it as `exec_cmd` would and returns its task once the command has been typed, so you can time a long-running remote command from that moment. `None` where the host offers none, including a host whose class overrides `exec`. |
| `connections` | unix | The host's {class}`~otto.host.ConnectionManager`. |
| `nc_options`, `scp_options`, `sftp_options` | unix | The host's option tables for those protocols, or `None`. |
| `get_local_ip` | unix | Returns the local address otto uses to reach the host. |
| `userland` | unix | The host's shared capability resolver; its answers are readable only after `await ctx.userland.resolve()`. |
| `exec_line_room` | unix | Takes a command and answers how many characters a quote-free payload inserted into its line may add on this host (`None` when nothing bounds it). Only a backend that puts its payload inside the command line needs it. |
| `filesystem` | embedded | The host's embedded filesystem. |

otto validates the selector before construction, so a backend never sees a
context missing the fields its family supplies. The registered name is the
only way to select a backend: every host builds its transfer backend through
`build_transfer_backend(name=transfer, ctx=ctx)`, so a replacement registered
over a built-in name with `overwrite=True` reaches every host that selects
that name, a test double included.

A failed build raises {class}`~otto.host.transfer.TransferConstructionError`,
a `ValueError`, with the cause chained. Its message names the backend, the
module that registered it, and the stage:

- `lookup`: the name is not registered. Registered names and a near miss are
  listed.
- `resolution`: the class failed to import, or a built-in's class disagrees
  with the declarations stated for it.
- `construction`: `create` raised.
- `result`: `create` returned something that is not a `BaseFileTransfer`.

#### `run_put` and `run_get`: the transfer itself

Both hooks take the same arguments and return the same shape:

```python
async def run_put(
    self, src_files, dest_dir, *, progress_factory, concurrent
) -> dict[Path, Result]: ...
```

- **Return one entry per source file**, keyed by the source path exactly as
  passed (never resolved). A success carries `value=dest_path`; a failure
  carries a per-file `msg`.
- **Attempt every file**, whatever its siblings do. Hand a per-file coroutine
  to {meth}`~otto.host.transfer.BaseFileTransfer.dispatch_per_file` rather
  than writing the loop yourself. It honours `concurrent` and the instance's
  `concurrency_limit`, and turns an exception from one file into that file's
  error entry while the others keep moving.
- **Report progress.** For each file, call `progress_factory()` once (when it
  is not `None`) to get a handler, and call that handler as bytes complete, in
  steps no larger than your declared granularity, ending with
  `bytes_done == bytes_total`.

`concurrency_limit` defaults to 1. Override it only if the protocol can carry
more than one file at once. The rules `concurrent` follows are documented
once, in {ref}`concurrent-transfers`.

Callers never see the hooks. `put_files` and `get_files` (and the host's
`put` and `get`) fold the mapping into one aggregate `Result` with
{func}`~otto.host.transfer.aggregate_transfer`; its `value` is the per-file
mapping.

### Example: an XMODEM backend

This backend serves both host families, reports one progress event per
128-byte XMODEM block, logs in to nothing and sets no permission bits, so it
keeps the inherited `authenticates = False` and `supports_mode = False`:

```python
# libs/bench_xmodem.py, imported from an init module
from pathlib import Path

from otto import Status
from otto.host import register_transfer_backend
from otto.host.transfer import BaseFileTransfer, ProgressGranularity, TransferContext
from otto.result import Result


class XmodemTransfer(BaseFileTransfer):
    host_families = frozenset({"unix", "embedded"})
    # XMODEM moves 128-byte data blocks; this backend reports one event per block.
    progress_granularity = ProgressGranularity(put=128, get=128)
    # authenticates and supports_mode keep BaseFileTransfer's defaults (False, False).

    @classmethod
    def create(cls, ctx: TransferContext) -> "XmodemTransfer":
        return cls(name=ctx.host_name, max_filename_len=ctx.max_filename_len)

    async def run_put(self, src_files, dest_dir, *, progress_factory, concurrent):
        async def _put_one(src: Path) -> Result:
            progress = progress_factory() if progress_factory is not None else None
            ...  # send src over XMODEM; call `progress` as blocks are acknowledged
            return Result(status=Status.Success, value=dest_dir / src.name)

        return await self.dispatch_per_file(src_files, transfer_one=_put_one, concurrent=concurrent)

    async def run_get(self, src_files, dest_dir, *, progress_factory, concurrent):
        async def _get_one(src: Path) -> Result:
            progress = progress_factory() if progress_factory is not None else None
            ...  # receive src over XMODEM; call `progress` as blocks arrive
            return Result(status=Status.Success, value=dest_dir / src.name)

        return await self.dispatch_per_file(src_files, transfer_one=_get_one, concurrent=concurrent)


register_transfer_backend("xmodem", XmodemTransfer)
```

XMODEM carries one file at a time, so the class keeps the default
`concurrency_limit` of 1.

### Select it in lab data

A host selects the backend with `"transfer": "xmodem"` on its entry, inside
the element that holds it:

```json
{
  "name": "mote", "labs": ["embedded"],
  "hosts": [{ "ip": "192.0.2.7", "os_type": "embedded", "transfer": "xmodem" }]
}
```

The selector validator and `otto schema export` both read the live registry
after init modules load, so the new name is accepted in lab data, offered in
shell completion and included in the generated JSON Schema with nothing else
to wire up ({doc}`../cli/schema/editors`).

From Python, callers see the aggregate result:

```python
from pathlib import Path

result = await host.put(src_files=[Path("a.bin"), Path("b.bin")], dest_dir=Path("/tmp"))
assert result.is_ok
assert result.value[Path("a.bin")].value == Path("/tmp/a.bin")
```

### Test it

{func}`~otto.testing.assert_transfer_backend_conforms` checks the class
against the whole contract and raises once, listing every violation:

```python
from otto.testing import assert_transfer_backend_conforms

from bench_xmodem import XmodemTransfer


def test_xmodem_conforms():
    assert_transfer_backend_conforms(XmodemTransfer)
```

It checks:

- the three declarations registration demands (`host_families`,
  `progress_granularity` and `authenticates`);
- an `async` `apply_mode` override when `supports_mode` is `True`;
- an overriding `create` classmethod;
- nothing left abstract, so the class can be instantiated;
- that `put_files`, `get_files`, `run_put` and `run_get` accept every keyword
  `BaseFileTransfer` itself names. The keywords are read off the base class,
  so a keyword otto adds there is asked of your backend too.

The helper is structural: it needs no host. To exercise the transfer path
itself, instantiate the class and call `put_files` with
`show_progress=False`:

```python
import asyncio

from bench_xmodem import XmodemTransfer


def test_xmodem_reports_every_file(tmp_path):
    src = [tmp_path / "a.bin", tmp_path / "b.bin"]
    for f in src:
        f.write_bytes(b"x")
    result = asyncio.run(
        XmodemTransfer(name="mote").put_files(
            src_files=src, dest_dir=tmp_path / "remote", show_progress=False
        )
    )
    assert set(result.value) == set(src)
```

## Connection (term) backends

A **term backend** opens the interactive shell transport a host runs commands
over. The built-ins all use one class,
{class}`~otto.host.ConnectionManager`, registered under three names:

| Name | Host families | Logs in itself | Dials the host's own address |
| ---- | ------------- | -------------- | ---------------------------- |
| `ssh` | `unix` | yes | yes |
| `telnet` | `unix`, `embedded` | yes | yes |
| `console` | `unix`, `embedded` | yes | no: it dials a console server ({ref}`console-term`) |

### When you need one

Replace a term backend when every host that selects a transport must be
built differently: a hardened SSH setup, a test double that records every
connection, a site-specific wrapper around the console server. To change
options for one host, set its connection options instead
({doc}`connection-options`).

### Register it

Because the built-ins share one class, a term backend states its
declarations as keywords on
{func}`~otto.host.connections.register_term_backend` rather than as class
attributes:

```python
register_term_backend(name, cls, *, host_families, authenticates, dials_host=True, overwrite=False)
```

`cls`
: A {class}`~otto.host.ConnectionManager` subclass, or a
  {class}`~otto.registry.Ref` such as `Ref(target="bench_terms:AuditedSsh")`,
  imported the first time a host builds the term.

`host_families`
: Required. The non-empty set of families the term serves. otto checks every
  entry in a host's `valid_terms` against it at lab load, as it does for
  transfer backends: `ssh` on an embedded host fails there, not at connect
  time.

`authenticates`
: Required. Whether the term logs in with a cred, which decides whether a
  cred may be scoped to it ({ref}`cred-protocols`). A non-`bool` is refused.

`dials_host`
: Whether the term is reached at the host's own address. Leave it `True` for
  a term that listens on a port of the host. Pass `False` for a term reached
  through another address, as `console` is, so otto's port survey of the host
  never dials a port the host does not answer on.

Omitting `host_families` or `authenticates` raises `TypeError`.

### The construction contract

Like a transfer backend, a term backend is built through a classmethod:
{func}`~otto.host.connections.build_term_backend` calls `cls.create(ctx)`
with a frozen {class}`~otto.host.connections.TermContext`. Its fields are
`ip`, `creds`, `term`, `name`, `hop`, `host_id`, and the option tables
`ssh_options`, `telnet_options`, `sftp_options`, `ftp_options` and
`console_options`, plus `console_endpoint`, which resolves where the
`console` term dials on the first dial. An embedded host leaves the SSH, SFTP
and FTP options `None`, forces `login=False` on its telnet and console
options, and forces `single_client_console=True` on telnet.

`TermContext` does not carry a user. A backend that needs the session
identity asks the manager it builds: `manager.login_target_for(protocol=ctx.term)`.

A failed build raises {class}`~otto.host.connections.TermConstructionError`
(a `ValueError`) with the same stages as a transfer backend: `lookup`,
`resolution`, `construction` (`create` raised) or `result` (`create` returned
something that is not a `ConnectionManager`).

### Example: wrap the built-in `ssh`

This backend keeps otto's SSH behaviour and logs every host it is built for.
It replaces the built-in `ssh` name, so every host that selects `ssh` uses it:

```python
# libs/bench_terms.py, imported from an init module
import logging

from otto.host import ConnectionManager, TermContext, register_term_backend

log = logging.getLogger(__name__)


class AuditedSsh(ConnectionManager):
    @classmethod
    def create(cls, ctx: TermContext) -> "AuditedSsh":
        log.info("opening ssh to %s (%s)", ctx.host_id, ctx.ip)
        return super().create(ctx)


register_term_backend(
    "ssh", AuditedSsh, host_families=frozenset({"unix"}), authenticates=True, overwrite=True
)
```

A term registered under a new name is selected the same way as a transfer
backend, with `"term": "<name>"` on the host entry.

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

## Login proxies

Some accounts cannot be reached by logging in directly. The classic case is
a service user with no login shell. A `creds` entry for such an account names
a **login proxy**: an async function that drives whatever steps *become* that
user (`su`, `sudo -u`, entering a container) after otto has logged in as a
different account that can log in directly.

Register a proxy from an init module with
{func}`~otto.host.login_proxy.register_login_proxy`. Its registry behaves
like the others: registration runs before lab data loads, a duplicate name
fails unless you pass `overwrite=True`, and an unknown name lists the
registered proxies.

### The callable contract

```python
async def proxy(io: ProxyIO, ctx: ProxyContext) -> None: ...
```

{class}`~otto.host.login_proxy.ProxyIO` is the minimal handle a proxy
drives: `send` and `expect`. The raw session used while a session opens, the
`login --user` bridge and the `switch_user` and `as_user` path all satisfy
it, so one proxy function runs unchanged over all three.

{class}`~otto.host.login_proxy.ProxyContext` carries:

- `target`: the {class}`~otto.host.login_proxy.Cred` being become, with its
  `login`, `password` and `params`;
- `via`: the cred currently in control;
- `host_id`: for error messages.

It does **not** carry the host: calling `run()` on the session that is still
being opened would deadlock. Host-specific data rides in `target.params`; a
proxy that needs more of its host reads it
{ref}`the way a session-setup hook does <session-setup-host-attributes>`.

### How the built-in `su` proxy works

The built-in `"su"` proxy is the default for any cred with no `proxy` field,
and it is registered like any other:

```python
async def _su_proxy(io: ProxyIO, ctx: ProxyContext) -> None:
    login = ctx.target.login
    dash = " -" if bool(ctx.target.params.get("login_shell", True)) else ""
    cmd = f"su{dash}" if not login else f"su{dash} {shlex.quote(login)}"
    await io.send(cmd + "\n")


register_login_proxy("su", _su_proxy, prompt=r"[Pp]assword:")
```

It sends the switch line and stops. It never waits for a password prompt and
never sends a password: it declares the prompt its mechanism can raise with
`prompt=`, and otto answers it.

- Every hop ends with a shell resync that settles, then probes until the new
  shell answers. On a hop otto expects to be challenged, the settle watches
  for the declared prompt, and every later probe can still recognise one.
- otto sends a password only when one is wanted, and exactly once when it
  is. A cred with no password gets an error naming the account that asked.
- otto expects a challenge on every hop whose via account is not `root`, for
  every proxy that declares `prompt=`. A cred's `expect_prompt` param
  overrides that prediction either way (see `params` in
  {doc}`../configuration/host-sources`).
- The probe reads back `id -un` as well as `$?`, so the resync also proves
  who answered. A rejected password, after which `su` exits back to the
  calling shell, becomes a clear error instead of a session that runs as the
  wrong user.

`su` sends the login-shell form, `su - <login>`: the new shell reads the
target's own profile, starts in the target's home directory rather than the
caller's working directory, and resets the environment. A cred that needs
the inheriting form sets `"params": {"login_shell": false}`, so you rarely
need a custom proxy just to drop the dash.

:::{warning}
Declare `prompt=` only if your proxy does **not** answer the prompt itself.
If it does both, otto finds the prompt already gone, and the password it
sends next is read by the new shell as a command, landing in shell history
and in `ps`. A proxy that handles its own credentials omits `prompt=`.
:::

A proxy that sends a password itself follows the same password hygiene otto
does. `ctx.target.password` and `ctx.via.password` are pydantic `SecretStr`
values, so a traceback shows only a mask. Send one as it is, with
`log=LogMode.NEVER`; `io.send` writes a `SecretStr` as its value and a
newline, unwrapping it only inside the transport's own write:

```python
from otto.logger import LogMode

await io.send(ctx.target.password, log=LogMode.NEVER)
```

Never wrap a formatted string (`SecretStr(f"{pw}\n")`): formatting a
`SecretStr` gives its mask.

### Example: enter a container

Register your own proxy the same way. The optional `undo=` reverses the
steps when an `as_user` block ends; the default sends a bare `exit`, which is
correct for any `su`- or `sudo`-style nested shell:

```python
# libs/bench_proxies.py, imported from an init module
from otto.host.login_proxy import ProxyContext, ProxyIO, register_login_proxy


async def enter_container(io: ProxyIO, ctx: ProxyContext) -> None:
    container = ctx.target.params["container"]
    await io.send(f"docker exec -it {container} sh\n")


register_login_proxy("docker-shell", enter_container)
```

A runnable version of this pattern ships as `otto.examples.login_proxy`
(`src/otto/examples/login_proxy.py`): construction, registration, and
{func}`~otto.host.login_proxy.resolve_chain` resolving the direct-login
cred a proxied one becomes.

### Select a proxy from `creds`

A cred entry's `proxy` field names the registered proxy. Its `via` field
names another entry in the same host's `creds` list to log in as first; omit
it to use the first entry that can log in directly:

```json
"creds": [
    {"login": "admin", "password": "hunter2"},
    {"login": "appuser", "proxy": "docker-shell", "via": "admin",
     "params": {"container": "app1"}}
]
```

otto validates `proxy` names against the registry at lab load, the same way
it validates `term` and `transfer`, so a mistyped proxy fails at load and
lists the registered proxies. See {doc}`../configuration/host-sources` for
the full `creds` reference, including which transfer paths land files owned
by the via user and which by the target user.

## Session setup hooks

A **session setup** hook is async code otto runs once on every shell session
it opens, after the readiness handshake and after every login-proxy hop, with
a real {class}`~otto.host.HostSession` in hand. Use it for whatever a host
needs before its shell is fit to use: exporting variables, provisioning
through an {class}`~otto.AppShell`, or moving from the shell otto lands in to
the application the host's `command_frame` describes.

Register a hook from an init module with
{func}`~otto.host.session_setup.register_session_setup` (also exported as
`otto.register_session_setup`).

### The callable contract

```python
async def setup(session: HostSession, ctx: SetupContext) -> None: ...
```

`session` is a real session: `run()` returns results with exit codes through
the session's current frame, `send` and `expect` are raw, and an
{class}`~otto.AppShell` built on it works.

{class}`~otto.SetupContext` carries:

| Field | Meaning |
| ----- | ------- |
| `host_id` | The host's otto ID. |
| `host_name` | The host's display name. |
| `user` | The identity the session is in. Leave it alone: becoming someone else is a login proxy's job. |
| `params` | The other keys of the `session_setup` table. |
| `kind` | `"default"`, `"named"`, `"exec_pool"` or `"bridge"`. Do one-time work on `"default"` only. |

The hook does **not** receive the host. A call back into the host would wait
for the very session being opened, and otto refuses it by name
({ref}`session-setup-reentry`). A hook that leaves a session opened for a
user (an `"exec_pool"` or `as_user=` session) as someone else is refused the
same way; switch inside `session.as_user(...)` instead.

(session-setup-host-attributes)=
A hook that needs its host's attributes, such as its lab metadata, looks the
host up by ID in the whole lab:
`otto.context.get_context().unscoped.lab.hosts[ctx.host_id]`. Do not use
`get_host`: the hook also runs for a hop, and a hop may be outside the run's
scope ({ref}`project-scope-hosts`). Read attributes only, and never call the
host's session methods (`run`, `exec`, `send`) from a hook.

### Example: provision an application

```python
# libs/bench_setup.py, imported from an init module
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

A runnable version, with registration, the name-or-table forms and the
did-you-mean error, ships as `otto.examples.session_setup`.

### Select a hook from lab data

Name the hook on the host entry, either bare or as a table whose other keys
become `ctx.params`:

```json
{ "ip": "192.0.2.10", "session_setup": "provision-app" }
```

```json
{ "ip": "192.0.2.10", "session_setup": {"type": "provision-app", "env": "staging"} }
```

Set `"landing_frame"` beside it when the shell otto lands in differs from the
host's `command_frame`. otto validates both at lab load; see
{ref}`per-host-session-setup`.

### Landing and target frames, and `enter_frame()`

Until the hook returns, the session's frame is the **landing** frame
(`landing_frame`, which defaults to `command_frame`). A hook that moves the
console into a different application uses `send` and `expect` for that
stretch, then either:

- calls `await session.enter_frame()` to switch to the `command_frame` now,
  which is useful to check the application in its own dialect before
  returning (it takes a `timeout=` for a slow start); or
- returns.

Either way, otto runs frame entry once more after the hook. That repeat is
the target frame's own handshake with fresh markers, and it turns "the hook
returned" into "the shell answers". A hook that returns somewhere that cannot
answer the frame fails there, with the host and hook named.

In a `"raw"` landing there is no landing dialect: `run()` raises
{class}`~otto.host.RawLandingError` until `enter_frame()`, and the hook works
with `send` and `expect` alone. On a `console` host with
`console_options.login: false`, the hook logs in with
`await session.console_login()` once the line is at `login:`
({ref}`console-term`). A cancelled `expect()` is fatal in a raw landing,
because a raw frame has no recovery probe: the session is marked dead and the
open fails. Give the hook's `expect` calls generous timeouts.

In a **framed** landing, calling `run()` after navigating away without
entering the frame fails slowly: the framed command waits out its timeout,
recovery fails, and the open fails as {class}`~otto.host.SessionSetupError`.

### What a hook changes about a host

- A hooked unix host, like one whose login is proxied, has no session without
  a terminal: the hook is written for a terminal. Every `exec` there, otto's
  own commands included, takes a pooled session with a terminal, and
  `terminal=False` is refused ({ref}`terminal-switch`).
- `close()` on the session refuses while the session is being opened.
- On the `login` bridge, the hook runs before input and output start to flow.
  otto restores the landing frame's echo before the hook, so a hook that
  leaves the landing shell does not strand the terminal with echo off, and
  runs the target frame's `restore_interactive()` after frame entry.
  Login-proxy hops are replayed over that framed session, so each hop line is
  written to the session log; on a host without a hook, the plain `--user`
  replay logs nothing.
- For frame authors: `CommandFrame.restore_interactive()` returns the line
  that undoes what your handshake did to a terminal (`None` if nothing). On a
  console, whose line outlives the session, a frame can also save the
  settings it found (`save_terminal(m)`) and put exactly those back
  (`restore_terminal(saved)`). The defaults save nothing and restore with
  `restore_interactive()`. Where the console's shell also outlives the
  session, a frame can offer a work shell that the session runs in and leaves
  at close (`work_shell(prefix=)`, {ref}`frame-work-shell`).

### Share a landing across a fleet

`landing_frame` names any registered frame, so a landing otto does not ship,
such as a bootloader or a vendor's maintenance shell, is a
{class}`~otto.host.CommandFrame` subclass registered with
{func}`~otto.host.register_command_frame`, exactly like a target frame
({doc}`extending-embedded` walks through the methods). Give it a real
handshake when the landing answers one (U-Boot has a prompt and an `echo`),
and a hook can `run()` bootloader commands framed before it sends `boot` and
waits for the kernel's login. Subclass {class}`~otto.host.RawFrame` only to
keep raw behaviour under a name of your own: every `RawFrame` is raw to the
session, `run()` included.

When many hosts share the same landing and the same steps, bundle both in an
OS profile with {func}`~otto.host.register_os_profile`, and let each host
select the bundle with one key:

```python
from otto.host import register_os_profile

register_os_profile(
    "uboot-linux",
    base="unix",
    defaults={
        "landing_frame": "uboot",
        "session_setup": {"type": "uboot-to-linux", "kernel": "zImage"},
    },
)
```

A host entry then says `"os_type": "uboot-linux"` and inherits both fields.
A host that sets either key itself wins over the profile, field by field.

(power-controllers)=
## Power controllers

A **power controller** powers a host on and off from somewhere the host can
be reached: a hypervisor, a PDU, a BMC. The built-in `command` controller
runs configured shell commands on a controller host
({doc}`../cli/host/capabilities/power`).

### When you need one

Write a controller when your power hardware has an API otto cannot drive
with shell commands, or when talking to it directly is simpler than running
a command on another host.

### The interface

A controller subclasses {class}`~otto.host.PowerController`. The host to act
on is passed to every call, so a controller holds only its configuration:

| Method | Required | Default |
| ------ | -------- | ------- |
| `async on(host) -> Result` | yes | |
| `async off(host) -> Result` | yes | |
| `async status(host) -> PowerState \| None` | no | Returns `None`: the controller cannot report state, so the host cannot toggle. |
| `async cycle(host) -> Result` | no | Runs `off`, then `on`. Override it with a native reset. |

### Register it

A power controller is a configured backend ({ref}`configured-backends`): a
config model parses the host's `power_control` table (every key except
`type`), and a factory builds the controller from it. Register both with
{func}`~otto.host.register_power_controller` from an init module:

```python
# libs/bench_power.py, imported from an init module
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

The config model parses a host's table when otto validates the host; the
factory runs only when otto builds the controller. Both receive a
{class}`~otto.host.PowerEnv` whose `host_id` names that host (the factory
as `c.env`). {ref}`lab-power-control` says when each runs and how a failure
is reported. Pass `overwrite=True` to replace the built-in `command`
controller.

## See also

- {doc}`extending-embedded`: custom command frames and embedded filesystems.
- {doc}`custom-host-classes`: a host class that bundles these choices.
- {doc}`../configuration/lab/host-fields`: the `term` and `transfer` fields.
- {doc}`../configuration/host-sources`: the `creds` reference and login-proxy
  ownership.
- {doc}`../cli/schema/editors`: `otto schema export` for editor completion.
