# Global options

*Reference.*

Every option the top-level `otto` command takes, the environment variable
behind each one, and where it goes on the command line. For every variable
otto reads, including those with no flag, see {doc}`environment-variables`.

## Where global options go

A global option belongs to `otto` itself, so it goes **before** the
subcommand. Options that belong to a subcommand, such as `--iterations` for
`otto test` or `--interval` for `otto monitor`, go after it.

```text
otto [GLOBAL OPTIONS] COMMAND [SUBCOMMAND] [COMMAND OPTIONS] [ARGS...]
```

```console
$ otto --lab my_lab --log-level debug test TestDevice
```

Put a global option after the subcommand and otto refuses the line with a
usage error (exit code 2) that says where the option goes:

```console
$ otto test --list-tests -x /tmp/x
Usage: otto test [OPTIONS] [NAMES...]...
Try 'otto test -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ No such option: -x. -x is a global option; global options go before the      │
│ subcommand: otto -x ... test                                                 │
╰──────────────────────────────────────────────────────────────────────────────╯
```

The same rule holds for `--lab`, `--dry-run`, `--xdir`, `--log-level` and every
other option on this page.

## Synopsis

```text
Usage: otto [OPTIONS] COMMAND [ARGS]...
```

`otto --help` (or `otto -h`) prints the full list. With no arguments, `otto`
prints the same help.

