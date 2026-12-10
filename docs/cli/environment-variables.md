# Environment variables

*Reference.*

Every environment variable otto reads, what each one does, and the global
option it backs. For the options themselves, see {doc}`global-options`.

Set a variable once in your shell profile and every `otto` command picks it
up. Where a variable backs a flag, the flag wins when you give both, and an
empty value (`OTTO_LAB=`) counts as unset.

```console
$ export OTTOPATH=/work/acme
$ export OTTO_LAB=example_lab
$ otto --list-hosts

• example-device
• local
```

A project can give its own options a variable too. Those belong to the
project, not to otto, and are not listed here ({ref}`option-value-sources`).

## Variables that back a global option

| Variable | Backs | Default | Value |
| --- | --- | --- | --- |
| `OTTO_LAB` | `--lab`, `-l` | none | One lab, or several combined with `+` (`tech1+overlay`) |
| `OTTO_XDIR` | `--xdir`, `-x` | `$OTTO_HOME/otto-xdir` | A directory; created if missing |
| `OTTO_FIELD_PRODUCTS` | `--field` / `--debug` | debug | A boolean: `1`, `true`, `yes` or `on` selects `--field` |
| `OTTO_LOG_DAYS` | `--log-days` | `30` | A whole number of days, 0 or more |
| `OTTO_LOG_LEVEL` | `--log-level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `WARN`, `ERROR`, `CRITICAL` or `CRIT`, in any case |
| `OTTO_LOG_RICH` | `--rich-log-file` | off | A boolean |

A value otto cannot parse stops the command before it runs. A bad
`OTTO_LOG_LEVEL` is a usage error (exit code 2); a bad number in
`OTTO_LOG_DAYS` fails when otto reads its environment at startup (exit code 1):

```console
$ OTTO_LOG_DAYS=abc otto --lab example_lab --list-hosts
error: 1 validation error for OttoEnvSettings
log_days
  Input should be a valid integer, unable to parse string as an integer [type=int_parsing, input_value='abc', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/int_parsing
```

## Variables with no flag

### `OTTOPATH`

The project roots otto works with, separated like `PATH`: `:` on Linux and
macOS, `;` on Windows. otto finds projects only through `OTTOPATH`, never
through the current directory, so set it before running a command that needs
a project. Every root it names must exist.

```console
$ export OTTOPATH=/work/acme:/work/radio-fw
```

```console
$ OTTOPATH=/nonexist otto --list-labs
error: Path /nonexist does not exist
```

```console
$ unset OTTOPATH
$ cd /tmp
$ otto --list-labs
error: no otto project found: OTTOPATH is unset and /tmp is not a project root (otto finds projects only through OTTOPATH, never the current directory); set OTTOPATH to your project root, the directory holding .otto/settings.toml
```

See [Projects, project roots and OTTOPATH](../overview.md#projects-project-roots-and-ottopath).

### `OTTO_HOME`

otto's user-level home, `~/.otto` by default. It holds your user settings
file (`settings.toml`), one workspace home per `OTTOPATH` set, and
`otto-xdir/`, the default place runs write to. Set it to move all of that at
once. See {doc}`workspace-home`.

```console
$ OTTO_HOME=/tmp/ottohome otto cache info
cache: on (default)
home: /tmp/ottohome (from $OTTO_HOME)
```

### `OTTO_TEARDOWN_DEADLINE`

How many seconds an interrupted command's cleanup may run before otto
abandons it. Defaults to `10`; any number is accepted, fractions included.
Pressing Ctrl+C a second time abandons the cleanup sooner. The same deadline
bounds a timed `otto monitor` run's cleanup after it has written its export
(see [When the clock starts](monitor/live.md#when-the-clock-starts)). A
cleanup the deadline abandons logs a warning that names this variable. otto
reads it when a run is prepared: by the CLI, by `open_context`, and by
library `run_tests`. See {doc}`../architecture/lifecycle`.

```console
$ OTTO_TEARDOWN_DEADLINE=30 otto --lab bench run install
```

### `OTTO_INIT_TIMEOUT`

How many seconds a newly opened shell has to answer otto's readiness check,
for every host that sets no `init_timeout` of its own. It replaces the
default of 10 seconds (15 on an embedded host). The value must be a number
greater than 0; anything else stops the command:

```console
$ OTTO_INIT_TIMEOUT=-1 otto --lab example_lab host local exec true
error: OTTO_INIT_TIMEOUT='-1' is not a number of seconds greater than 0
```

A script that starts otto with otto's own variables stripped out still passes
this one through, because it describes the machine rather than a project. What
the variable accepts and what overrides it is under
[Shell readiness timeout](../configuration/host-options.md#shell-readiness-timeout).

### `OTTO_SSH_DEBUG`

asyncssh's debug level, `1`, `2` or `3`. A valid value also lowers otto's
floor for the `asyncssh` logger to `DEBUG`, so run with `--log-level DEBUG`
to see it. Level `2` prints the key-exchange, host-key, cipher and MAC lists
each side offered and chose. Level `3` logs raw packets, **passwords
included**, and otto warns once when you use it. Any other value is ignored
with a warning. See [Legacy SSH servers](../configuration/settings.md#legacy-ssh-servers).

```console
$ OTTO_SSH_DEBUG=2 otto --log-level DEBUG --lab bench host router1 exec true
```

### `OTTO_COMPOSE_SUFFIX`

The last part of the Docker Compose project names otto gives its
deployments, such as `<lab>-<usecase>-<suffix>`. It defaults to your user
name, so two people's stacks on one Docker host do not collide. Set it to run
two stacks of your own side by side. Compose project names are lower case,
so otto lowers it. See {doc}`docker/use-cases`.

```console
$ OTTO_COMPOSE_SUFFIX=ci42 otto --lab bench docker compose up smoke
```

### `OTTO_COMPLETION_HOST_TIMEOUT`

How many seconds a TAB waits for the lab sources to list their hosts when
the completion cache has to be rebuilt. Defaults to `2`. Raise it for a host
source that is slow rather than broken; a value that is not a number greater
than 0 is ignored. See {doc}`shell-completion`.

## Variables otto sets or reads from your environment

### `COLUMNS`

The width otto renders its help, tables and console log lines at. Log files
always render at a fixed width, whatever `COLUMNS` is.

If you set `COLUMNS` to a positive whole number, otto keeps it. Otherwise the
`otto` command sets it for its own run:

- to your terminal's width at launch, when standard output is redirected but
  standard input or standard error is still a terminal;
- to `200` when no terminal is attached at all.

A value that is not a positive whole number is dropped. Every process the CLI
starts inherits the value, including the tests `otto test` runs in-process; to
keep 80 columns in your own tests, set `COLUMNS=80`. Importing otto as a
library leaves `COLUMNS` alone, and an interactive login on a remote host still
follows your real terminal's size.

A narrow width folds table cells onto more lines instead of cutting them off
with "…" (a space at a fold, or a double-width character in a narrow cell, can
still be lost). A path otto prints on its own line is never wrapped.

One exception: when output is forced to a terminal and `TERM` is `dumb` or
`unknown`, Rich renders 80 columns unless `LINES` is also set to a number. The
variables that force terminal output are `FORCE_COLOR` and `TTY_COMPATIBLE=1`,
and, for otto's help and error output, `PY_COLORS` and `GITHUB_ACTIONS`.

```console
$ COLUMNS=120 otto --lab bench --list-products > products.txt
```

### `PYDANTIC_DISABLE_PLUGINS`

pydantic's own switch. The `otto` command sets it to `__all__` when you have
not set it, because otto uses no pydantic plugins, and looking for them opens
a file in every installed package the first time a model is built (a network
round trip each when the virtual environment is on NFS). It applies to the
whole process, including the tests `otto test` runs in-process, and every
process otto starts inherits it. To use pydantic plugins, set it to the empty
string (`PYDANTIC_DISABLE_PLUGINS=`); otto keeps any value you set. Importing
otto as a library leaves it alone.

### `PYTHONPYCACHEPREFIX`

Python's own setting for where bytecode goes. otto's pytest sessions write
their bytecode under the workspace home's `pycache/` unless you set this, in
which case they use your prefix. See {doc}`workspace-home`.

### `TERM`

The terminal type otto asks for when it opens an interactive login on a host.
When `TERM` is unset, otto asks for `xterm`.

### `LOGNAME`, `USER`, `LNAME`, `USERNAME`

Where otto gets the name it labels your work with: a reservation holder, the
default `OTTO_COMPOSE_SUFFIX`, and the tester recorded with coverage. otto
takes the first of these that is set, then your account's name, then `anon`.
This label never decides which account a shell logs in as.

## Variables your configuration names

Some settings name an environment variable for otto to read, so a secret
stays out of your files. For example, a NetBox inventory reads its API token
from the variable its configuration names, and a Docker use case can pass
variables from your environment into a container. Those variables are yours to
name; see {doc}`../configuration/inventory` and {doc}`docker/use-cases`.

## Every variable in the `command` file

Each run directory holds a `command` file that records how the run started,
with every otto variable that was set (`OTTOPATH` and each `OTTO_*` name)
written first. Values otto cannot tell are not secrets are written as
`<hidden>`. See {ref}`run-directory-files`.

```text
OTTOPATH=/work/acme OTTO_HOME=/home/you/.otto OTTO_LAB=example_lab otto host local exec 'exit 7'
```

## See also

- {doc}`global-options`: the flags these variables back.
- {doc}`workspace-home`: what lives under `OTTO_HOME`.
- {doc}`output-directories`: where `OTTO_XDIR` runs go.
