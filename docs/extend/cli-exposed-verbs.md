# CLI-exposed verbs

*Reference.*

How a host-class method becomes an `otto host <id> <verb>` subcommand, and how
its signature becomes the verb's arguments and options. For what the built-in
verbs do, see {doc}`../cli/host/index`.

A **verb** is an `async def` method of a host class marked with
{func}`~otto.utils.cli_exposed`. Every `otto host` subcommand is one, from the
core `exec`, `put`, `get` and `login` to each verb in
{doc}`../cli/host/capabilities/index`, and they all go through the same
signature-driven synthesizer, with no special cases. Writing the host class
itself is in {doc}`custom-host-classes`; registering product and dev-tool
providers is in {doc}`product-providers`.

## Expose a method

Decorate an `async def` method of your host class. It appears in the
`otto host` menu of every host of that class, with no other wiring:

```python
from typing import Annotated, Literal

from otto.host import UnixHost, is_dry_run
from otto.result import Result
from otto.utils import Arg, Opt, Status, cli_exposed

FanProfile = Literal["quiet", "balanced", "max"]


class AcmeGatewayHost(UnixHost):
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
```

The method name `set_fans` becomes the verb `set-fans`. `profile` is
positional in Python, so it is a positional argument; `persist` and `timeout`
are keyword-only, so they are options. The `Literal` type becomes the choice
list, and `min=0.0` becomes a range check:

```console
$ otto --lab bench host gw set-fans --help

 Usage: otto host [host_id] set-fans [OPTIONS] {profile}

 Set the gateway's fan profile.

╭─ Arguments ────────────────────────────────────────────────────────────────────────────╮
│ *    profile      <quiet|balanced|max>  quiet, balanced or max. [required]             │
╰────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Options ──────────────────────────────────────────────────────────────────────────────╮
│ --persist                 --no-persist    <bool>                Keep the profile       │
│                                                                 across reboots.        │
│                                                                 [default: no-persist]  │
│ --timeout                                 <float range>         Seconds to wait for    │
│                                           [x>=0.0]              the CLI.               │
│                                                                 [default: 10.0]        │
...
│ --help                -h                  <bool>                Show this message and  │
│                                                                 exit.                  │
╰────────────────────────────────────────────────────────────────────────────────────────╯
```

The verb validates what you type before it touches the host:

```console
$ otto --lab bench host gw set-fans loud
Usage: otto host [host_id] set-fans [OPTIONS] {profile}
Try 'otto host [host_id] set-fans -h' for help.
╭─ Error ────────────────────────────────────────────────────────────────────────────────╮
│ Invalid value for 'profile': Value error, 'loud' is not one of 'quiet', 'balanced',    │
│ 'max'.                                                                                 │
╰────────────────────────────────────────────────────────────────────────────────────────╯
```

The same method is still an ordinary coroutine for Python callers, with the
same shape: `await host.set_fans("max", persist=True)`.

### The menu is per class

`otto host <id> --help` lists only the verbs defined on that host's class and
its bases. A verb on `AcmeGatewayHost` is offered on `acme-gateway` hosts and
on no other. Among the built-ins, a Unix host shows the file verbs (`mkdir`,
`cp`, `read-file` and the rest), while an embedded host shows `exists`, `ls`
and `rm` but not the file verbs it does not implement.

A verb typed on a host whose class lacks it is refused as an unknown command.
A verb that raises `NotImplementedError` (for example, a capability the device
refuses) fails with exit code 1 and the message
`host '<id>' does not support '<verb>': <reason>`. After the verb returns,
otto closes the host.

## `cli_exposed` arguments

`@cli_exposed` is importable from `otto.utils`. Use it bare (`@cli_exposed`) or
called with keyword arguments:

