# Registered commands: the rules

*Reference.*

The rules for a command a project registers with
{func}`~otto.cli.registry.register_cli_command` or the
{func}`~otto.cli.registry.cli_command` decorator. To register one step by step,
see {doc}`extending-cli`; the examples here reuse its `mytool` group.

## At a glance

```python
from otto import OttoContext, cli_command, register_cli_command

# A group: a Typer app, imported only when `otto mytool ...` runs or completes.
register_cli_command(
    "mytool",
    "acme_otto.mytool:mytool_app",
    help="Project-specific device utilities.",
    output_dir=True,         # make a per-invocation output directory (default)
    gate=True,               # run the reservation gate first (default)
    dry_run_preview=False,   # stop at validation under `otto -n` (default)
)


# A single command: an async function, with an OttoContext parameter injected.
@cli_command(name="sweep", help="Sample the lab's hosts.")
async def sweep_hosts(ctx: OttoContext) -> None: ...
```

Both spellings register into the same registry,
{data}`~otto.cli.registry.CLI_COMMANDS`, and both describe the command with a
{class}`~otto.cli.registry.CommandSpec`.

## Loaders

The second argument of `register_cli_command()`, the **loader**, can be one of
three things:

A live `typer.Typer` app
: Treated as a **group** when it has more than one command, a callback or
  sub-groups, so `otto mytool --help` lists subcommands. An app with exactly
  one command, no callback and no sub-groups instead **flattens** into a single
  command under the registered name: its flags appear directly under
  `otto <name> --help`, with no nested subcommand.

A plain or `async` function
: A single command, wrapped in a throwaway `Typer` app the same way
  `@cli_command()`'s target is.

A `"pkg.mod:attr"` string
: Resolved **lazily**, only when the command is dispatched or explicitly tab
  completed. Use it so that `otto --help` never imports your module.

## The command lifecycle comes free

Registration is the only opt-in. Write commands as `async def` functions, on
your own Typer app or as function loaders, and otto runs each invocation under
the full command lifecycle:

- a cleanup boundary: hosts opened during the command are closed when it exits;
- the two-stage SIGINT and SIGTERM interrupt policy;
- the bounded teardown deadline.

There is no decorator to remember and nothing to import. otto detects the
coroutine an `async def` command returns and runs it under that policy. A plain
`def` command is called as it is, with none of it.

The edges to know about:

- **Group callbacks must be plain `def`.** Typer discards a group callback's
  return value, so an `async def` callback on a `typer.Typer` app could never
  be run. otto refuses one loudly when the command is dispatched, rather than
  letting it silently do nothing.
- **Every `otto run` command must be `async def`.** `@instruction()` refuses a
  plain `def`, and the rule is applied again when the command is invoked, so a
  command added to `otto run` by any other route is refused the same way.
- **`@cli_command()` refuses a plain `def` unless `lab_free=True`.** `lab_free`
  means that otto will not load a lab, open a session or run the reservation
  gate for you. It is not a promise that the command touches no hosts:
  `otto monitor` is `lab_free=True` and calls `all_hosts()` itself. Read the
  exemption as "I take responsibility for the lifecycle myself". If you do not,
  write the command `async def` and let otto do it.
- **Other routes run a plain `def` command as it is.** A plain `def` command on
  a `typer.Typer` app loader, or a plain function passed to
  `register_cli_command()`, runs without the lifecycle.
- **`async def` is necessary, not sufficient.** The interrupt policy is
  delivered through the event loop, so a command body that blocks the loop
  never sees Ctrl-C. Put local blocking work in {func}`asyncio.to_thread`.
- **An `async def` command driven outside otto fails visibly.** A `CliRunner`
  test that invokes your Typer app directly never runs the command body, and
  Python warns about the coroutine that was never awaited, instead of silently
  running without the policy. Drive tests through the registered command, or
  await the function yourself.

## Where registration happens

Registration must run **before** otto reads its command tree, so it belongs in
a module listed in your `.otto/settings.toml` `init` field, or in a package one
of those modules imports. {func}`otto.bootstrap.bootstrap` discovers your
projects and imports each project's `init` modules, and it runs before the
command line is parsed for every real invocation (see
{func}`otto.cli.main.entry`). Calling it again returns the same cached result.

