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

A session keeps the mode it was opened with: asking for the same name in
the other mode is refused. An application shell constructed on a host opens
its session as `open_session(name)` does, so on the local host it has a
terminal.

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

### Log modes on a named session

A named session logs its `run`, its `send` and what its `expect` reads under
the mode the host's own `run` would: the command's own `log` (a
`ShellCommand`'s) when it sets one, otherwise the call's `log`, composed with
the host's standing `log` as {ref}`log-mode-knob` defines. On a host built
with `log=LogMode.NEVER`, then, none of the three is logged, dry run or live;
on a `QUIET` host they stay off the console. A container host's named session
does not compose the standing mode yet; the container's own `send` and
`expect` (its default session, called on the host) do, as every family's do.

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

### AppShell: a higher-level REPL wrapper

Hand-rolling `send`/`expect` works, but for a REPL you drive more than
once — mysql, a vendor CLI, `python3` — wrapping the same loop in an
{class}`~otto.host.app_shell.AppShell` subclass is more ergonomic: declare
the launch command and the prompt once, then call
{meth}`~otto.host.app_shell.AppShell.cmd` for each line and get back a
{class}`~otto.result.ShellResult` instead of a raw string. Its `output` is
what the app printed between your line and its next prompt, made the way a
`run()`'s `output` is ({ref}`the command output contract <command-output-contract>`):
one trailing line end is removed, and everything else, colour sequences
included, is kept:

```{doctest}
>>> import re
>>> from otto import AppShell
>>> from otto.host import LocalHost
>>> class PyRepl(AppShell):
...     """The stock CPython REPL as an AppShell."""
...     launch = "python3 -u -i"
...     prompt = re.compile(r">>> \Z")
...     quit_cmd = "exit()"
>>> async def repl_demo():
...     appshell_host = LocalHost()
...     try:
...         async with PyRepl(appshell_host) as py:
...             result = await py.cmd("print('otto_test')")
...             return result.output
...     finally:
...         await appshell_host.close()
>>> run(repl_demo())
'otto_test'
```

`cmd()` also takes a `parse=` argument — a {class}`~otto.host.app_shell.Parsed`
subclass, a `list[Parsed]`, or a plain callable — that turns the answer into a
typed object in `result.parsed`, while `result.output` keeps the text, with
composite REPL output ("a bordered table *and* its trailing stats line", say)
parsed recursively into nested objects. A named session's `run`, and the
host's `run` and `exec`, take the same `parse=`: {doc}`parse-command-output`
shows each form. See `otto.examples.app_shell`
(`src/otto/examples/app_shell.py`) for a full worked example, including
nested parsing.

Constructing the class on a host or on a session reaches the same shell state machine:

- On a host (`PyRepl(host)`, used above) — provisions a
  dedicated, auto-named session, optionally switches user first (`user=`,
  login-proxying if that cred is proxied — see
  {doc}`Login proxies <extending-backends>`), launches the shell, and
  tears the session down again on exit.
- On a session (`PyRepl(session)`) — layers onto
  a `HostSession` you already have open (e.g. one from
  {meth}`~otto.host.host.Host.open_session`), leaving it open for reuse once
  the shell exits:

  ```python
  session = await host.open_session("db")
  async with PyRepl(session) as py:
      ...
  # session is still open here — the shell doesn't close what it didn't open
  ```

While a shell is attached (on either kind of target), the session's sentinel-framed
{meth}`~otto.host.session.HostSession.run` raises
{class}`~otto.host.app_shell.AppShellActiveError` — the command frame must
never be typed into the app itself. Raw `send`/`expect` stay available for
power users, so the low-level pattern above is still there when a REPL's
quirks don't fit the `AppShell` mold.

#### Arguments and environment

Give the application its arguments with `args` and its environment with
`env`, on the class or when you construct it:

```python
class MySql(AppShell):
    launch = "mysql"
    args = ["--pager=cat"]
    prompt = re.compile(r"mysql> \Z")
    quit_cmd = "quit"


async with MySql(session, args=["--database", "my db"], env={"LANG": "C"}) as sql:
    ...
```

On a bash or ash session this types
`LANG=C mysql --pager=cat --database 'my db'`. otto quotes each value and
each argument for the session's shell, so a space, a quote or a `$` reaches
the application as you wrote it.

- The constructor's `args` come after the class's. The constructor's `env`
  is merged over the class's: a name in both takes the constructor's value.
  The class attributes are never changed.
- `launch` is typed as written, and can still hold arguments of its own.
- The environment is set for the first command word of `launch` only. A
  `launch` of `cd /srv && app` gives it to `cd`, not to `app`.
- A session whose shell is not a POSIX shell (a Zephyr console, say) cannot
  quote. It refuses any `env`, and any argument that would need quoting, with
  {class}`~otto.host.errors.UnsupportedOptionError`, before anything is
  typed. Plain arguments are joined with spaces.
- Every session refuses an `env` name that is not a shell variable name, a
  line break in a value or an argument, and `args` given as one string
  instead of a list.
- Values are plain strings. A secret value (`SecretStr`) in `env` is not
  supported yet and is refused with `TypeError` when you create the shell.

#### A prompt is one line

The prompt is matched in the line being read, so a `prompt` pattern cannot
span lines. A pattern that holds a line break (the character itself, or `\n`
or `\r` outside a `[^...]` class) is refused with a `TypeError` where the
class is defined:

```text
TypeError: Bad.prompt 'done\\n> \\Z' holds a line break; a prompt is matched in the line being read, so write the part after the last line break (for example r'> \Z')
```

Write the part of the pattern after the last line break: `r"> \Z"` in place
of `r"done\n> \Z"`. The pattern is tried against the line being read alone,
so one that needs the line break before the prompt in a way the check cannot
see (through `\s`, an escape such as `\x0a`, or a negated class such as
`[^>]`) is accepted but never matches. A `prompt` that defines a group named
`sentinel`, `newline` or `expect_` and a number is refused with a `TypeError`
in the same place, since otto's own read uses those names: rename the group.

#### Answering a question the application asks

When the line makes the application ask something before it prompts again,
pass `expects=`: a `(pattern, answer)` pair, or a list of them, matched in
the output as {meth}`~otto.host.host.BaseHost.run` matches its own. The
answer is written when the pattern matches; end it with `\n` when the application reads a whole line.
The question stays in `output`:

```{doctest}
>>> async def answer_demo():
...     appshell_host = LocalHost()
...     try:
...         async with PyRepl(appshell_host) as py:
...             asked = await py.cmd(
...                 "answer = input('Delete it? [y/n] ')",
...                 expects=(r"\[y/n\] ", "y\n"),
...             )
...             said = await py.cmd("print(answer)")
...             return asked.output, said.output
...     finally:
...         await appshell_host.close()
>>> run(answer_demo())
('Delete it? [y/n] ', 'y')
```

#### What a `cmd()` logs

A `cmd()` is logged like a command: its line once, as a command line, then
each line the application prints as it arrives, not all at once when the
prompt comes back. The terminal's echo of your line and the prompt are not
logged, and neither is in `output`. On a session that reads a pipe rather
than a terminal there is no echo, so a first line that happens to equal your
line is the application's own output and stays in `output`. A `cmd()` that
times out, is cancelled or fails keeps in the log every complete line it had
read. The launch is logged the same way: the application's banner as it
arrives, its prompt line not at all.

`cmd()` takes `log=`, with the same modes as `run`
({ref}`the log modes <log-modes>`).

(appshell-launch-errors)=

#### What a launch can raise

Entering either entry point launches the app, which can fail in two ways:

- {class}`~otto.host.app_shell.AppShellLaunchError`: the launch command
  ended before the app's prompt appeared (the app is not installed, its
  arguments are wrong, it refused the credentials). It is raised at once,
  without waiting out the timeout. `launch` is the line that was typed,
  `retcode` the status it ended with, and `output` everything it printed. The
  session is back at its shell, so `run()` works on it again. It is not a
  `TimeoutError`: a handler written as `except TimeoutError` does not catch
  it (`except OttoError` does).