| Argument | Default | Effect |
| --- | --- | --- |
| `name` | the method name with `_` turned into `-` | The verb as the user types it |
| `help_` | inherited, else the docstring's first line | The verb's `--help` text and its line in the `otto host` menu |
| `success` | `None` | A message printed when the verb returns an OK result with nothing else to show, such as `"Transfer complete."` |
| `output_dir` | `True` | `False` marks a read-only verb that creates no per-invocation output directory (`exists`, `lsmod`) |
| `dry_run_preview` | `False` | `True` runs the body under `otto -n`, so its own `is_dry_run()` branch can print a preview ({doc}`dry-run-contract`) |

**Write `help_` for the person typing the command.** Use plain text: single
backticks around a literal command or flag are fine, but no reStructuredText
(double backticks, roles such as `:meth:`, `*emphasis*`). The method's
docstring stays free to be written for API readers, which is why `help_`
exists. An override that gives no `help_` inherits the nearest `help_` of the
verb it overrides; with none anywhere, the docstring's first line is used.
Help is rendered as Rich markup, so write a literal `[` as `\\[` in the Python
string.

**Opt out of project scope** by setting `__cli_scoped__ = False` on the method
after its definition. `otto host <id> <verb>` then runs on a lab host this run's
scope does not admit, while the host's other verbs still refuse it
({ref}`extending-cli-scope`).

## Return values and exit codes

What a verb returns decides what the CLI prints and the process exit code, by
the same rules every registered command follows ({ref}`cli-return-values`):