:::{admonition} Full `otto --help` output
:collapsible:
```text
 Usage: otto [OPTIONS] COMMAND [ARGS]...

 O.T.T.O. (Our Trusty Testing Orchestrator)

 To work on a project, add its project root to OTTOPATH: a list of
 project roots separated by the OS path separator (`:` on Linux/macOS, `;` on
 Windows), like PATH.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --lab                     -l                        LAB[+LAB...]        Name of lab(s) to        │
│                                                                         reserve and use; combine │
│                                                                         labs with '+'.           │
│                                                                         [env var: OTTO_LAB]      │
│ --include-projects        -I                        NAME[,NAME...]      Force these projects     │
│                                                                         ACTIVE for this          │
│                                                                         invocation (overrides    │
│                                                                         lab inference).          │
│ --exclude-projects        -E                        NAME[,NAME...]      Switch these projects    │
│                                                                         OFF for this invocation  │
│                                                                         (overrides lab           │
│                                                                         inference).              │
│ --xdir                    -x                        <path>              Directory in which to    │
│                                                                         store logs and artifacts │
│                                                                         (created if missing).    │
│                                                                         [env var: OTTO_XDIR]     │
│                                                                         [default:                │
│                                                                         ($OTTO_HOME/otto-xdir)]  │
│ --field                       --debug               <bool>              Install the field or the │
│                                                                         debug variant of each    │
│                                                                         product: a [[products]]  │
│                                                                         entry with `variant =    │
│                                                                         "field"` is used only    │
│                                                                         under --field, one with  │
│                                                                         `variant = "debug"` only │
│                                                                         under --debug, one       │
│                                                                         without under both.      │
│                                                                         [env var:                │
│                                                                         OTTO_FIELD_PRODUCTS]     │
│                                                                         [default: debug]         │
│ --log-days                                          <int range> [x>=0]  Number of days to retain │
│                                                                         logs.                    │
│                                                                         [env var: OTTO_LOG_DAYS] │
│                                                                         [default: 30]            │
│ --log-level                                         LOG LEVEL           Level at which to log:   │
│                                                                         DEBUG, INFO, WARNING,    │
│                                                                         WARN, ERROR, CRITICAL,   │
│                                                                         CRIT (any case).         │
│                                                                         [env var:                │
│                                                                         OTTO_LOG_LEVEL]          │
│                                                                         [default: INFO]          │
│ --rich-log-file               --no-rich-log-file    <bool>              Determines whether log   │
│                                                                         files have rich          │
│                                                                         formatting.              │
│                                                                         [env var: OTTO_LOG_RICH] │
│                                                                         [default:                │
│                                                                         no-rich-log-file]        │
│ --show-time               -t                        <bool>              Show per-line timestamps │
│                                                                         on the live console (log │
│                                                                         files are always         │
│                                                                         timestamped).            │
│ --lab-depth                                         <int range> [x>=0]  How many levels of the   │
│                                                                         --show-lab tree open     │
│                                                                         below the lab name: 1 =  │
│                                                                         host ids and kinds, 2 =  │
│                                                                         also each host's         │
│                                                                         address, transports and  │
│                                                                         products, and each link  │
│                                                                         (0 = all).               │
│                                                                         [default: 0]             │
│ --list-labs                                         <bool>              List the labs each       │
│                                                                         project applies to.      │
│ --show-lab                                          <bool>              Show specified lab       │
│                                                                         details.                 │
│ --list-hosts                                        <bool>              Show all valid host IDs. │
│ --list-products                                     <bool>              List the products the    │
│                                                                         projects declare; with   │
│                                                                         --lab, which hosts each  │
│                                                                         one lands on and what    │
│                                                                         was left out.            │
│ --list-tools                                        <bool>              List the dev tools the   │
│                                                                         projects declare; with   │
│                                                                         --lab, which hosts each  │
│                                                                         one lands on and what    │
│                                                                         was left out.            │
│ --dry-run                 -n                        <bool>              Preview what would be    │
│                                                                         executed without running │
│                                                                         commands on hosts.       │
│ --probe                                             <bool>              With --dry-run: open a   │
│                                                                         connection to each host  │
│                                                                         the command names and    │
│                                                                         report reachability. A   │
│                                                                         connection only — never  │
│                                                                         a command.               │
│ --version                                           <bool>              Show program version and │
│                                                                         exit.                    │
│ --holder                                            USERNAME            Check reservations as    │
│                                                                         USERNAME instead of the  │
│                                                                         current user. Use when a │
│                                                                         teammate has the shared  │
│                                                                         lab booked under their   │
│                                                                         name.                    │
│ --skip-reservation-check  -R                        <bool>              Bypass the reservation   │
│                                                                         check entirely. Intended │
│                                                                         only for emergencies     │
│                                                                         when the scheduler is    │
│                                                                         wrong or unreachable.    │
│ --install-completion                                <bool>              Install completion for   │
│                                                                         the current shell.       │
│ --show-completion                                   <bool>              Show completion for the  │
│                                                                         current shell, to copy   │
│                                                                         it or customize the      │
│                                                                         installation.            │
│ --help                    -h                        <bool>              Show this message and    │
│                                                                         exit.                    │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```
:::

## Options at a glance

When both a flag and its environment variable are set, the flag wins. An
environment variable set to the empty string counts as unset.

