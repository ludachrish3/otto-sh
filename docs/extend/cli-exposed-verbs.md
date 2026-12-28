# CLI-exposed verbs

*Reference.*

How a host-class method becomes an `otto host <id> <verb>` subcommand, and how
its signature becomes the verb's arguments and options. For what the built-in
verbs do, see {doc}`../cli/host/index`.

A method is exposed with {func}`~otto.utils.cli_exposed`. Registering product
and dev-tool providers is in {doc}`product-providers`.

## Methods as CLI verbs

Any host coroutine method decorated with `@cli_exposed` is automatically an
`otto host` subcommand, scoped to the host's class.  This includes all four
core commands — `exec`, `put`, `get`, and `login` — as well as every capability
verb in {doc}`../cli/host/capabilities/index`.  They all share the same signature-driven synthesizer with
no special casing.

Example invocations:

```text
otto host <id> exec "systemctl restart x && journalctl -n5"
otto host <id> exec "apt-get update" --sudo --timeout 30
otto host <id> put a.txt b.txt /tmp/
otto host <id> get /var/log/syslog /tmp/
otto host <id> login
otto host <id> reboot --hard --wait
otto host <id> install --stage-only
otto host <id> ls /var/log --all
otto host <id> power on
```

The menu is **class-scoped**: `otto host <id> --help` lists only the verbs defined on
that host's class. A unix host shows the file-ops verbs (`mkdir`, `cp`, `read-file`, …);
an embedded host shows `exists`/`ls`/`rm` but not the file-ops it doesn't implement.

### Authoring CLI-exposed methods

`@cli_exposed` is importable from `otto.utils`. Add it to any `async def` method on a
host subclass and it appears in the `otto host` menu for that class's hosts with no
extra wiring:

```python
from pathlib import Path

from otto.result import Result
from otto.utils import cli_exposed
from otto.host import UnixHost


class MyHost(UnixHost):
    @cli_exposed(help_="Flash firmware to the board")
    async def flash_firmware(self, image: Path) -> Result: ...
```

```text
otto host <my-host-id> flash-firmware ./build/app.bin
```

`help_` sets the verb's `--help` text and its line in the `otto host` menu. An
override that gives none inherits the nearest `help_` of the verb it overrides;
with none anywhere, the first line of the method's docstring is used. Write it as plain text for the
person typing the command: single backticks around a literal command or flag are
fine, but no reStructuredText (double backticks, roles such as `:meth:`,
`*emphasis*`). The method's docstring stays free to be written for API readers.

