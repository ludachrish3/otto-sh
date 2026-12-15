# The dry-run contract

*Reference.*

What `--dry-run` means to code you write: how a command or product kind opts in
to a preview, how a declined operation is reported, and why reading its output
raises. For the CLI behaviour, see {doc}`../cli/dry-run`.

## Opting in: `dry_run_preview=True`

A command whose body can say something useful without touching a device
declares it **at registration**. Here, the `mytool` group from
{doc}`extending-cli` opts in, loaded lazily from your own module:

```python
from otto.cli.registry import register_cli_command

register_cli_command(
    "mytool",
    "my_lab.mytool:mytool_app",
    help="Project-specific device utilities.",
    output_dir=False,
    dry_run_preview=True,
)
```

```{important}
`dry_run_preview` is a **registration keyword, like `output_dir`** — not a CLI
option. Nobody types it, it appears in no `--help`, and an operator cannot turn
it on for a command that did not ask for it.
```

Two seams carry it, matching the two ways otto registers things (see
{doc}`extending-cli`):

- `register_cli_command(...)` and the `@cli_command(...)` decorator, for a
  whole command group
- `@cli_exposed(dry_run_preview=True)`, for one host verb

A **leaf may opt in without its group**. `otto host` as a group keeps the safe
default, while `put`, `get` and `write-file` opt in individually. `run` does
not: its echoed command line is its announcement.

What the opt-in buys, from `otto link impair` (abridged):

```console
$ otto --lab my_lab -n link impair core --delay 50ms --loss 2
dry run core: no device was contacted — nothing was read and nothing was changed
  would: a->b on router1/eth1: tc qdisc replace dev eth1 root handle 6f74: netem delay 50ms loss 2%
  would: b->a on dut1/eth1: tc qdisc replace dev eth1 root handle 6f74: netem delay 50ms loss 2%
  not checked: what is CURRENTLY applied to the netdev. A real run merges the given
    parameters over it per-param, so any command line above is the one a CLEAN netdev
    would get and nothing else …
  not checked: which traffic each placement must keep unimpaired. On an interface otto
    depends on (its own session, or the path to a host behind this one) a real run
    builds a guarded tree instead of the command shown …
  not checked: the netdev's current SHAPE …
  not checked: live expire timers … and the post-apply verify …
```

Every preview has the same three parts:

1. **The plan** — concrete actions derived from configuration alone: the host,
   the netdev, the exact command line, wherever configuration can produce one.
2. **The pure refusals** — every check needing no device still fires, and fires
   early. A bash-less `--expire`, a local-link impair, an unparseable `--mode`:
   all rejected here, some of them *earlier* than a real run rejects them.
3. **The honest gaps** — everything that could not be checked without contact,
   named individually. `not checked:` is not boilerplate. On `link impair` it
   is the difference between "here is the command" and "here is the command,
   and otto cannot tell you it would be allowed to run it".

A preview names actions and targets; it never carries file bodies or secrets:

```console
$ otto --lab my_lab -n host dut1 write-file /etc/motd --data "hello there"
[DRY RUN] WRITE: 11 bytes -> /etc/motd
@dut1   | [DRY RUN] WRITE: 11 bytes -> /etc/motd
```

Eleven bytes, named destination, no eleven bytes. When you write a preview,
**suppress the payload, never the announcement** — a dry run with no output is
a bug. The announcement appears twice: once from the library layer, which is
what a script or a test sees, and once from the renderer, so it reaches the
console even on a host whose standing log mode is quiet.

A declined `run` or `exec` logs its `[DRY RUN]` line under the mode a live call
would log that command with: a `ShellCommand`'s own `log` when it sets one,
otherwise the call's `log`, composed with the host's standing mode as
{ref}`log-mode-knob` defines. A command marked `LogMode.NEVER` is announced
nowhere, dry or live.

Verbs with nothing to preview keep the seam default and print the ordinary
block — `ls` among them:

```console
$ otto --lab my_lab -n host dut1 ls /var/log
dry run: no command body was run and no device was contacted
  would run: otto host dut1 ls /var/log
  lab: my_lab (3 hosts); references resolve: host 'dut1'
```

`otto init` previews only with `--migrate-declared`, where it shows the files
the migration would write. A plain `otto -n init` has nothing to preview, so
it ends the way a command with no preview does: it prints the block above,
says whether `--probe` dialed (the probe runs once, before the command), and
exits 0.