| Option | Value | Default | Env var | What it does |
| --- | --- | --- | --- | --- |
| `--lab`, `-l` | `LAB[+LAB...]` | none | `OTTO_LAB` | The lab or labs to reserve and use. Repeatable |
| `--include-projects`, `-I` | `NAME[,NAME...]` | none | | Force these projects active. Repeatable |
| `--exclude-projects`, `-E` | `NAME[,NAME...]` | none | | Switch these projects off. Repeatable |
| `--xdir`, `-x` | path | `$OTTO_HOME/otto-xdir` | `OTTO_XDIR` | Where run directories, logs and artifacts go |
| `--field` / `--debug` | flag pair | `--debug` | `OTTO_FIELD_PRODUCTS` | Which product variant to install |
| `--log-days` | integer, 0 or more | `30` | `OTTO_LOG_DAYS` | How many days of run directories to keep |
| `--log-level` | level name | `INFO` | `OTTO_LOG_LEVEL` | The console's log level |
| `--rich-log-file` / `--no-rich-log-file` | flag pair | `--no-rich-log-file` | `OTTO_LOG_RICH` | Rich formatting in log files |
| `--show-time`, `-t` | flag | off | | Timestamps on console log lines |
| `--dry-run`, `-n` | flag | off | | Validate and print what would run, then stop |
| `--probe` | flag | off | | With `--dry-run`, test each named host's connection |
| `--holder` | `USERNAME` | you | | Check reservations as another user |
| `--skip-reservation-check`, `-R` | flag | off | | Skip the reservation check |
| `--list-labs` | flag | | | List the labs each project applies to, then exit |
| `--list-hosts` | flag | | | List the hosts this run may target, then exit |
| `--show-lab` | flag | | | Print the lab as a tree, then exit |
| `--lab-depth` | integer, 0 or more | `0` (all) | | How deep the `--show-lab` tree opens |
| `--list-products` | flag | | | List declared products, then exit |
| `--list-tools` | flag | | | List declared dev tools, then exit |
| `--version` | flag | | | Print otto's version, then exit |
| `--install-completion` | flag | | | Install shell completion, then exit |
| `--show-completion` | flag | | | Print the completion script, then exit |
| `--help`, `-h` | flag | | | Print help, then exit |

## Choosing the lab and projects

`--lab`, `-l` *LAB[+LAB...]*
: The lab to load, reserve and run against. Combine several labs with `+`
  (`--lab tech1+overlay`); repeating the option adds more
  (`--lab a+b --lab c` selects `a`, `b` and `c`). An empty name, such as
  `a++b`, is a usage error. Most commands need a lab; without one they stop
  with `Error: Missing option '--lab' / '-l' (env var: 'OTTO_LAB'). See otto
  --list-labs.` and exit code 2. Set `OTTO_LAB` to stop typing it. How labs
  combine, and how to inspect one, is on {doc}`selecting-a-lab`.

`--include-projects`, `-I` *NAME[,NAME...]*
: Make these projects take part in this invocation even when the loaded labs
  would leave them out. Repeat the option or separate names with commas.

`--exclude-projects`, `-E` *NAME[,NAME...]*
: Switch these projects off for this invocation. A name in both `-I` and
  `-E`, or a name that matches no project, is a usage error (exit code 2).
  The full rules are on {doc}`projects`.

```console
$ otto --lab bench -E radio-fw run status
$ otto --lab bench -I radio-fw,radio-app run install
```

## Output and logging

`--xdir`, `-x` *PATH*
: The directory every run directory goes under, created if it is missing.
  Without it otto uses `OTTO_XDIR`, else `$OTTO_HOME/otto-xdir`
  (`~/.otto/otto-xdir` by default). The layout is on {doc}`output-directories`.

`--log-days` *DAYS*
: How many days of run directories to keep. At the start of a run otto
  deletes the run directories under the xdir that are older than this, and
  only those otto made itself. Defaults to `30`.

`--log-level` *LEVEL*
: The level of the messages the console shows: `DEBUG`, `INFO`, `WARNING`
  (or `WARN`), `ERROR` or `CRITICAL` (or `CRIT`), in any case. Any other value
  is a usage error (exit code 2). The run's `verbose.log` always has every
  record at `INFO` and above, and `DEBUG` too under `--log-level debug`.

`--rich-log-file` / `--no-rich-log-file`
: Whether the log files keep Rich's formatting (colors and styles). Off by
  default, so the files hold plain text.

`--show-time`, `-t`
: Start each console log line with a timestamp. Log files are always
  timestamped.

```console
$ otto --lab example_lab -t host local exec "echo hi"
[ 2026-12-07 04:35:20.595 ] INFO     @localhost   | echo hi
[ 2026-12-07 04:35:20.597 ] INFO     @localhost > | hi

Output directory: /home/you/.otto/otto-xdir/host/20261207_043520_576_exec
```

A level otto does not know is refused before anything runs:

