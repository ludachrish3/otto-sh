# Sessions and Periodic Tasks

*How-to guide.*

Run several stateful command streams on one host at once with named sessions,
drive interactive programs with send and expect, and run a command at a fixed
interval. To share one host connection across many tests, see
{doc}`../setup/host-scopes`.

## Named sessions

By default, `run` uses a single persistent shell session per host.
If you need to run commands concurrently on the *same* host while
preserving shell state in each stream, use
{meth}`~otto.host.host.Host.open_session`:

```{doctest}
>>> from otto.host import LocalHost
>>> host = LocalHost()
>>> async def parallel_sessions():
...     async with host.open_session("worker1") as s1, host.open_session("worker2") as s2:
...         await s1.run("cd /tmp")
...         await s2.run("cd /var")
...         r1 = (await s1.run("pwd")).only
...         r2 = (await s2.run("pwd")).only
...     return r1.output, r2.output
>>> run(parallel_sessions())
('/tmp', '/var')
```

Each named session maintains its own working directory, environment
variables, and shell state — independent of the default session and all
other named sessions.

(session-terminal)=

### Does the application see a terminal?

Some applications act differently when their input is not a terminal: a
plain `python3` prints no prompt when it reads a pipe. What a session gives
the commands it runs:

| Session | Input |
| --- | --- |
| ssh | a terminal, unless opened with `terminal=False` |
| local host, `open_session()` and an application shell constructed on the host | a terminal, unless opened with `terminal=False` |
| local host, `run()` and `exec()` | a pipe (`terminal=True` is refused) |
| telnet, console, container | a terminal |

```python
async with host.open_session("pipe", terminal=False) as pipe:
    await pipe.run("test -t 0 || echo pipe")  # pipe
```

The terminal an ssh, local or container session gives its programs is a
`dumb` one (`TERM=dumb`): no colour codes, cursor movement or redrawn prompts,
so a program such as Python 3.13's REPL prints plain lines that `expect` and an
application shell's prompt can match. Set `TERM` yourself (an application
shell's `env`) only for a program that needs a richer terminal, and match what
it then prints.

On a terminal a program may act as it does for a person: page its output,
colour it, or print a banner. Ask such a program not to (`git --no-pager`,
`--color=never`) or open the session with `terminal=False`. In a local
named session with a terminal, a line longer than the terminal's line limit
(4095 characters on Linux, 1023 on macOS) is refused before anything is
typed: by the session's `run()` (an `expects` answer included) and
`send()`, and by an app shell's `cmd()` and its launch line. Each line of a
several-line text is judged on its own, and so is each `send()`: a line
built up by several `send()` calls is not seen as one line. The check
counts a line even when the program in the foreground reads without the
terminal's line buffering, so send a long line to such a program through a
session opened with `terminal=False`. A session opened with
`terminal=False`, and the host's own `run()` and `exec()`, take a line of
any length.

A session keeps the mode it was opened with. An application shell
constructed on a host opens its session as `open_session(name)` does, so on
the local host it has a terminal.

### A name is one session at a time

Opening a name that a live session holds raises
{class}`~otto.host.errors.SessionNameInUseError`, a `ValueError`, whatever user or
mode is asked, and leaves nothing open. The message names the host and the
session. To get a session of that name, close the one that holds it: its
handle's `close()`, or `host.close()` when the handle is lost. Or open this
one under another name. Code that shares a session passes the handle; a
second `open_session` of the name does not hand out the first one.

The usual cause is a named session opened without `async with` and never
closed, on a host that several tests share: the next test's open of that name
is refused. Open it with `async with host.open_session(...)`, or close the
handle when done.

A session otto has found dead (a command or read met the end of its shell, or
a stop ended it) does not hold its name:
opening the name again closes the dead session and opens a new one. The old
handle is then stale: its `close()` leaves the new session alone, and using it
raises an error that says a newer session took the name. A handle used after
its own `close()` raises too, and leaves nothing open.

(session-one-call-at-a-time)=

### Calls made at once on one session

A session runs one call at a time. When several coroutines call one session
at once, each waits its turn, in the order the calls were made, and gets
its own command's output and status. This holds for the host's `run` (on its
default session), for `run` on one named session, for `send` and `expect`,
and for `cmd()` on one application shell, on every transport:

```{doctest}
>>> async def two_at_once():
...     first, second = await asyncio.gather(host.run("echo first"), host.run("echo second"))
...     return first.only.output, second.only.output
>>> run(two_at_once())
('first', 'second')
```

What one call holds the session for:

- A `run` given a list of commands is one call: its commands run one after
  the other, and no other caller's command runs between them.
- `run(user=...)` switches the user, runs its commands and switches back
  in one turn, so no other caller's command runs as that user.
- The `timeout` of a call counts from its turn, not from the moment it was
  made: time spent waiting for another call to end is not charged to it.
- `send` and `expect` are one call each. A `send` and the `expect` that reads
  its answer are two calls, so another caller's command can run between them;
  drive such a dialogue from one coroutine, or on a named session of its
  own. A `send` that answers a prompt of a command still running waits until
  that command ends; answer a command's prompts with its `expects` instead.
- In `as_user()`, the switch is one call and the switch back is another. The
  block between them holds nothing, so a call another coroutine makes on the
  same session during the block runs as the switched user.
- A `cmd()` still waiting when its application ends, or when its block
  leaves the application, is refused before anything is typed, as a line sent
  after that would be.

