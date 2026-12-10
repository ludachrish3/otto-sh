# otto host exec

*Reference.*

Run one command on a host from the command line, as another user or elevated,
with or without a terminal. To open an interactive shell instead, see
{doc}`login`.

```bash
otto --lab my_lab host router1 exec "uname -a"
```

The command is one argument: quote it (`otto --lab my_lab host test1 exec 'uname -r'`).
`--` is accepted but does not lift the one-argument rule: `exec -- uname -r`
fails, and `exec -- 'uname -r'` works. Steps join the way the host's shell
joins them — `&&` on a POSIX shell:

```bash
otto --lab my_lab host router1 exec "cd /tmp && ls -la"
```

otto shows the command and its output as it runs. Other host commands are
kept off the console by default ({ref}`log-mode-knob`), but `exec` runs the
command you typed, so it shows it whatever the run's default; a host whose
`log` is `"never"` still redacts it. For a container host they are logged under the container, not under the
host that runs docker ({ref}`docker-exec-logging`).
`exec` exits with the command's own status (see {ref}`host-exit-codes`).

## Running as another user

```bash
otto --lab my_lab host router1 exec "whoami" --user root
```

`--user` names any login the host's creds declare — one with its own
password, or one reached through proxy hops (`via`). What each host family
does with it is declared in {doc}`families`; the Python side of the same
rule is {ref}`host-exec-as`.
Whether `--user` works on your kind of host, and how otto becomes that user, is in
{doc}`users`: what otto did when run against simulated hosts, not yet measured on a real one.

## Elevating

```bash
otto --lab my_lab host router1 exec "systemctl restart foo" --sudo
```

`--sudo` elevates through whatever the host resolved (`sudo` or `su`); on a
container it runs the command as root. Families that cannot elevate refuse
and say so.

## With or without a terminal

```bash
otto --lab my_lab host router1 exec "test -t 1 && echo terminal || echo pipe" --terminal
otto --lab my_lab host router1 exec "test -t 1 && echo terminal || echo pipe" --no-terminal
```

Without either flag the command runs under a terminal where the host offers
one, as for `run`, and nothing is refused. `--terminal` asks for a terminal;
`--no-terminal` insists on none. A host that cannot give what is asked
refuses and says why. Which host gives which, and what a command meets under
a terminal, is in {ref}`terminal-switch`; which shell runs the command, on
every kind of host, is in {ref}`host-exec-on-sessions`; what changed since
0.20 is in {ref}`exec-moving-from-0-20`.

## `exec` options

```text
otto host <HOST_ID> exec [OPTIONS] COMMAND
```

| Option | Default | Description |
| ------ | ------- | ----------- |
| `COMMAND` | — | One shell command, quoted as one argument |
| `--timeout SECS` | `30.0` | Seconds before the command is abandoned. Must be `>= 0`; `inf` for a deliberately unbounded command |
| `--sudo / --no-sudo` | `--no-sudo` | Elevate |
| `--user NAME` | none | Run as this user; see {doc}`families` |
| `--terminal / --no-terminal` | unset | Run under a terminal, or insist on none; see {ref}`terminal-switch` |

A second positional argument is a usage error — `exec` takes one command.

What a timed-out command reports, how its output and exit code come back on
each kind of host, and how long one command line can be are on
{ref}`the exec contract page <command-contract-exec>`.

## From Python

```{doctest}
>>> from asyncio import run
>>> from otto.host import LocalHost
>>> host = LocalHost()
>>> result = run(host.run(["echo hello", "echo world"]))
>>> result.status
<Status.Success: 0>
>>> [cr.output for cr in result]
['hello', 'world']
```

(log-modes)=

### Log modes

`host.run(...)` — and each per-command `ShellCommand` inside it — accepts a
`log` mode: `default`, `normal`, `quiet`, or `never`. It controls how that command's I/O
reaches the console and the log files.

- `default` — inherit (the default): the command takes the mode of the next
  layer out, as described below.
- `normal` — the command and its output appear on the console and in every
  log file.
- `quiet` — keeps the command's I/O off the console; it is still recorded in
  `verbose.log`.
- `never` — redacts the I/O from every sink.

Left out or `default`, a command takes the host's `log` and, when the host sets none, the
run's default: `quiet`, or `normal` under `otto --show-commands`. A mode the
command sets wins over the host's, except that `never` on either always holds
({ref}`log-mode-knob`).

Warnings and errors are never suppressed by the log mode, whichever one you
pass.

An instruction's own log messages follow the same rules as
{ref}`a test's <log-markup>`, including styling one with Rich markup.

## Upgrading from 0.15.0 (Python callers)

The Python `exec` takes the command positionally and every other argument by
keyword. A 0.15.0 call that passes the timeout as a second positional
argument raises `TypeError`; pass `timeout=` by keyword.
