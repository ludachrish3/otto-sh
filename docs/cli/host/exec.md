# otto host exec

*Reference.*

Run one command on a host and exit with that command's own status, optionally
as another user, elevated, or with or without a terminal. To open an
interactive shell instead, see {doc}`login`.

## Synopsis

```text
Usage: otto host [host_id] exec [OPTIONS] {COMMAND}
```

```console
$ otto --lab example_lab host local exec "echo hello && uname -s"
INFO     @localhost   | echo hello && uname -s
INFO     @localhost > | hello
INFO     @localhost > | Linux

Output directory: /tmp/scratch-home/otto-xdir/host/20261207_043547_402_exec
```

otto logs the command it sends (the `|` lines) and each line of output (the
`>` lines) as the command runs. For a container host, these lines are logged
under the container, not under the host that runs Docker
({ref}`docker-exec-logging`). Each invocation writes its logs to a fresh output
directory, printed last.

## Arguments and options

| Name | Type | Default | Description |
| ---- | ---- | ------- | ----------- |
| `COMMAND` (argument, required) | text | none | One command, quoted as one argument. Join several steps the way the host's shell joins them, `&&` on a POSIX shell. |
| `--timeout SECS` | number, `>= 0` | `30.0` | Seconds before the command is abandoned. Pass `inf` for a deliberately unbounded command. |
| `--sudo` / `--no-sudo` | flag | `--no-sudo` | Elevate through the host's resolved mechanism (`sudo` or `su`). See [Elevating](#elevating). |
| `--user NAME` | text | the connection's own login | Run as this user: a login with its own credentials, or one reached through proxy hops. See [Running as another user](#running-as-another-user). |
| `--terminal` / `--no-terminal` | flag | unset | Run under a terminal, or insist on none. Unset means a terminal where the host offers one. See [With or without a terminal](#with-or-without-a-terminal). |
| `-h`, `--help` | flag | off | Print the help and exit. |

`exec --help` also lists `--install-completion` and `--show-completion`; they
install or print shell completion and do not affect the command.

## Quote the command as one argument

`exec` takes exactly one command argument. Quote the whole command so your
local shell passes it as one word:

```console
$ otto --lab bench1 host router1 exec "cd /tmp && ls -la"
```

An unquoted command splits into several arguments, and `exec` refuses it as a
usage error. Here `-r` is read as an option of `exec`:

```console
$ otto --lab example_lab host local exec uname -r
Usage: otto host [host_id] exec [OPTIONS] {COMMAND}
Try 'otto host [host_id] exec -h' for help.
╭─ Error ────────────────────────────────────────────────────────────────────────────────╮
│ No such option: -r                                                                     │
╰────────────────────────────────────────────────────────────────────────────────────────╯
```

`--` is accepted but does not lift the one-argument rule: `exec -- uname -r`
fails, and `exec -- 'uname -r'` works. Single quotes keep your local shell from
expanding `$VARS` and globs, so the host's shell sees them:

```console
$ otto --lab bench1 host router1 exec 'echo $HOME; ls /var/log/*.log'
```

## Exit status

`exec` exits with the command's own status, the way `ssh host cmd` does, so a
script can act on it:

```console
$ otto --lab example_lab host local exec "exit 42"
INFO     @localhost   | exit 42

Output directory: /tmp/scratch-home/otto-xdir/host/20261207_043551_951_exec
$ echo $?
42
```

A command that never returns a status, because it timed out or the connection
dropped, exits 255. This one runs out of its 1 s budget:

```console
$ otto --lab bench1 host router1 exec "sleep 5" --timeout 1
```

It prints `Command timed out after 1.0s` and exits 255. The full table is in
{ref}`host-exit-codes`. What a timed-out command reports, how its output and
exit code come back on each kind of host, and how long one command line can be
are on {ref}`the exec contract page <command-contract-exec>`.

## Running as another user

```console
$ otto --lab bench1 host router1 exec "whoami" --user root
```

`--user` names any login in the host's `creds`: one with its own password, or
one reached through proxy hops (`via`). On a unix host, a login with a direct
credential authenticates on an SSH connection of its own; any other login runs
in a pooled shell switched to that user. A container runs the command with
`docker exec -u`. Embedded and local hosts refuse `--user`. {doc}`families`
is the full declaration, and {ref}`host-exec-as` is the same rule from Python.
Whether `--user` works on your kind of host, and how otto becomes that user, is in
{doc}`users`: what otto did when run against simulated hosts, not yet measured on a real one.

## Elevating

```console
$ otto --lab bench1 host router1 exec "systemctl restart myapp" --sudo
```

`--sudo` elevates through whatever the host's userland resolved, `sudo` or
`su`, and types the password from the host's `creds` when the prompt appears.
On a host that elevates with sudo, the exact form otto types is the host's
`sudo_form` setting ({ref}`sudo-form`). On a container, `--sudo` runs the
command as root. A family that cannot elevate, such as an embedded target,
refuses and says so. A password the host rejects stops the command with
`password refused for <user> on <host>` instead of a second try; see
{ref}`elevation-policy`.

## With or without a terminal

```console
$ otto --lab bench1 host router1 exec "test -t 1 && echo terminal || echo pipe" --terminal
$ otto --lab bench1 host router1 exec "test -t 1 && echo terminal || echo pipe" --no-terminal
```

Without either flag the command runs under a terminal where the host offers
one, as `run` does, and nothing is refused. `--terminal` asks for a terminal,
and `--no-terminal` insists on none. A host that cannot give what you asked for
refuses and says why; `--no-terminal` is also refused when the call needs a
terminal, for a prompt to answer, an elevation or a switched user.

- Which host gives which mode, and what a command meets under a terminal, is in
  {ref}`terminal-switch`.
- Which shell runs the command on every kind of host is in
  {ref}`host-exec-on-sessions`.
- What changed in `exec` since 0.20 is in {ref}`exec-moving-from-0-20`.

## More examples

Run through a jump host, with a longer timeout:

```console
$ otto --lab bench1 host --hop jumpbox router1 exec "dmesg | tail -n 50" --timeout 60
```

Force the Telnet session for one command:

```console
$ otto --lab bench1 host --term telnet router1 exec "show version"
```

Preview the command without sending it:

```console
$ otto --lab bench1 -n host router1 exec "reboot"
```

Stop a script at the first failing step:

```bash
set -e
otto --lab bench1 host router1 exec "systemctl stop myapp"
otto --lab bench1 host router1 put ./myapp /opt/myapp/bin
otto --lab bench1 host router1 exec "systemctl start myapp"
```

## From Python

From an instruction or a test, `exec` is {meth}`~otto.host.host.BaseHost.exec`.
It takes the command positionally and every other argument by keyword, and
returns one `CommandResult`. The persistent-session counterpart is `run`, which
takes one command or a list and keeps shell state between them:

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

In an instruction, the same calls look like this:

```python
from otto.instructions import instruction
from otto.lab import get_host


@instruction()
async def restart_app():
    """Restart the app on router1 and show its status."""
    router = get_host("router1")
    await router.exec("systemctl restart myapp", sudo=True, timeout=60)
    status = await router.exec("systemctl is-active myapp")
    return status
```

Returning the result makes its exit status the instruction's exit status.

(log-modes)=

### Log modes

`host.run(...)`, and each `ShellCommand` inside it, accepts a `log` mode:
`normal`, `quiet` or `never`. It controls how that command's input and output
reach the console and the log files:

| Mode | Console and `console.log` | `verbose.log` |
| ---- | ------------------------- | ------------- |
| `normal` (the default) | shown | recorded |
| `quiet` | hidden | recorded |
| `never` | redacted | redacted |

`never` redacts the command's input and output from every log sink, session
diagnostics included. The mode governs command input and output only:
warnings, errors and other log records are never suppressed. An
instruction's own log messages follow the same rules as
{ref}`a test's <log-markup>`, including styling one with Rich markup.

### Upgrading from 0.15.0

The Python `exec` takes the command positionally and every other argument by
keyword. A 0.15.0 call that passes the timeout as a second positional argument
raises `TypeError`; pass `timeout=` by keyword.

## See also

- {doc}`login`: an interactive shell.
- {doc}`families`: what each host family does with `--user`.
- {doc}`capabilities/privilege`: elevation from Python.
- {doc}`connections`: `--hop`, `--term` and `--transfer`.