| The verb returns | The CLI prints | Exit code |
| --- | --- | --- |
| a `CommandResult` or `Results` with an OK status | nothing more: the command's output streamed as it ran | 0 |
| another `Result` with an OK status | the `success` message if the verb sets one, else the result's `value` | 0 |
| a `Result` with `Status.Skipped` and a message | `skipped:` and the message | 0 |
| a `Result` with a failing status | its message | non-zero, by the rules in [Exit codes](../cli/host/index.md#exit-codes) |
| a `Result` with `Status.NotRun`, a dry run's decline | its `msg` | 0 |
| a `bool` | `True` or `False` | 0 for `True`, 1 for `False` |
| `None` | the `success` message, else `done` | 0 |
| any other value | the value, as written | 0 |

(cli-follows-signature)=

## The signature decides arguments and options

The synthesizer reads the method's signature, and each parameter's **kind**
decides its CLI form: what is positional in Python is positional on the command
line, and what is keyword-only is an option. One decision shapes both
surfaces, so `host.ls("/var/log")` and `otto host <id> ls /var/log` cannot
disagree.

| Python parameter | CLI form |
| --- | --- |
| positional (before `*`), required or with a default | positional argument, in signature order |
| positional `list[T]` (or a union containing `list[T]`) | the verb's one space-separated variadic argument, wherever it sits |
| keyword-only (after `*`), no default | required `--option` (a `bool` is a required `--flag/--no-flag`) |
| keyword-only, with a default | `--option` with that default (a `bool` is a `--flag/--no-flag` pair) |
| keyword-only `list[T]` or `dict[str, T]` | `--opt a,b,c` or `--opt K=V,K2=V2` |
| `Exclude`-marked | not on the CLI; the method gets its default |
| `**kwargs` | not on the CLI |

Synthesis refuses a verb with:

- a positional-only parameter (before `/`): the command passes every value by
  keyword, which cannot reach it;
- a `*args`: spell a variadic as a positional list parameter instead;
- more than one positional list parameter.

### Lists and dictionaries

Declare a comma-separated option as a plain keyword-only `list[T]` or
`dict[str, T]`. Each element of a `--opt a,b,c` list, and each value of a
`--opt K=V` dict, is stripped of surrounding whitespace (so are the keys) and
validated as its declared `T` by pydantic in lax mode (its
[conversion table](https://docs.pydantic.dev/latest/concepts/conversion_table/)).
Any type pydantic can validate works: `int`, `float`, `Path`, `str`, an
`ipaddress.IPv4Address`, a string `Literal` or an `Enum`.

- A `Literal[1, 2]` refuses every command-line value, because pydantic does not
  turn a string into a `Literal` integer.
- A `bool` element accepts `1`/`0`, `true`/`false`, `yes`/`no`, `on`/`off`,
  `t`/`f` and `y`/`n`, in any case.
- A type pydantic cannot validate (a plain class) gets the stripped string.
- When the option is left out, the method gets its declared default, copied
  fresh for each call, so a verb that changes it never changes the next call's.

```python
class AcmeGatewayHost(UnixHost):
    @cli_exposed(help_="Report whether every fan spins.", output_dir=False)
    async def fans_ok(
        self,
        *,
        min_rpm: Annotated[int, Opt(help="Slowest acceptable fan.")] = 1000,
        fans: Annotated[list[int], Opt(help="Fan numbers to check (all when omitted).")] = [],
    ) -> bool:
        ...
```

A value that does not validate is a usage error, exit code 2, naming the option
and the bad element (the whole `K=V` pair for a dict). It is raised before otto
touches the host:

```console
$ otto --lab bench host gw fans-ok --fans 1,x
...
│ Invalid value for '--fans': 'x': Input should be a valid integer, unable to parse string as an │
│ integer                                                                                         │
```

```{note}
Write the list type bare. A keyword-only `list[int] | None` is not read as a
comma-separated list, and `--fans 1,2` is then refused as a whole.
```

## Presentation markers: `Arg`, `Opt`, `Exclude`

Import `Arg`, `Opt` and `Exclude` from `otto.utils`, and attach them with
`typing.Annotated`:

```python
from typing import Annotated

from otto.utils import Arg, Exclude, Opt, cli_exposed
```

`Arg` and `Opt` describe how a parameter is presented: metavar, help text, flag
spelling, completion and the CLI type. They never move a parameter between
argument and option. `Arg` belongs on a positional parameter and `Opt` on a
keyword-only one; the other way round contradicts the signature, and synthesis
refuses it with a message that names the marker to use instead.

### `Arg`

A positional argument's presentation. Every field is keyword-only.

| Field | Effect |
| --- | --- |
| `name` | The metavar shown in `--help`, such as `Arg(name="COMMAND")` |
| `help` | The argument's help text |
| `elem_type` | The CLI type of a scalar union, or the type each word of the variadic is converted to (the method gets a `list[T]`) |
| `remote_path` | Complete against the remote host's filesystem: `"any"` (files and directories) or `"dir"` (directories only) |

`put`'s sources are the variadic:

```python
src_files: Annotated[list[Path] | Path, Arg(elem_type=Path, help="Local file(s) to upload.")]
```

A positional parameter with a default stays positional, as `power`'s `state`
and `ls`'s `path` do:

```python
state: Annotated[str | None, Arg()] = None  # otto host <id> power on
path: Annotated[str | Path, Arg()] = "."  # otto host <id> ls /var/log
```

### `Opt`

A keyword-only option's presentation. Every field is keyword-only.

| Field | Effect |
| --- | --- |
| `name` | The flag spelling, such as `Opt(name="--dest")`; the value still binds to the Python parameter |
| `short` | A short alias added beside the long flag, such as `"-r"`; on a `bool` the long flag keeps its `--no-` form |
| `help` | The option's help text |
| `min` | An inclusive numeric lower bound |
| `elem_type` | The CLI type of a scalar union |
| `remote_path` | Complete against the remote host's filesystem: `"any"` or `"dir"` |
| `host_user` | Complete with the logins the host declares: `"any"` for every login, `"direct"` for logins with no proxy hop |

`exec`'s options use several of them:

```python
timeout: Annotated[
    float,
    Opt(help="Seconds before the command is abandoned; use inf for unbounded.", min=0.0),
] = DEFAULT_COMMAND_TIMEOUT
user: Annotated[
    str | None,
    Opt(
        host_user="any",
        help="Run as this user — a direct or proxy login. Which families "
        "accept it, and how, is declared per family in `otto host` docs.",
    ),
] = None
```

An option with no `Opt` marker still works; it simply has no help text.

### Remote path completion

`remote_path` makes TAB complete a parameter against the remote host's
filesystem instead of the local one. `get` uses it on its sources and `put` on
its destination, and your own verbs can take a remote path the same way:

```python
src_files: Annotated[list[Path] | Path, Arg(elem_type=Path, remote_path="any")]
dest_dir: Annotated[Path, Arg(remote_path="dir")]
```

The marker only affects tab completion; see
[Remote path completion](../cli/shell-completion.md#remote-path-completion) for
what completion offers and when it stays quiet. `remote_path` and `host_user`
are refused on a comma-list or `key=value` option, which renders as one string
the completer cannot split. Make a completable path list a positional list
parameter with `Arg(remote_path=...)` instead.

### `Exclude`

`Exclude` keeps a parameter off the CLI entirely; the method receives its
default. Use it for parameters that only make sense from Python. `exec`'s
`expects`, `log` and `parse` are the usual examples:

```python
expects: Annotated[Expect | list[Expect] | None, Exclude] = None
log: Annotated[LogMode, Exclude] = LogMode.NORMAL
```

## A project's options on your verb

A project's registered option flags reach a verb with no code of yours: a
class registered for `"host"` or `otto.EVERY_VERB`, or for `"host <verb>"`,
puts its flags on `otto host <id> <verb>`. They are validated before the verb
runs, shown under `-n` and offered by TAB
([Naming commands](../setup/options-advanced.md#naming-commands)). The verb
reads them with `otto.get_options(Cls)`; its own parameters are unchanged.

A verb's parameters share a namespace with those flags, and with the context
parameter of the command otto builds around it: a project's field that is named
or spelled like one of them stops that verb. Since `"host"` and
`otto.EVERY_VERB` cover every verb, a new parameter on your verb can clash with
a field a project already has
([One flag per name on a command](../setup/options-advanced.md#one-flag-per-name-on-a-command)).

## Built-in verbs at a glance

How the built-in verbs map their signatures, as a model for your own. The full
list of verbs per family is in {doc}`../cli/host/index`.

| Verb | Positional arguments | Options | Kept off the CLI |
| --- | --- | --- | --- |
| `exec` | `COMMAND` | `--timeout`, `--sudo`, `--user`, `--terminal` | `expects`, `log`, `parse` |
| `put` | `SRC_FILES... DEST_DIR` (variadic, then one) | `--mode`, `--user`, `--recursive`/`-r`, `--concurrent` | `show_progress` |
| `get` | `SRC_FILES... DEST_DIR` (variadic, then one) | `--user`, `--recursive`/`-r`, `--concurrent` | `show_progress` |
| `login` | none | `--user`, `--force` | |
| `reboot` | none | `--hard`, `--wait`, `--timeout`, `--down-timeout`, `--poll-interval` | |
| `install` | none | `--stage-only`, `--owner` | |
| `power` | `STATE` (optional: `on`, `off`, or omitted to toggle) | none | |
| `ls` | `PATH` (optional, default `.`) | `--all` | |
| `write-file` | `PATH` | `--data` (required), `--append` | |
| `load` | `FILE` | `--name` (required on an embedded host; the file stem on a Unix host), plus `--params` and `--delete` on a Unix host | |

Example invocations:

```console
$ otto --lab bench host dut1 exec "systemctl restart x && journalctl -n5"
$ otto --lab bench host dut1 exec "apt-get update" --sudo --timeout 30
$ otto --lab bench host dut1 put a.txt b.txt /tmp/
$ otto --lab bench host dut1 get /var/log/syslog /tmp/
$ otto --lab bench host dut1 reboot --hard --wait
$ otto --lab bench host dut1 ls /var/log --all
$ otto --lab bench host dut1 power on
```