A verb returning a `Result` exits non-zero when its status is not OK. A verb
returning a `bool` prints it and exits 0 for `True`, 1 for `False`; any other
plain value exits 0 ({ref}`cli-return-values`). See
[Exit codes](../cli/host/index.md#exit-codes).

A verb that finds its own arguments wrong (a value it cannot use, or two
options that do not go together) raises {class}`~otto.errors.InvalidOptionError`.
The command prints the message without a traceback and exits 2, as for any
other usage error. An ordinary `ValueError` is not treated as one:

```python
from otto.errors import InvalidOptionError


class MyHost(UnixHost):
    @cli_exposed(help_="Set the board's LED")
    async def set_led(self, *, color: str | None = None, blink: bool = False) -> None:
        if blink and color is None:
            raise InvalidOptionError("--blink needs --color.")
        ...
```

```text
$ otto host <my-host-id> set-led --blink
--blink needs --color.
```

(cli-follows-signature)=
### The signature decides arguments and options

The synthesizer reads the method's signature, and the parameter's **kind**
decides its CLI form: what is positional in Python is positional on the command
line, and what is keyword-only is an option. The same decision shapes both
surfaces, so `host.ls("/var/log")` and `otto host <id> ls /var/log` cannot
disagree.

| Python parameter | CLI form |
| --- | --- |
| positional (before `*`), required or defaulted | positional argument, in signature order |
| positional `list[T]` (or a union containing `list[T]`) | the verb's one space-separated variadic argument, wherever it sits |
| keyword-only (after `*`), no default | required `--option` (a `bool` is a required `--flag/--no-flag`) |
| keyword-only, with a default | `--option` with that default (a `bool` is a `--flag/--no-flag` pair) |
| keyword-only `list[T]` / `dict[str, T]` | `--opt a,b,c` / `--opt K=V,K2=V2` |
| `Exclude`-marked | not on the CLI; the method gets its default |
| `**kwargs` | not on the CLI |

Synthesis refuses a verb with a positional-only parameter (before `/`: the
command passes every value by keyword, which cannot reach it), a `*args`
(spell a variadic as a positional list parameter), or more than one positional
list parameter.

Each element of a `--opt a,b,c` list, and each value of a `--opt K=V` dict,
is stripped of surrounding whitespace (so are the keys) and validated as its
declared `T` by pydantic in lax mode (its
[conversion table](https://docs.pydantic.dev/latest/concepts/conversion_table/)),
so any type pydantic can validate works: `int`, `float`, `Path`, `str`, an
`ipaddress.IPv4Address`, a string `Literal` or an `Enum`.  A
`Literal[1, 2]` refuses every command-line value, because pydantic does not
turn a string into a `Literal` int.  A `bool` element accepts `1`/`0`, `true`/`false`, `yes`/`no`,
`on`/`off`, `t`/`f` and `y`/`n`, in any case.  A type pydantic cannot validate
(a plain class) gets the stripped string.  A value that does not validate is
a usage error (exit 2) naming the option and the bad element (the whole
`K=V` pair for a dict), raised before otto touches the host:

```text
Invalid value for '--ports': 'x': Input should be a valid integer, unable to parse string as an integer
```

### A project's options on your verb

A project's registered option flags reach a verb with no code of yours: a
class registered for `"host"` or `otto.EVERY_VERB`, or for `"host <verb>"`, puts
its flags on `otto host <id> <verb>`, validated before the verb runs, shown
under `-n` and offered by TAB
([Naming commands](../setup/options-advanced.md#naming-commands)). The verb
reads them with `otto.get_options(Cls)`; its own parameters are unchanged.

A verb's parameters share a namespace with those flags, and with the context
parameter of the command otto builds around it: a project's field that is
named or spelled like one of them stops that verb. Since `"host"` and
`otto.EVERY_VERB` cover every verb, a new parameter on your verb can clash with
a field a project already has
([One flag per name on a command](../setup/options-advanced.md#one-flag-per-name-on-a-command)).

### Presentation markers: `Arg`, `Opt`, `Exclude`

Import `Arg`, `Opt`, and `Exclude` from `otto.utils`:

```python
from typing import Annotated
from otto.utils import Arg, Opt, Exclude, cli_exposed
```

`Arg` and `Opt` describe how a parameter is presented — metavar, help text,
flag spelling, completion, the CLI type — and never move it between argument
and option. `Arg` belongs on a positional parameter and `Opt` on a keyword-only
one; the other way round contradicts the signature and synthesis refuses it.

**`Arg(name=..., help=..., elem_type=T)`** — a positional argument's metavar
and help. `elem_type` sets the CLI type of a scalar union, or the element type
each word of the variadic is coerced to (the method gets a `list[T]`). `put`'s
sources, the variadic:

```python
src_files: Annotated[list[Path] | Path, Arg(elem_type=Path, help="Local file(s) to upload.")]
```

A defaulted positional stays positional, as `power`'s `state` and `ls`'s `path` do:

```python
state: Annotated[str | None, Arg()] = None  # otto host <id> power on
path: Annotated[str | Path, Arg()] = "."  # otto host <id> ls /var/log
```

**`Opt(name=..., short=..., help=..., min=...)`** — a keyword-only option's
flag spelling, short alias, help, and inclusive numeric lower bound. `exec`'s
`timeout`:

```python
timeout: Annotated[
    float,
    Opt(help="Per-command/cumulative timeout (seconds); use inf for unbounded.", min=0.0),
] = DEFAULT_COMMAND_TIMEOUT
```

**`Arg(remote_path=...)` / `Opt(remote_path=...)`** — complete this parameter
against the *remote* host's filesystem instead of the local one.  `"any"`
offers files and directories, `"dir"` offers directories only.  Used by `get`
(`src_files`, `"any"`) and `put` (`dest_dir`, `"dir"`); your own verbs can take
a remote path the same way:

```python
src_files: Annotated[list[Path] | Path, Arg(elem_type=Path, remote_path="any")]
dest_dir: Annotated[Path, Arg(remote_path="dir")]
```

The marker only affects tab completion — see
[Remote path completion](../cli/shell-completion.md#remote-path-completion) for what
completion offers and when it stays quiet.  It is rejected on a comma-list or
`key=value` option (which render as a single string the completer can't split);
make a completable path list a positional list parameter with
`Arg(remote_path=...)` instead.

**`Exclude`** — drop a parameter from the CLI entirely; the method receives its
default value.  Use this for SDK-only parameters that make no sense as CLI
flags — `exec`'s `expects` and `log` are the canonical examples:

```python
expects: Annotated[Expect | None, Exclude] = None
log: Annotated[bool, Exclude] = True
```

### Per-verb summary

| Verb | Positional args | Notable options | Notes |
| --- | --- | --- | --- |
| `exec` | `COMMAND` | `--sudo`, `--timeout SECS`, `--user NAME` | `expects`/`log` excluded from CLI |
| `put` | `SRC... DEST` (variadic src + positional dest) | — | `show_progress` excluded |
| `get` | `SRC... DEST` (variadic src + positional dest) | — | `show_progress` excluded |
| `login` | — | — | Opens interactive shell |
| `reboot` | — | `--hard / --no-hard`, `--wait / --no-wait`, `--timeout SECS` | |
| `install` | — | `--stage-only / --no-stage-only` | |
| `power` | `STATE` (optional positional) | — | `on`/`off`/omit to toggle |
| `ls` | `PATH` (optional positional, default `.`) | `--all / --no-all` | |
| `write-file` | `PATH` | `--data TEXT` (required), `--append / --no-append` | |
| `load` | `FILE` | `--name NAME` (required on an embedded host; defaults to the file stem on a Unix host), `--params` | |