A test file is not a place to register a command: tests load only inside
`otto test`'s pytest session, and a `register_cli_command()` made from one is
refused with {class}`~otto.registry.RegistrationRefused`.

### A broken init module

Bootstrap **contains** failures per module. If one `init` file raises on
import, its exception is wrapped in a {class}`~otto.bootstrap.BootstrapError`
and collected rather than crashing the process. `otto --help` still renders,
with a warning line on stderr for each failed module, so one broken plugin file
degrades help output instead of breaking the CLI:

```text
warning: project root /path/to/project: failed to load my_broken_module: ImportError(...)
```

Running a command is not so forgiving.
{func}`~otto.cli.invoke.command_preamble` checks bootstrap's result again and
fails with exit code 1 before any command body runs:

```text
Cannot run commands while a project fails to load (see warnings above).
```

The per-module `warning:` lines are printed once, at startup; the dispatch
check prints only this summary. In short, a broken `init` module never blocks
*discovery* (`--help`, tab completion), but it always blocks *execution*.

## Metadata

`register_cli_command()` takes keyword-only metadata, mirrored on
{class}`~otto.cli.registry.CommandSpec`. `@cli_command()` accepts `lab_free`,
`output_dir`, `gate`, `scoped`, `dry_run_preview` and `accepts_options`, plus
its own `options`, `name` and `help`; `async_leaves` and `overwrite` are
`register_cli_command()`'s alone. The registering module is not metadata you
pass: otto records it, and `CLI_COMMANDS.origin(name=name)` reads it back.