Calls on different sessions do not wait for each other. To run commands on
one host at the same time, use a named session per stream, or `exec`, which
on most hosts runs each command on a session of its own
({ref}`named-sessions-vs-exec`). On a console or an embedded host every
command shares one line, so `exec` waits its turn there too.

### Closing a session

`async with host.open_session(...)` closes the session when the block ends,
also when the block raises. To keep a session open past one block, await it
instead and close it yourself:

```python
mon = await host.open_session("monitor")
try:
    result = await mon.run("stat /tmp/file.bin")
finally:
    await mon.close()
```

A session you awaited can still be entered later:
`async with mon:` closes it at the end of that block.

(session-log-mode)=

### Log modes on a named session

A session can carry its own log mode. Open it with `log=` and every command
on it logs under that mode unless the call says otherwise. A chatty polling
session stays off the console while the interactive one on the same host
shows its commands:

```python
from otto.logger import LogMode

async with host.open_session("poll", log=LogMode.QUIET) as poll:
    await poll.run("cat /proc/loadavg")  # in verbose.log only
    await poll.run("uptime", log=LogMode.NORMAL)  # the call wins: on the console
```

A named session logs its `run`, its `send` and what its `expect` reads under
the first layer that sets a mode, nearest first: the command's own `log` (a
`ShellCommand`'s), the call's `log`, the session's `log`, the host's standing
`log`, then the run's default, as {ref}`log-mode-knob` defines. A `NEVER` on
any layer holds: on a host built with `log=LogMode.NEVER`, none of the three is
logged, dry run or live, whatever the session or the call sets, and a session
opened with `log=LogMode.NEVER` logs nothing a call can bring back. The
session's mode is set on the handle `open_session` returns, so the login hops
and the session-setup hook that run while it opens log as the host's sessions
do. `session.log` reads it back (`LogMode.DEFAULT` when it sets none).

A container host's named session does not compose the host's standing mode
yet (it takes the call's mode, then the session's, then the run's default);
the container's own `send` and `expect` (its default session, called on the
host) do, as every family's do.

(session-log-label)=

### Which session a log line came from

Each line a named session logs carries its name after the host's, so the log
shows which session typed a command or printed a line when several are open
on one host. A `run` on the session `monitor`
of `router1` logs:

```text
@router1/monitor   | stat /tmp/file.bin
@router1/monitor > |   File: /tmp/file.bin
```

The host's own `run` keeps `@router1` alone, so a search for `@router1` still
finds every line of the host. A session otto opens for itself (the `exec`
pool's, an application shell's own) logs under the host's name only.

(named-sessions-vs-exec)=
### When to use named sessions vs exec

| | Named session | `exec` |
| --- | --- | --- |
| Shell state | Persistent (per session) | Depends on the host: on most hosts nothing is shared with `run` or kept; on a console it starts from what `run` left; on a Zephyr board what it changes stays ({ref}`exec-session`) |
| Setup cost | One session, reused | Depends on the host ({ref}`host-exec-pool`) |
| Use case | Multi-step workflows in parallel | One-off independent commands |

What an `exec` shares with `run` is {ref}`exec-session`. The exec frame around
each command ({ref}`exec-frame`), how a session closes ({ref}`closing-a-session`)
and the hooks a new session transport implements ({ref}`session-transport-hooks`)
are in {doc}`exec-reference`.

## Send and expect

For interactive programs that don't follow a simple command/response
pattern, use {meth}`~otto.host.host.Host.send` and
{meth}`~otto.host.host.Host.expect`:

```python
# Drive an interactive Python REPL
await host.send("python3 -i -c ''\n")
await host.expect(r">>> ", timeout=5.0)
await host.send("print('otto_test')\n")
output = await host.expect(r">>> ", timeout=5.0)
assert "otto_test" in output
await host.send("exit()\n")
```

`send` writes raw text to the session; `expect` blocks until the given
regex pattern appears in the output stream (or the timeout expires).

A program with a prompt of its own (a database shell, a vendor CLI,
`python3`) is easier to drive with an application shell: declare its launch
command and prompt once on a class, then send each line with `cmd()` and get
back a result. See {doc}`drive-an-application`.

## Periodic tasks

To run a command at a fixed interval, pair `host.run(...)` with
`asyncio.sleep(...)` under `asyncio.gather` so execution and waiting overlap:

```python
import asyncio


async def poll_status(host):
    """Run 'uptime' every 10 seconds, gather with sleep."""
    results = await asyncio.gather(
        host.run(["uptime"]),
        asyncio.sleep(10.0),
        return_exceptions=True,
    )
    run_result = results[0]
    return run_result.only.output
```

The key insight is that `asyncio.gather` runs the command and the sleep
*concurrently* — so if the command takes 3 seconds and the interval is 10
seconds, the total wall time is 10 seconds (not 13).

### Multi-host polling

The monitor collector extends this pattern to poll multiple hosts
simultaneously:

```python
import asyncio


async def collect_from_all(hosts, interval_secs):
    """Collect metrics from all hosts, then sleep for the remainder."""
    results = await asyncio.gather(
        asyncio.sleep(interval_secs),
        *(host.run(["cat /proc/stat", "free -b"]) for host in hosts),
        return_exceptions=True,
    )
    # results[0] is the sleep (None)
    # results[1:] are the Results objects (one per host)
    return results[1:]
```

This ensures all hosts are polled at the same instant and the next
collection starts exactly `interval_secs` after the previous one.