- {class}`~otto.host.app_shell.AppShellTimeoutError`: neither the prompt nor
  the end of the launch arrived in time (the `prompt` pattern does not match
  what the app prints, the app hangs, the launch line is incomplete). The
  message shows the last lines read, which is usually enough to fix a wrong
  `prompt`. The session is stopped before the error is raised: it is either
  back at its shell or marked dead. On a session without a terminal, the
  message also says that an application that prompts only on a terminal
  needs a session opened with `terminal=True` ({ref}`session-terminal`).

```python
from otto.host.app_shell import AppShellLaunchError

try:
    async with PyRepl(session) as py:
        ...
except AppShellLaunchError as e:
    print(e.retcode, e.output)  # e.g. 127, "bash: python3: command not found"
```

A failed launch is reported at once on sessions whose shell is bash or ash
(ssh, telnet, console, local and container sessions). A Zephyr session, a
raw landing, and a custom command frame that has not set
{attr}`~otto.host.command_frame.CommandFrame.reads_frame_before_running` wait
for the prompt alone, so there a failed launch is still reported as an
`AppShellTimeoutError`, whose message says that the session cannot tell a
failed launch from a slow one.

The launch must run in the foreground. A launch such as `app &` ends at once
with status 0, so it is reported as an `AppShellLaunchError`, and the
background job may go on writing to the session.