| Keyword | Default | Effect |
| --- | --- | --- |
| `help` | `None` | The line shown in `otto --help`. `@cli_command()` falls back to the docstring's first line, and a live Typer app to its own help; a lazy string loader has nothing to read without importing, so give it `help=`. |
| `lab_free` | `False` | Skips loading the lab *and* the CLI session setup (no banner, no logging setup). Use it for commands that never touch lab state. |
| `output_dir` | `True` | Creates a per-invocation output directory under `--xdir` before the command body runs. |
| `gate` | `True` | Runs the reservation gate before dispatch. Ignored when `lab_free=True`. |
| `scoped` | `True` | The command sees only this run's projects and the hosts they target. `False` lets it see every project and lab host; see [Project scope](#extending-cli-scope). It does not keep the command listed in `otto --help` while its project takes no part ({ref}`project-scope-help`). |
| `dry_run_preview` | `False` | Under `--dry-run`, `False` stops the invocation after validation and prints the would-run block, so a command written without dry runs in mind never reaches a device. `True` runs the body, which must stop at its own `is_dry_run()` branch ({doc}`dry-run-contract`). One host verb can opt in alone with `cli_exposed(dry_run_preview=True)`. |
| `accepts_options` | `None` | Whether the command offers the flags of options classes a project registers for it. `None` decides by the lab: a command that uses the lab accepts, a `lab_free` one does not. See [A project's options on your command](#a-projects-options-on-your-command). |
| `async_leaves` | `False` | `register_cli_command()` only. Every command under this one must be `async def`; otto refuses a plain `def` command when it is invoked. `run` sets it. |
| `overwrite` | `False` | `register_cli_command()` only. Replace a command already registered under this name ([Collisions](#collisions)). |

`lab_free`, `output_dir` and `gate` take effect once per real invocation,
*after* the command line is parsed and *never* on a `--help` path.

### The built-in commands as examples

The built-ins cover the whole range:

- **`schema`** sets `lab_free=True, output_dir=False, gate=False`. Exporting a
  JSON Schema never touches a lab, so nothing about lab or reservation state
  applies.
- **`reservation`** sets `output_dir=False, gate=False` but stays lab-aware: it
  reads lab state, writes no per-invocation files, and *is* the gate, so it
  gates nothing.
- **`cov`** and **`docker`** keep the default `gate=True`: each subcommand that
  contacts a lab host runs the reservation gate first
  ({doc}`../cli/reservation/index` lists which). A subcommand that loads a lab
  but contacts no host opts out on its own with `__cli_gate__ = False`
  (`otto cov report`, `otto docker use-cases`); the constant is
  {data}`~otto.cli.invoke.GATE_ATTR`.
- **`monitor`** sets `gate=False` and `lab_free=True`, then opens its lab
  itself, only on the branch that needs it. Reviewing a saved `<source>` reads
  a local file and never touches live hardware, so it loads no lab and runs no
  gate, while `--live` calls {func}`~otto.cli.invoke.open_live_lab` with
  `gate=True`. That is the same opening {func}`~otto.cli.invoke.command_preamble`
  runs for every other command: session, lab, refusals, reservation gate, in
  that order. Follow this pattern when a lab-free group has one live branch:
  declare `lab_free=True, gate=False` and call
  `open_live_lab(ctx, command_spec(ctx), gate=True)` where the branch needs
  the lab ({func}`~otto.cli.invoke.command_spec` reads the registered spec). Do
  not call the gate's `.evaluate()` by hand instead: that skips the refusals
  the opening runs before it.
- **`run`**, **`test`** and **`host`** keep the defaults: lab-aware, with an
  output directory, gated and scoped.

## Per-command attributes

A subcommand of a registered group can differ from its group by setting an
attribute on its function, right after the function. A host verb
({doc}`cli-exposed-verbs`) takes `__cli_scoped__` the same way, on its method.

| Attribute | Value | Effect |
| --- | --- | --- |
| `__cli_gate__` | `False` | Skip the reservation gate: the command loads a lab but contacts no host |
| `__cli_lab_free__` | `True` | Skip loading the lab, under a lab-bound group; the dry-run handling still applies |
| `__cli_output_dir__` | `False` | Create no per-invocation output directory |
| `__cli_scoped__` | `False` | See every project and lab host ([Project scope](#extending-cli-scope)) |
| `__cli_empty_scope_ok__` | `True` | Run even when no host is in play ([Project scope](#extending-cli-scope)) |
| `__cli_accepts_options__` | `True` or `False` | Offer, or not, the flags of registered options classes ([below](#a-projects-options-on-your-command)) |

```python
@mytool_app.command()
async def report() -> None:
    """Summarize the last flash from the local log."""
    ...


report.__cli_gate__ = False
report.__cli_output_dir__ = False
```

(extending-cli-scope)=

## Project scope

Everything otto hands your command (`ctx.lab`, `get_host`, `ctx.projects`, the
host walks) is already narrowed to this run's projects and hosts, so you never
filter. {ref}`project-scope` is the rule, and {ref}`project-scope-python` says
what each of those objects holds.

A command is scoped unless it opts out:

| What your command needs | What to set |
| --- | --- |
| only this run's hosts and projects | nothing: the default |
| one read of the whole lab, inside a scoped command | read `ctx.unscoped.lab` or `ctx.unscoped.projects`; set nothing |
| every lab host and every project, for the whole command | `scoped=False` at `register_cli_command()` or `@cli_command()` |
| one subcommand under a scoped group, or one host verb, unscoped | `__cli_scoped__ = False` on that function or `@cli_exposed` method |
| to run when no host is in play | `__cli_empty_scope_ok__ = True` on the function |

With `scoped=False`, `ctx.lab` is the whole {class}`~otto.labs.loader.Lab`,
`get_host` resolves any lab host, and the command's help and TAB offer every
project's entries and values (registered option flags excepted, below). otto's
own `init`, `env`, `cache` and `lab` are registered that way, because they
diagnose every source. One subcommand opts out alone:

```python
@app.command()
def audit(ctx: typer.Context) -> None:
    """Read every lab host, whatever the run's projects target."""
    ...


audit.__cli_scoped__ = False
```

A host verb opts out the same way: set the attribute on the `@cli_exposed`
method, and `otto host <id> <verb>` then runs on a lab host the scope does not
admit, while the host's other verbs still refuse it. Four things stay scoped
under an opt-out:

- **Who may run the command.** A plugin command registered by a project that
  does not take part in the run is refused, `scoped=False` or not
  ({ref}`project-scope-active`), and `otto --help` and `otto <TAB>` leave it
  out ({ref}`project-scope-help`).
- **Registered option flags.** A project's registered option flags on the
  command are offered, in `--help` and TAB, only while that project takes part
  in the run, `scoped=False` or not; a dropped flag typed anyway is refused
  ([When a project is out of scope](../setup/options-advanced.md#when-a-project-is-out-of-scope)).
- **Docker placement.** The lab is built once, with placement judged by the
  run's scope, so a `scoped=False` command that picks a docker parent from the
  whole lab may choose a different parent than the one its declared containers
  were placed on. Name the parent explicitly rather than rely on the default.
- **Remote path completion.** TAB on a remote path is judged by the scope, so
  for an opted-out host verb it offers no remote path on a host outside the
  scope, though the command itself runs there.

A command is **gated** when it runs the reservation gate before dispatch:
`gate=True` (the default) and not `lab_free=True`. A scoped, gated command
refuses before it runs when no host is in play ({ref}`project-scope-empty`). A
recovery command that must run anyway sets `__cli_empty_scope_ok__ = True` on
its function ({data}`~otto.cli.invoke.EMPTY_SCOPE_ATTR`), as otto's
`run cleanup`, `link repair`, `tunnel list` and `tunnel remove` do. The host
verbs carry it already, because each judges its own target. A command that
contacts no host needs neither attribute: `gate=False` or `__cli_gate__ = False`
already skips the refusal.

## A project's options on your command

A project can register an options class for your command by naming it in
`verbs=` (`"mytool"`, or `"mytool flash"` for one subcommand beneath it;
[Naming commands](../setup/options-advanced.md#naming-commands)), the way it
registers one for `otto run install`.

**Which commands accept them.** A command that uses the lab accepts registered
options without being asked, and a `lab_free=True` command does not. This is
decided for each command, not for its group: a subcommand marked lab-free
beneath a lab-bound group (`__cli_lab_free__ = True`) does not accept, though
its group does. To decide otherwise:

- for the whole registration, pass `accepts_options=True` or `False` to
  `register_cli_command()` or `@cli_command()`;
- for one subcommand beneath a group, set `__cli_accepts_options__` to `True`
  or `False` on its function, right after the function:

```python
@mytool_app.command()
def version() -> None:
    """Print the tool's version."""
    ...


version.__cli_accepts_options__ = False  # no project flags on `otto mytool version`
```

The attribute counts beneath a group only. For a top-level command (a function,
or an app that flattens into its one command) the registration decides, and an
attribute that disagrees with it is refused when the command is resolved, with
a message that says to set `accepts_options=` on the registration.

**What your command's users get**, with no code of yours:

- the flags of every class that covers the command, in its `--help` and in TAB;
- the values validated before your body runs: a bad value is a usage error,
  exit code 2;
- under `otto -n`, the values in the dry-run block, with a secret field masked
  ({doc}`../cli/dry-run`);
- the values in your body and in anything it calls, through
  `otto.get_options(Cls)`; your function's own parameters are unchanged.

TAB completes such a flag in every shell. In bash it also completes the flag's
value when the field has fixed choices (an `Enum` type) or uses one of otto's
own completion sources.

**Your parameters share a namespace with those flags.** A project's field named
or spelled like one of your command's parameters is an error on that command
([One flag per name on a command](../setup/options-advanced.md#one-flag-per-name-on-a-command)
has the details). Adding a parameter to a command that projects already use can
therefore break a project that spells the same name. A class a project
registered with `otto.EVERY_VERB` reaches your command without naming it, so
the names of your parameters, and of your function's context parameter, are
names such a class should not spell. The error it gets says to rename the field
(or respell the flag) or to name fewer commands instead
([What a later command can do](../setup/options-advanced.md#what-a-later-command-can-do-to-an-every-command-class)).

**A group's own callback cannot read them.** It runs before its command's flags
are parsed. Your registration decides what a read there does, not the command
that follows: when the registration accepts registered options,
`otto.get_options` in any of its group callbacks raises
{class}`~otto.params.OptionsNotAvailableError`, even when that command's
`__cli_accepts_options__` is `False`; when the registration does not accept,
the read returns defaults, even when that command's attribute is `True`. A
group invoked with no command (`typer.Typer(invoke_without_command=True)`)
offers no registered flags, and its callback reads defaults.

## Collisions

Two registrations of the same name fail **at registration time**, naming both
modules:

```text
DuplicateRegistration: CLI command 'mytool' is already registered by 'acme.cli';
second registration from 'acme.other'. Pass overwrite=True to replace it deliberately.
```

A deliberate replacement passes `overwrite=True`, as for every registry in
{doc}`extending-backends`. When two projects both do so for one name, the
winner depends on order: whichever init module runs last. That is the explicit
choice each of them made. Root `otto --help`, tab completion and dispatch serve
the replacement from then on.

## Completion

Every registered command appears in `otto --help` and in shell tab completion
with nothing extra to wire up. A command your project registers is listed while
the project takes part in the run, or while a project that takes part requires
it; typed in full it still reaches dispatch. {ref}`project-scope-help` has the
rule, and how to keep a command listed under every lab. Two paths feed the
list:

- **Full path** (any invocation that bootstraps): the live
  {data}`~otto.cli.registry.CLI_COMMANDS` registry holds every command from
  every loaded `init` module, first- and third-party alike.
- **Fast path** (shell completion, `otto <TAB>`): bootstrap is *skipped*, so
  completion never runs your code. A cache file records each third-party
  command's name, help text, `lab_free` flag and owning project from the most
  recent cache rebuild, plus, for a group, its subcommand tree (names, help and
  option schemas), so `otto mytool <TAB>` completes subcommands without
  importing your code. Built-in commands are not cached; they register again on
  every real invocation. A name only the live registry knows is invisible here
  until the cache is rebuilt, which normally happens on its own: adding a
  command edits an init module the cache is keyed on, so the next TAB or root
  `otto --help` rebuilds it. Running an ordinary command never rebuilds it
  ({doc}`../architecture/subsystems/completion-cache`).

For a lazy `"pkg.mod:attr"` group loader, recording the subcommand tree imports
that module during a cache rebuild (never when completion is answered from the
cache). If the import fails, the cache keeps only the group's name and help, and
the real dispatch error stays loud.

(cli-return-values)=

## Return values

Return whatever your command's logic produces; otto renders it and sets the
process exit code. The same rules apply to registered commands, instructions
and `otto host` verbs.

| The command returns | otto prints | Exit code |
| --- | --- | --- |
| a `Result`, `CommandResult` or `Results` with an OK status | the result's `value` (a `CommandResult` or `Results` prints nothing more: its output streamed as it ran) | 0 |
| a `Result` with `Status.Skipped` and a message | `skipped:` and the message | 0 |
| a `Result` with a failing status | its message | non-zero, by the ssh-like rules in [Exit codes](../cli/host/index.md#exit-codes) |
| a `Result` with `Status.NotRun`, a dry run's decline | its `msg` | 0 |
| a `bool` | `True` or `False` | 0 for `True`, 1 for `False` |
| a `list` holding a Rich `Table` or `Text` | each item on its own line, in order | 0 |
| a value that opts in with {class}`~otto.result.CliReport` | exactly its report text, as plain text | 0 |
| `None` | nothing | 0 |
| any other value | the value, as written | 0 |

A `bool` lets a predicate command work in `if otto ...`. A list that mixes
Rich objects with plain strings is printed in order rather than as one
pretty-printed Python object. A `None` keeps a side-effect-only command silent
unless it prints its own output.

A value whose text is its whole report opts in to plain printing by giving its
class an `__otto_cli_report__()` method that returns `str(self)`; the CLI then
prints exactly that text, never Rich's dump of its fields or its markup.
Defining `__str__` alone does not opt in:

```python
from dataclasses import dataclass


@dataclass
class FlashReport:
    board: str
    seconds: float

    def __str__(self) -> str:
        return f"{self.board}: flashed in {self.seconds:.1f} s"

    def __otto_cli_report__(self) -> str:
        return str(self)
```
