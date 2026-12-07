# Sessions and periodic tasks

*How-to guide.*

Open extra shell sessions on one host, each with its own working directory and
variables, drive a program by sending text and waiting for a pattern, and run a
command at a fixed interval. To share one host connection across many tests
instead, see {doc}`../setup/host-scopes`.

A **named session** is a shell on a host that you open under a name of your
choice, beside the one session that the host's own `run` uses. Each named
session keeps its own state, so several of them can run commands on the same
host at the same time without stepping on each other.

## Open a named session

Call {meth}`~otto.host.host.Host.open_session` with a name and enter the result
with `async with`. Inside the block, the session's `run` works like the host's
`run` and returns the same {class}`~otto.result.Results`:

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

Each named session keeps its own working directory, environment variables and
shell options, apart from the host's default session and from every other
named session. A session's `run` takes the same `expects=`, `timeout=`, `log=`
and `parse=` arguments as the host's `run` ({doc}`parse-command-output` covers
`parse=`).

The same code works on any host in a lab. In a test, take the host with
`get_host()` and open the session there:

```python
from otto.lab import get_host


async def test_log_grows_while_upgrading():
    router = get_host("router1")
    async with router.open_session("watch") as watch:
        before = (await watch.run("wc -l < /var/log/messages")).only
        await router.run("upgrade --now", timeout=300.0)
        after = (await watch.run("wc -l < /var/log/messages")).only
    assert int(after.output) > int(before.output)
```

## Close a session, even when a step fails

`async with host.open_session(...)` closes the session when the block ends,
also when the block raises. That is the safest way to open one, and the way to
make sure an extra session is gone when a test fails partway.

To keep a session open past one block, await `open_session` instead of
entering it, and close the session yourself in a `finally`:

```python
mon = await host.open_session("monitor")
try:
    result = await mon.run("stat /tmp/file.bin")
finally:
    await mon.close()
```

A session you awaited can still be entered later: `async with mon:` closes it
at the end of that block.

Closing the host (`await host.close()`) closes every named session it holds.
The end of an `open_context` block, a `run_command` or an `otto test` run
closes the hosts that connected in it ({doc}`../setup/host-scopes`).

## A name is one session at a time

Opening a name that a live session holds raises
{class}`~otto.host.errors.SessionNameInUseError`, a `ValueError`, whatever user
or mode you ask for, and opens nothing. The message names the host and the
session. To get a session of that name, close the one that holds it (its
handle's `close()`, or `host.close()` when the handle is lost), or open this
one under another name. A second `open_session` of the same name never hands
out the first session: code that shares a session passes the handle.

The usual cause is a named session that a test opened without `async with` and
never closed, on a host that several tests share: the next test's open of that
name is refused. Open the session with `async with host.open_session(...)`, or
close the handle when you are done with it.

A session that otto has found dead, because a command or a read met the end of
its shell or a stop ended it, does not hold its name. Opening the name again
closes the dead session and opens a new one. The old handle is then stale: its
`close()` leaves the new session alone, and any other use of it raises an error
that says a newer session took the name. A handle used after its own `close()`
raises too, and opens nothing.

(session-terminal)=

## Does the application see a terminal?

Some programs act differently when their input is not a terminal. A plain
`python3`, for example, prints no prompt when it reads a pipe. This table shows
what each kind of session gives the commands it runs:

| Session | Input |
| --- | --- |
| SSH | a terminal, unless opened with `terminal=False` |
| Local host, `open_session()`, and an application shell constructed on the host | a terminal, unless opened with `terminal=False` |
| Local host, `run()` and `exec()` | a pipe (`terminal=True` is refused) |
| Telnet, console, container | a terminal |

Pass `terminal=False` to open a session whose commands read a pipe:

```python
async with host.open_session("pipe", terminal=False) as pipe:
    result = (await pipe.run("test -t 0 || echo pipe")).only
    assert result.output == "pipe"
```

On a terminal, a program may act as it does for a person: page its output,
colour it, or print a banner. Ask such a program not to (`git --no-pager`,
`--color=never`), or open the session with `terminal=False`. A session keeps
the mode it was opened with. An application shell constructed on a host opens
its session the way `open_session(name)` does, so on the local host it has a
terminal.

### Long lines on a local terminal session

In a local named session that has a terminal, a line longer than the
terminal's line limit (4095 characters on Linux, 1023 on macOS) is refused
before anything is typed. The check applies to the session's `run()` (an
`expects` answer included) and `send()`, and to an application shell's
`cmd()` and its launch line.

- Each line of a text that spans several lines is judged on its own.
- Each `send()` is judged on its own: a line built up by several `send()`
  calls is not seen as one line.
- The check counts a line even when the program in the foreground reads
  without the terminal's line buffering. Send a long line to such a program
  through a session opened with `terminal=False`.

A session opened with `terminal=False`, and the host's own `run()` and
`exec()`, take a line of any length.

## Logging

### Log modes on a named session

A named session logs its `run`, its `send` and what its `expect` reads under
the same mode the host's own `run` would use: the command's own `log` (a
`ShellCommand`'s) when it sets one, otherwise the call's `log`, combined with
the host's standing `log` as {ref}`log-mode-knob` defines. On a host built with
`log=LogMode.NEVER`, none of the three is logged, in a dry run or a live one.
On a `QUIET` host they stay off the console.

A container host's named session does not combine the host's standing mode
yet. The container's own `send` and `expect` (its default session, called on
the host) do, as every other host family's do.