```console
$ otto --log-level loud --lab example_lab --list-hosts
Usage: otto [OPTIONS] COMMAND [ARGS]...
Try 'otto -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ Invalid value for '--log-level' (env var: 'OTTO_LOG_LEVEL'): 'loud' is not a │
│ log level; choose from DEBUG, INFO, WARNING, WARN, ERROR, CRITICAL, CRIT     │
╰──────────────────────────────────────────────────────────────────────────────╯
```

## Product variants

`--field` / `--debug`
: Which variant of each product a run installs. A `[[products]]` entry with
  `variant = "field"` is used only under `--field`, one with
  `variant = "debug"` only under `--debug`, and one without a `variant` under
  both. The default is `--debug`. See {ref}`product-variants`.

```console
$ otto --lab bench --field run install
```

## Previewing a command

`--dry-run`, `-n`
: Parse the arguments, load the lab, resolve every host, link and tunnel the
  command names, print what would run, and exit 0 before the command does its
  work. No command runs on any device. See {doc}`dry-run`.

`--probe`
: With `--dry-run`, also open (and log in over) a connection to each host
  the command names and report whether it answered. It never runs a command.
  On its own, `--probe` is a usage error (exit code 2).

```console
$ otto --lab example_lab -n host example-device exec uptime
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will
         be contacted.
dry run: no command body was run and no device was contacted
  would run: otto host example-device exec uptime
  options:
    ProjectOptions: acme_message='hello from acme'
  lab: example_lab (2 hosts); references resolve: host 'example-device'

Output directory: /home/you/.otto/otto-xdir/host/20261207_043507_169_exec
```

The `options:` lines come from the project's registered options classes; a
project with none prints no `options:` line.

## Reservations

`--holder` *USERNAME*
: Check reservations as *USERNAME* instead of as you. Use it when a teammate
  has booked the shared lab under their name. TAB completes the user names
  the reservation backend knows.

`--skip-reservation-check`, `-R`
: Skip the reservation check entirely. Meant only for emergencies, when the
  scheduler is wrong or unreachable.

```console
$ otto --lab bench --holder alice test TestDevice
```

How the check works is on {doc}`reservation/index`.

## Inspecting the workspace and lab

These options print something and exit without running a subcommand. None of
them contacts a host.

`--list-labs`
: One panel per project, listing the labs that project applies to. It needs
  no `--lab`.

`--list-hosts`
: The host IDs this run may target in the loaded lab. Needs `--lab`.

`--show-lab`
: The loaded lab as a tree: each targetable host's ID, kind, address,
  transports and products, then the links among them. Needs `--lab`.

`--lab-depth` *N*
: How many levels of the `--show-lab` tree open below the lab name: `1`
  shows host IDs and kinds, `2` adds each host's details and the links, and
  `0` (the default) opens everything.

`--list-products`, `--list-tools`
: A table of the products or dev tools the projects declare. With `--lab`,
  the table shows which hosts each one lands on, and lists what was left out.

```console
$ otto --lab example_lab --show-lab --lab-depth 1
╭──────────────────────────────╮
│ lab example_lab              │
│ ├── example-device  UnixHost │
│ └── local  LocalHost         │
╰──────────────────────────────╯
```

What each listing shows is on {doc}`selecting-a-lab`.

## Version, completion and help

`--version`
: Print the installed version and exit.

  ```console
  $ otto --version
  otto version: %OTTO_VERSION%
  ```

`--install-completion`, `--show-completion`
: Install TAB completion for your current shell, or print the script so you
  can install it yourself. See {doc}`shell-completion`.

`--help`, `-h`
: Print help and exit. Every subcommand takes `-h` too.

## See also

- {doc}`environment-variables`: every variable otto reads.
- {doc}`selecting-a-lab`: combining labs and inspecting what a lab holds.
- {doc}`exit-codes`: what each exit code means.
- {doc}`dry-run`: what a dry run checks and prints.