See {doc}`../cli/link/index` and {doc}`../cli/tunnel/index` for what each of those
previews can and cannot tell you.

(product-kind-plan)=

## A product kind describes its plan

`otto -n run install`, `uninstall`, `cleanup`, `install-tools` and
`uninstall-tools` print each product's and dev tool's steps ({ref}`dry-run-lab-verbs`). A kind supplies them by
implementing `plan(host)` on its `Product` or `DevTool` subclass, which returns a
{class}`~otto.host.product.ProductPlan`: the `stage`, `install` and `uninstall`
lines its hooks would produce, plus `unchecked`, the facts a real run reads off
the host that the plan could not.

`plan()` is **pure**: it never contacts the host, never awaits, and reads only
configuration and what the host object already holds. The lines speak a small
vocabulary, and a new kind uses it rather than inventing one:

- `mkdir -p <dir>` for the staging directory a transfer is about to land in,
  always the line before its `PUT` on a host with a shell `mkdir`
- `PUT <file> -> <dir>` for a transfer
- `LOAD <file> as <name>` for a load whose real command carries the whole file
  (the embedded kind's `llext load_hex`)
- a command verbatim, as `host.run(cmd)` or `host.exec(cmd)` receives it
- `sudo <cmd>` for `host.run(cmd, sudo=True)`
- the same command lines the host verbs run for composite steps, such as a
  staged file's `mkdir -p` and `mv -f` into its `install_dir`
- `<login home>` (`LOGIN_HOME_PLACEHOLDER`) for a staging directory that only
  a connected host can answer, with one `unchecked` line saying so

The helpers {func}`~otto.host.product.planned_stage_dir`,
{func}`~otto.host.product.stage_lines`, {func}`~otto.host.product.mkdir_line`,
{func}`~otto.host.product.put_line`, {func}`~otto.host.product.sudo_line` and
{func}`~otto.host.product.unplanned` spell the staging directory, the
`mkdir -p` and `PUT` pair, the `sudo` lines and the not-previewed answer, so a
kind calls them instead of formatting those strings itself.

A kind that stages calls {func}`~otto.host.product.ensure_stage_dir` first, with
the directory it is about to hand `put` or `load`: it creates a missing
`stage_dir` (`mkdir -p`) on a host with a shell `mkdir`, and a creation that
fails is the hook's failure, with the host's reason. Its plan names the same
step with `stage_lines` (or `mkdir_line` before its own transfer line), so the
recorder differential below still holds.

A kind that does not describe itself inherits the base's honest answer: empty
step lists and one `unchecked` line naming its class, so a code-defined product
shows as "not previewed" rather than as a silent no-op.

(noted-step)=

A subclass of a kind class inherits the kind's `plan`. When it replaces
`stage`, `install` or `uninstall` without also overriding `plan`, the preview adds a
**noted step**: one `unchecked` line per replaced hook. The kind's lines for
that hook stay, and the note says they run only through `super()`:

```text
install: AcmeDriver.install replaces KmodProduct.install (code, not previewed); the install steps shown run only if it calls super().install(); override plan() to describe it
```

When the kind has no lines for that hook, the note names the method alone:
`install: AcmeDriver.install (code, not previewed); override plan() to describe it`.
A replaced `stage` on a shell product or shell tool also drops the staging
lines, since replaced staging usually means a different place, so its note is
the short one. A subclass that overrides `plan` is taken at its word and gets no note:
it starts from `super().plan(host)` and adds or replaces the lines for what it
changed.

The contract is the **recorder differential**. Otto holds every built-in kind to
its plan by running the real `stage`, `install` and `uninstall` against a
recording host double and checking that the recorded lines equal the plan, line
for line. A kind that changes a command without changing its plan goes red,
which is what keeps the preview from becoming a second, wrong description of
install. A project-registered kind's author runs the same check with a host
double of their own: subclass the host the kind runs on so that its `put`, `run`
and `exec` (and `load`, for a kind that loads) record each call as a line in the
vocabulary above, run the kind's hooks against it, and compare the recorded
lines with `plan(host)`.

One built-in kind is held to a weaker form. A `docker_compose` product's
install stages many files on the parent before it builds: the build
contexts, the compose files, an env launcher, and probes and a receipt
around them ({ref}`docker-compose-kind`). Its plan does not list those line
by line. It shows the build commands and the `up` command for install, and
the `down` through the staged files for uninstall, and its `unchecked` lines
name the staging it leaves out. Its check is that the plan's lines appear, in
order, among the commands a real install and then uninstall record. The
`down` the plan shows is the one teardown runs after an install. When the
staged files are gone, teardown falls back to a `down` by the compose
project's label instead, which the plan names as an `unchecked` line.

## The library contract, for test and script authors

Everything above is about the CLI. If you write tests, instructions or
scripts, you call `host.run(...)` directly and the seam is not above you — this
section is the one that matters.

Under a dry run, `host.run` / `exec` / `put` / `get` still return a result
object rather than raising at the call site, and that object is built so that
it cannot be mistaken for a measurement.

### `Status.NotRun`, and `is_ok` is `False`

```python
result = (await host.run("uname -a")).only

result.status  # Status.NotRun
result.status.is_ok  # False
result.is_ok  # False
result.retcode  # -1   (otto's "never ran" sentinel)
result.exit_code  # 255  (ssh's "never connected")
```

`Status.NotRun` is not `Status.Skipped`: `Skipped.is_ok` is `True`, for
genuine skips such as a skipped test step or a folded transfer. `NotRun` means
one thing only: *a dry run declined this*.

`is_ok=False` is what a caller branching on the result acts on, and what the
CLI renderer keys on to announce a decline rather than parse one. It is worth
being precise about what it does **not** do:

```{important}
A hardened **return value** protects callers that **branch on it**. Only an
**early return** protects **actions below it**.
```

A caller that never looks at the status — one that discards the result and
carries on to the next step — is not protected by `is_ok=False` at all. That is
why otto's own `reboot`, `shutdown` and `power` verbs each carry an explicit
`is_dry_run()` arm at the *top* of the method rather than relying on the
declined result they would have received further down. If your own code
performs an action *after* a device call rather than *because of* it, it needs
the same treatment.

### Reading `.output` or `.parsed` raises

The always-wrong case — parsing a non-measurement as if it were data — breaks
loudly, at the line that made the mistake. Reading `output` or `parsed`, or
calling `raise_for_status()`, raises:

<!-- doctest-lint: ignore -->
```python
>>> result.output
CommandNotRunError: 'uname -a' was not run on host 'localhost': this is a dry
run, which contacts no device. Build previews from configuration; if you need
the device's answer, drop --dry-run.
```

```python
from otto.result import CommandNotRunError
```

Fire-and-forget callers keep working; only the parse breaks. And *handling* the
object is always safe — `repr`, `str`, `==`, `hash` and containment never
raise, so logging a declined result, comparing two of them, or putting one in a
set does exactly what you expect:

<!-- doctest-lint: ignore -->
```python
>>> repr(result)
"NotRunResult(status=<Status.NotRun: 5>, output=<not run>, msg='', command='uname -a',
 retcode=-1, timed_out=False, host_name='localhost')"
```

### Return types that cannot carry a status raise instead

Some verbs return a plain value with nowhere to put "I did not look". Those
raise rather than fabricate:

<!-- doctest-lint: ignore -->
```python
>>> await host.exists("/etc/hostname")
CommandNotRunError: "exists('/etc/hostname')" was not run on host 'localhost': …
>>> await host.ls("/etc")
CommandNotRunError: "ls('/etc')" was not run on host 'localhost': …
>>> await host.glob("/var/log/messages*")
CommandNotRunError: "glob('/var/log/messages*')" was not run on host 'localhost': …
>>> await host.toolchain_tools_absent()
CommandNotRunError: "toolchain_tools_absent('gdb')" was not run on host 'localhost': …
>>> await host.is_clean()
CommandNotRunError: "toolchain_tools_absent('gdb')" was not run on host 'localhost': …
>>> await host.expect("prompt")
CommandNotRunError: "expect('prompt')" was not run on host 'localhost': …
```

What `is_clean` refuses on depends on the host. It asks the host's products
and dev tools before it asks the toolchain, and those questions run
project-supplied `is_installed` hooks — what a hook does under a dry run is
up to the hook, so a host carrying products or dev tools can refuse earlier
and name something else. A host with neither refuses on the toolchain probe,
as above.

The *acting* verbs beside them decline rather than raise, because a `Result` has
somewhere to put "I did not look": `install`, `uninstall`, `cleanup`,
`get-logs`, `install-tools`, `install-dev-tools`, `install-toolchain-tools` and
`remove-toolchain-tools` each hand back the `Status.NotRun` of the first
transfer or command they would have made. `get-debug-logs` is the exception in
the other direction — a `debug_log_globs` entry that is a *pattern* has to be
expanded by `glob` first, and that is a raise. It is not only reachable by
name: `uninstall`, `cleanup` and `get-logs` all gather debug logs by default,
so on a host whose `debug_log_globs` carries a pattern they raise where the
rest of this paragraph would have you expect a decline. `uninstall` and
`cleanup` always get that far — they are best-effort, so a declined product-log
haul is recorded and the walk continues to the debug half regardless.
`get-logs` is the one that may not: it returns as soon as its product half comes
back **non-ok**, so a host whose product-log haul declines hands back that
decline and never reaches the glob. Carrying products is not by itself enough to
get that decline — `get_product_logs` contacts nothing on its own, and
`Product.get_logs`'s default retrieves nothing *successfully*, so a host whose
products leave that hook alone still passes an ok product half through to the
raise. What declines is a hook that actually attempts a transfer or a command,
which is the same "it is the hook's business" point made above.
Turn the debug half off, or declare concrete paths, to get the decline back
everywhere.

`write_file` is the shape in between: it returns
`Result(status=Status.NotRun, msg="[DRY RUN] WRITE: 11 bytes -> /etc/motd")` with
`value` still `None`. A write measures nothing, so there is no payload to
poison — but `is_ok` is `False`, so
`if (await host.write_file(...)).is_ok:` no longer tells a caller the file was
written.

### Adapting run-parse-branch code

The pattern needing attention is the one that reads a device fact and decides
something from it:

```python
# Before — correct on a real run, raises under --dry-run at the `.output` line.
result = (await host.run("rpm -q otto-agent")).only
installed = result.output
if installed.startswith("otto-agent-2."):
    await host.run("systemctl restart otto-agent")
```

```python
# After — the decline is a first-class outcome, and the branch never runs on a
# fact nobody measured.
from otto import Status

result = (await host.run("rpm -q otto-agent")).only
if result.status is Status.NotRun:
    return  # a preview: there is nothing to decide yet
installed = result.output
if installed.startswith("otto-agent-2."):
    await host.run("systemctl restart otto-agent")
```

Branching on `result.is_ok` instead is equally good where a failed command and
a declined one should be handled the same way. The point is that the branch is
made *before* `.output` is read, not that it is made on a particular field.

## Sessions

`open_session` under a dry run returns a **declining session**: the full
`HostSession` surface, announcing what would have been sent and measuring
nothing.

```python
async with host.open_session("demo") as session:
    session.alive  # False
    session.current_user  # the configured login user — from config, not the device
    await session.run(...)  # Results of declines, each announced
    await session.send(...)  # announces, does nothing, returns None
    await session.expect(...)  # RAISES CommandNotRunError
```

A live run refuses a name opened twice; a dry run does not: a declining
session is not registered.

`run` returns a `Results` collection, which carries declines natively. `send`
returns `None` and so has nothing to harden — it announces and does nothing.
`expect` returns a `str`, which has nowhere to put "I did not look", so it
raises for the same reason `host.expect` does.

```{important}
**A session preview is inherently a PREFIX.** Session scripts are
send → expect → send → expect, and step N+1 depends on what step N's output
said. So a script announces its first command or two and then raises at the
first `expect`. **That is the honest outcome, not a bug** — the script has
reached the point where it needs the device's answer to choose what to send
next, and there is no answer.
```

The error says so, rather than leaving you to work it out:

```text
CommandNotRunError: "expect('# ')" was not run on host 'localhost': this is a
dry run, which contacts no device. … A session preview is a PREFIX: everything
announced above is what configuration alone can produce, and this wait is the
point where the script needs the device's answer to choose what to send next.
The preview ended here because it ran out of things it can know — nothing is
wrong with the script.
```

If you want a session-driven procedure to preview further than its first
`expect`, the shape that works is to build the plan from configuration and
announce it, then run it — the same split the `link` and `tunnel` previews use
— rather than to expect the dry run to guess what the device would have said.