### Which session a log line came from

Each line a named session logs carries the session's name after the host's,
so you can tell which session typed a command or printed a line when several
are open on one host. A `run` on the session `monitor` of `router1` logs:

```text
@router1/monitor   | stat /tmp/file.bin
@router1/monitor > |   File: /tmp/file.bin
```

The host's own `run` logs under `@router1` alone, so a search for `@router1`
still finds every line of the host. A session that otto opens for itself (the
`exec` pool's, or an application shell's own) logs under the host's name only.

(named-sessions-vs-exec)=

## Choose between a named session and `exec`

Both let you run commands beside the host's default session. Pick by whether
the commands need to share state:

| | Named session | `exec` |
| --- | --- | --- |
| Shell state | Kept, per session | Depends on the host: on most hosts nothing is shared with `run` or kept; on a console it starts from what `run` left; on a Zephyr board what it changes stays ({ref}`exec-session`) |
| Setup cost | One session, reused | Depends on the host ({ref}`host-exec-pool`) |
| Good for | Multi-step workflows that run in parallel | One-off, independent commands |

What an `exec` shares with `run` is in {ref}`exec-session`. The frame otto
wraps around each `exec` ({ref}`exec-frame`), how a session closes
({ref}`closing-a-session`) and the hooks a new session transport implements
({ref}`session-transport-hooks`) are in {doc}`exec-reference`.

## Send text and wait for a pattern

For a program that does not follow a simple command-and-response pattern, use
`send` and `expect`, on a host ({meth}`~otto.host.host.Host.send`,
{meth}`~otto.host.host.Host.expect`) or on a named session:

- `send(text)` writes `text` to the session as it is, without waiting for
  anything. Include the line end yourself (`"\n"`). A `SecretStr`, such as a
  password that answers a prompt, is the exception: it is sent as its value
  followed by a line end, and is never logged in clear.
- `expect(pattern, timeout=...)` waits until `pattern` (a string, read as a
  regular expression, or a compiled pattern) appears in the session's output,
  and returns everything it read up to and including the match. When the
  pattern does not appear within `timeout` seconds (30 by default), it raises
  `asyncio.TimeoutError`.

This example starts the Python REPL in a named session, asks it a question and
waits for the next prompt:

```{doctest}
>>> async def ask_python():
...     host = LocalHost()
...     try:
...         async with host.open_session("repl") as repl:
...             await repl.send("python3 -i -q\n")
...             await repl.expect(r">>> ", timeout=10.0)
...             await repl.send("print(6 * 7)\n")
...             answer = await repl.expect(r">>> ", timeout=10.0)
...             await repl.send("exit()\n")
...         return "42" in answer
...     finally:
...         await host.close()
>>> run(ask_python())
True
```

The text that `expect` returns can include the terminal's echo of what you
sent, line ends written as `\r\n`, and the prompt itself. Test it with `in` or
a regular expression rather than comparing it whole.

Under a dry run, `send` logs the text it would have written and writes
nothing, and `expect` raises {class}`~otto.result.CommandNotRunError`, since
no command ran for a pattern to match ({doc}`dry-run-contract`).

A program with a prompt of its own (a database shell, a vendor CLI,
`python3`) is easier to drive with an application shell: declare its launch
command and prompt once on a class, then send each line with `cmd()` and get
back a result whose `output` holds only the program's answer. See
{doc}`drive-an-application`.

## Run a command at a fixed interval

To run a command every few seconds, await the command and an
`asyncio.sleep()` together with `asyncio.gather`, so the command runs while
the interval counts down:

```python
import asyncio

from otto.host import Host


async def poll_uptime(host: Host, *, interval: float = 10.0, count: int = 6) -> list[str]:
    """Run `uptime` every `interval` seconds, `count` times."""
    samples = []
    for _ in range(count):
        result, _ = await asyncio.gather(host.exec("uptime"), asyncio.sleep(interval))
        samples.append(result.output)
    return samples
```

Because the command and the sleep run at the same time, a command that takes
3 seconds on a 10-second interval still starts a new sample every 10 seconds,
not every 13. A command that takes longer than the interval delays the next
sample until it finishes.

### Poll several hosts on the same tick

Put one command per host into the same `gather` as the sleep, so every host is
sampled at the same moment and each tick starts `interval` seconds after the
last one:

```python
import asyncio

from otto.host import Host


async def sample_all(hosts: list[Host], *, interval: float) -> dict[str, object]:
    """Read CPU and memory counters from every host, then wait out the interval."""
    _, *results = await asyncio.gather(
        asyncio.sleep(interval),
        *(host.run(["cat /proc/stat", "free -b"]) for host in hosts),
        return_exceptions=True,
    )
    return {host.id: result for host, result in zip(hosts, results)}
```

With `return_exceptions=True`, a host that fails contributes its exception as
its value instead of cancelling the other hosts' commands, so check each value
with `isinstance(value, BaseException)` before you read it. To run the same
command on every host in the lab without writing the `gather` yourself, use
`run_on_all_hosts` or `do_for_all_hosts` ({doc}`async-patterns`).