(appshell-cmd-errors)=

#### What a `cmd()` can raise

If the app has exited (it crashed, or a line such as its own quit command
ended it), `cmd()` raises {class}`~otto.host.app_shell.AppShellExitedError`
at once, status 0 included. `command` is the line that was sent, `retcode`
the status the app ended with (128+N when a signal killed it), and `output`
what it printed before it ended. It is not a `TimeoutError`: a handler
written as `except TimeoutError` does not catch it (`except OttoError` does).

```python
from otto.host.app_shell import AppShellExitedError

async with PyRepl(session) as py:
    try:
        await py.cmd("import sys; sys.exit(3)")
    except AppShellExitedError as e:
        print(e.retcode)  # 3
```

After that, every `cmd()` on the same shell raises the same error and sends
nothing; how leaving the block then treats the application is in
{ref}`appshell-cmd-leave`. `run()` is still refused inside the block, so
leave the block first. {class}`~otto.host.app_shell.AppShellTimeoutError` still means
the prompt did not come back while the app was running.

This is detected on the same sessions that
{ref}`detect a failed launch <appshell-launch-errors>`; elsewhere a `cmd()` on an
app that has exited still times out. Its limits:

- When the app died on its own between two calls, the next `cmd()` is still
  typed, and the session's shell runs that line before the error is raised.
- A `prompt` pattern that is not anchored can match the app's last output, so
  the error arrives one `cmd()` later.
- A launch written as `exec app`, and an app killed by an interrupt, are not
  detected: there a `cmd()` still times out or loses the session (an
  `exec app` ends the shell with the app, so the session's connection is
  lost).

(appshell-cmd-leave)=

#### Timeouts, and the state a `cmd()` leaves

`cmd()` waits for the prompt for its `timeout=`, in seconds; without one it
waits for the `timeout=` given when the shell was entered (as
`timeout=` to the constructor), else for the class's
`cmd_timeout`, 30 seconds unless the class sets its own. The timeout covers
writing the line as well as waiting for the prompt.

Leaving the `async with` block normally types the class's `quit_cmd` and
waits until the session's shell answers again. When a `cmd()` did not end at
its prompt (it timed out, was cancelled, a log callback raised, or anything
else failed after the line was typed), leaving the block interrupts the
application instead and confirms the session's shell; the quit command is
never typed into an application in an unknown state. When the application is
known to have exited ({ref}`appshell-cmd-errors`), nothing is typed at all. A
line refused before it is typed (an answer a terminal would cut, for example)
leaves the application as it was, and the next `cmd()` works.

After a `cmd()` that timed out or failed, the next `cmd()` is typed as it
is: nothing interrupts or checks the application in between, so its line
reaches whatever state the earlier line left, and its `output` can begin with
the rest of the earlier reply. After a cancelled `cmd()`, the next use of the
session first interrupts what runs in it and confirms the session's shell,
as after a cancelled `send`. In every case, leaving the block is what
interrupts the application and confirms the shell.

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
