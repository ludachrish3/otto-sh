# Drive an interactive application

*How-to guide.*

Drive a program that has a prompt of its own (a database shell, a vendor CLI,
`python3`) from a test: start it, type a line, get back what it printed, typed
into objects if you like, then quit it and read the status it ended with. An
{class}`~otto.host.app_shell.AppShell` subclass declares the program once; for
a program with no prompt to wait for, type text and wait for a pattern
yourself with `send` and `expect` ({doc}`sessions`).

## Drive an application in a few lines

Declare the launch command, the prompt and the quit line on a class, enter it
with `async with` on a host, and call
{meth}`~otto.host.app_shell.AppShell.cmd` for each line. The example runs on
the machine otto runs on (`LocalHost`); `run(...)` on its last line is the
runner these pages use for an example's coroutine (see below for a test and
a script):

```{doctest}
>>> import re
>>> from otto import AppShell, Parsed
>>> from otto.host import LocalHost
>>> class Version(Parsed):
...     pattern = re.compile(r"(?P<major>\d+)\.(?P<minor>\d+)")
...     major: int
...     minor: int
>>> class PyRepl(AppShell):
...     """The stock CPython REPL as an AppShell."""
...     launch = "python3 -u -i"
...     prompt = re.compile(r">>> \Z")
...     quit_cmd = "exit()"
>>> async def repl_demo():
...     appshell_host = LocalHost()
...     try:
...         async with PyRepl(appshell_host) as py:
...             said = await py.cmd("print('otto_test')")
...             version = await py.cmd(
...                 "import sys; print(sys.version_info[0], sys.version_info[1], sep='.')",
...                 parse=Version,
...             )
...         return said.output, version.parsed.major, py.exit_status
...     finally:
...         await appshell_host.close()
>>> run(repl_demo())
('otto_test', 3, 0)
```

- `launch` is the line that starts the application (`-u` stops Python
  from buffering its output, so each answer arrives as it is printed; `-i` keeps the
  prompt even when its input is not a terminal), `prompt` a regular
  expression that matches its prompt, and `quit_cmd` the line that quits it
  (`exit` unless the class sets its own).
- `cmd()` returns a {class}`~otto.result.ShellResult`. Its `output` is what
  the application printed between your line and its next prompt, made the
  way a `run()`'s `output` is: one trailing line end removed, everything
  else kept ({ref}`the command output contract <command-output-contract>`).
- `parse=` turns that text into a typed object in `result.parsed`. A
  {class}`~otto.host.app_shell.Parsed` model is a compiled `pattern` whose
  named groups fill the fields of the same names, converted to their types.
  A `list` of a model, a plain function and nested models work too, as on
  `run`: {doc}`parse-command-output` shows each form.
- Leaving the block types `quit_cmd`, and `py.exit_status` is the status the
  application ended with ({ref}`appshell-exit-status`). Leaving the block is
  the normal way to quit; send the quit line with `cmd()` yourself only when
  quitting is what the test checks.

This `PyRepl` is also importable: `from otto.examples.app_shell import PyRepl`.

In a test, take the host from the lab with `get_host()` and `await` the
calls directly; the test does not close the host
({doc}`../setup/host-scopes`):

```python
from otto.lab import get_host


async def test_python_answers():
    async with PyRepl(get_host("dut1")) as py:
        result = await py.cmd("print(6 * 7)")
    assert result.output == "42"
    assert py.exit_status == 0
```

In a script, put the calls in an `async def main()`, run it with
`asyncio.run(main())`, and close the host at the end, as the example does.

### Colour in the output

`output` keeps colour (ANSI) sequences, as a `run()`'s does, and `parse=`
receives the same text. The better fix is the application's own switch for
plain output (`--color=never`, `NO_COLOR=1`, often set through
{ref}`env <appshell-args-env>`); otherwise remove the colour yourself:

```python
plain = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
```

## Run it on a session you opened, or as another user

`PyRepl(host)` opens a session of its own for the block and closes it at the
end. To run the application inside a session you already have, pass the
session; it is left open when the block ends:

```python
async with host.open_session("db") as session:
    async with PyRepl(session) as py:
        ...
    # session is still open here: the application does not close what it did not open
```

To run the application as another user, pass `user=` to the constructor or
set `user` on the class (the constructor's wins). otto switches to that user
before the launch, through a login proxy when that user's cred is proxied
({doc}`Login proxies <extending-backends>`), and nothing is switched when the
session already runs as that user. A session you passed in is switched back
when the block ends; a session of its own is closed instead. On a container
nothing is switched: the application's own session opens as that user
(`docker exec -u`), and a session you pass in must already run as that user,
since a container session's user is fixed when it opens
(`host.open_session(name, user=...)`; see {ref}`container-users`).

An application object is one run of the application: it is entered once.
Construct a new one to start the application again. A session remembers the
application most recently started on it as `session.last_app`, which is
how a session setup hook's caller reaches an application the hook started.

While the block runs, the session's {meth}`~otto.host.session.HostSession.run`
raises {class}`~otto.host.app_shell.AppShellActiveError`, so a shell command
meant for the session is never typed into the application. The session's
`send` and `expect` (type text, wait for a pattern: {doc}`sessions`) stay
available for an application whose quirks do not fit a class.

(appshell-args-env)=

## Give the application arguments and environment variables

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
- Values are typed into the session and logged as written.
- A session whose shell is not a POSIX shell (a Zephyr console, say) cannot
  quote. It refuses any `env`, and any argument that would need quoting, with
  {class}`~otto.host.errors.UnsupportedOptionError`, before anything is
  typed. Plain arguments are joined with spaces.
- Every session refuses an `env` name that is not a shell variable name, a
  line break in a value or an argument, and `args` given as one string
  instead of a list.
- Values are plain strings. A secret value (`SecretStr`) in `env` is not
  supported yet ([#1688](https://github.com/ludachrish3/otto-sh/issues/1688))
  and is refused with `TypeError` when you construct the application.

## Write the prompt pattern

The prompt is matched in the line being read, so a `prompt` pattern cannot
span lines. A pattern that holds a line break (the character itself, or `\n`
or `\r` outside a `[^...]` class) is refused with a `TypeError` where the
class is defined:

```text
TypeError: Bad.prompt 'done\\n> \\Z' holds a line break; a prompt is matched in the line being read, so write the part after the last line break (for example r'> \Z')
```

Write the part of the pattern after the last line break: `r"> \Z"` in place
of `r"done\n> \Z"`. An end-anchored pattern (`\Z`) keeps a prompt-looking
piece of output from matching early. The pattern is tried against the line
being read alone, so one that needs the line break before the prompt in a way
the check cannot see (through `\s`, an escape such as `\x0a`, or a negated
class such as `[^>]`) is accepted but never matches. A `prompt` that defines
a group named `sentinel`, `newline` or `expect_` and a number is refused with
a `TypeError` in the same place, since otto's own read uses those names:
rename the group.

## Answer a question the application asks

When the line makes the application ask something before it prompts again,
pass `expects=`: a `(pattern, answer)` pair, or a list of them. The pattern
is a regular expression searched for in the output, so escape characters such
as `[` that it treats specially. The
answer is written when the pattern matches; end it with `\n` when the
application reads a whole line. The question stays in `output`:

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

(appshell-exit-status)=

## Read the application's exit status

After the block, `app.exit_status` is the status the application ended with
(its exit code: 0 for a clean end; the errors below call the same number
`retcode`):

```python
async with PyRepl(host) as py:
    await py.cmd("print('work')")
if py.exit_status != 0:
    ...
```

To fail on a non-zero status instead, call
{meth}`~otto.host.app_shell.AppShell.raise_for_status`. It raises
{class}`~otto.host.app_shell.AppShellStatusError`, whose `retcode` is the
status and whose `output` is the last text the application printed before it
ended; for a status of `0` or `None` it returns the application, so it can be
chained. Leaving the block never raises for a non-zero status: only
`raise_for_status()` does.

`exit_status` is `None` when the status is not known:

- the session cannot report an application's end: a Zephyr console, or a
  console otto reaches without a shell it recognises (a `raw` landing,
  {doc}`extending-backends`);
- otto had to interrupt the application, because it ignored its quit line or
  a `cmd()` left it in an unknown state ({ref}`appshell-cmd-leave`);
- the application is still running (inside the block), or it never launched.

When a line you send with `cmd()` ends the application, its own quit command
or a crash, that `cmd()` raises
{class}`~otto.host.app_shell.AppShellExitedError` inside the block, status 0
included ({ref}`appshell-cmd-errors`). So a test that quits the application
itself catches the error, and `exit_status` is set from then on, inside the
block and after it:

```{doctest}
>>> from otto.host.app_shell import AppShellExitedError, AppShellStatusError
>>> async def status_demo():
...     appshell_host = LocalHost()
...     try:
...         async with PyRepl(appshell_host) as py:
...             try:
...                 await py.cmd("import sys; sys.exit(3)")
...             except AppShellExitedError as e:
...                 inside = (e.retcode, py.exit_status)
...         try:
...             py.raise_for_status()
...         except AppShellStatusError as e:
...             return inside, py.exit_status, e.retcode
...     finally:
...         await appshell_host.close()
>>> run(status_demo())
((3, 3), 3, 3)
```

A status of 128+N means a signal N killed the application.

## What a `cmd()` logs

A `cmd()` is logged like a command: its line once, as a command line, when
it is typed (a `cmd()` that finds the application already ended types and
logs no line), then
each line the application prints as it arrives, not all at once when the
prompt comes back. The terminal's echo of your line and the prompt are not
logged, and neither is in `output`. On a session that reads a pipe rather
than a terminal there is no echo, so a first line that happens to equal your
line is the application's own output and stays in `output`. A `cmd()` that
times out, is cancelled or fails keeps in the log every complete line it had
read. The launch is logged the same way: the application's banner as it
arrives, its prompt line not at all.

`cmd()` takes `log=`, with the same modes as `run`: `default` (inherit the
session's, the host's, then the run's mode), `normal`, `quiet` and `never` ({ref}`the log modes <log-modes>` says what each keeps).

(appshell-launch-errors)=

## When the application does not start

Entering the block launches the application, which can fail in two ways:

- {class}`~otto.host.app_shell.AppShellLaunchError`: the launch command
  ended before the application's prompt appeared (the application is not
  installed, its arguments are wrong, it refused the credentials). It is
  raised at once, without waiting out the timeout. `launch` is the line that
  was typed, `retcode` the status it ended with, and `output` everything it
  printed. The session is back at its shell, so `run()` works on it again. It
  is not a `TimeoutError`: a handler written as `except TimeoutError` does
  not catch it (`except OttoError` does).
- {class}`~otto.host.app_shell.AppShellTimeoutError`: neither the prompt nor
  the end of the launch arrived in time (the `prompt` pattern does not match
  what the application prints, the application hangs, the launch line is
  incomplete). The message shows the last lines read, which is usually
  enough to fix a wrong `prompt`. The session is stopped before the error is
  raised: it is either back at its shell or marked dead. On a session without
  a terminal, the message also says that an application that prompts only on
  a terminal needs a session opened with `terminal=True`
  ({ref}`session-terminal`).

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
`raw` landing, and a custom session type whose command frame (the wrapping
otto types around a command to read its status) has not set
{attr}`~otto.host.command_frame.CommandFrame.reads_frame_before_running` wait
for the prompt alone, so there a failed launch is still reported as an
`AppShellTimeoutError`, whose message says that the session cannot tell a
failed launch from a slow one.

The launch must run in the foreground. A launch such as `app &` ends at once
with status 0, so it is reported as an `AppShellLaunchError`, and the
background job may go on writing to the session.

(appshell-cmd-errors)=

## When the application ends during a `cmd()`

If the application has exited (it crashed, or a line such as its own quit
command ended it), `cmd()` raises
{class}`~otto.host.app_shell.AppShellExitedError` at once, status 0 included.
`command` is the line that was sent, `retcode` the status the application
ended with (128+N when a signal killed it), and `output` what it printed
before it ended. It is not a `TimeoutError`: a handler written as
`except TimeoutError` does not catch it (`except OttoError` does). The same
status is in `exit_status` ({ref}`appshell-exit-status`).

After that, every `cmd()` on the same application raises the same error and
sends nothing; leaving the block then types nothing
({ref}`appshell-cmd-leave`). `run()` is still refused inside the block, so
leave the block first. {class}`~otto.host.app_shell.AppShellTimeoutError`
still means the prompt did not come back while the application was running.

This is detected on the same sessions that
{ref}`detect a failed launch <appshell-launch-errors>`; elsewhere a `cmd()` on
an application that has exited still times out. Its limits:

- When the application died on its own between two calls, the next `cmd()`
  is not typed if its end has already reached otto; if it ends in the instant
  before the line is typed, the session's shell receives the line.
- A `prompt` pattern that is not anchored can match the application's last
  output, so the error arrives one `cmd()` later.
- A launch written as `exec app`, and an application killed by an interrupt,
  are not detected: there a `cmd()` still times out or loses the session (an
  `exec app` ends the shell with the application, so the session's
  connection is lost).

(appshell-cmd-leave)=

## Timeouts, and how a block is left

`cmd()` waits for the prompt for its `timeout=`, in seconds; without one it
waits for the `timeout=` given to the constructor, else for the class's
`cmd_timeout`, 30 seconds unless the class sets its own. The constructor's
`timeout=` also bounds the launch. The timeout covers writing the line as
well as waiting for the prompt.

Leaving the `async with` block normally types the class's `quit_cmd` once and
waits up to 10 seconds, whatever the `timeout=`, until the application ends;
its status is then `exit_status`. When the application had already ended,
nothing is typed. When it does not end in that time, otto logs a warning,
interrupts it, and confirms the session's shell within another 10 seconds;
`exit_status` stays `None`.
This holds on the sessions that
{ref}`detect a failed launch <appshell-launch-errors>`; on the others the
leave types `quit_cmd` and waits until the session's shell answers again.

One case is left: when the application ends on its own in the instant
between otto's look and the quit line being typed, the session's shell
receives the line. `exit_status` is still the application's own status, and
nothing reads or logs the shell's reply at the leave. The next command on
that session meets whatever the shell did with the line. For a quit line
that is also a shell command, such as `exit` (the default), the shell has
logged out, and the session's next use finds it dead. For one that is not
valid shell, the next command may fail or time out once, after which otto
recovers the session.

When a `cmd()` did not end at its prompt (it timed out, was cancelled, a log
callback raised, or anything else failed after the line was typed), leaving
the block interrupts the application instead and confirms the session's
shell; the quit line is never typed into an application in an unknown state.
On a `raw` landing the shell cannot be confirmed, so such a session is left
dead. A line refused before it is typed (an answer a terminal would cut, for
example) leaves the application as it was, and the next `cmd()` works.

After a `cmd()` that timed out or failed, the next `cmd()` is typed as it
is: nothing interrupts or checks the application in between, so its line
reaches whatever state the earlier line left, and its `output` can begin with
the rest of the earlier reply. After a cancelled `cmd()`, the next use of the
session first interrupts what runs in it and confirms the session's shell,
as after a cancelled `send`. In every case, leaving the block is what
interrupts the application and confirms the shell.

(appshell-nested)=

## Run one application inside another

When one application starts another (a shell inside a container's shell, a
REPL started from a vendor CLI), pass the outer application object, inside
its block, as the inner one's target. The inner one runs on the outer's
session, and its launch line is typed into the outer application:

```{doctest}
>>> from types import MappingProxyType
>>> class OuterShell(AppShell):
...     launch = "bash"
...     args = ("--norc", "--noprofile", "-i")
...     env = MappingProxyType({"PS1": "outer> "})
...     prompt = re.compile(r"outer> \Z")
...     posix_shell = True
>>> async def nested_demo():
...     nested_host = LocalHost()
...     try:
...         async with OuterShell(nested_host) as outer:
...             async with PyRepl(outer) as py:
...                 inner = await py.cmd("print(6 * 7)")
...             back = await outer.cmd("echo back at the outer prompt")
...         return inner.output, back.output, py.exit_status
...     finally:
...         await nested_host.close()
>>> run(nested_demo())
('42', 'back at the outer prompt', None)
```

- **One line, one owner.** While the inner block runs, the outer's `cmd()`,
  the session's `run()`, and leaving the outer block raise
  {class}`~otto.host.app_shell.AppShellActiveError` naming the inner one,
  with nothing typed. When the inner block ends, the outer has its line
  back. An application can run inside an inner one too: depth is not
  limited, and only the innermost one takes lines.
- **Any application, in turn.** Once an inner block ends, another one, of
  any class, can run inside the same outer, so plain Python decides which:
  a loop, an `if` on what an earlier `cmd()` printed, or a method of the
  outer class that picks the application it needs. Only one runs inside an
  outer at a time; a second one entered while the first is attached is
  refused with `AppShellActiveError`.
- **Starting.** The launch line is read until the inner application's
  prompt or the outer's comes back. The outer's prompt first means the inner
  application never started: {class}`~otto.host.app_shell.AppShellLaunchError`,
  with `retcode` `None` and the outer usable again. So the two prompts must
  differ: a pattern that matches both cannot tell a started application from
  a failed one.
- **Arguments and environment.** `args` and `env` are quoted as the
  session's shell quotes them only when the outer class sets
  `posix_shell = True` (a `bash` or `sh`). Inside any other application,
  `env` and an argument that would need quoting raise
  {class}`~otto.host.errors.UnsupportedOptionError` before anything is typed.
- **Leaving.** The inner block's end types its `quit_cmd` and waits up to
  10 seconds for the outer's prompt. After a `cmd()` that timed out or
  failed, the inner application is interrupted (Ctrl+C) first, then quit the
  same way. When the outer's prompt does not come back,
  {class}`~otto.host.app_shell.AppShellTimeoutError` is raised and the outer
  is treated as one whose `cmd()` timed out: its own leave interrupts it.
- **Exit status.** Only the application on the session's own shell reports
  how it ended, so an inner application's `exit_status` is always `None`,
  and a `cmd()` whose line quits it waits for its prompt until the timeout.
  Quit an inner application by leaving its block.
- **Users.** An inner application takes no `user=`, nor a class `user`:
  otto cannot type a user switch into an arbitrary application. Open a
  session as that user and run the outer application on it.

### When one launch starts several applications

A launch can start more than one application by itself: a startup file
(such as `.bashrc`) or a wrapper script that starts a second shell, which may
start a third. Declare
each one as its own class, and name on each class the application it starts
with `starts`. Each class declares only its own prompt:

```python
class Deep(AppShell):
    launch = "bash --norc --noprofile -i"
    prompt = re.compile(r"deep> \Z")


class Top(AppShell):
    launch = "bash --norc --noprofile -i"
    prompt = re.compile(r"top> \Z")
    starts = Deep  # its startup file starts Deep's shell


class Mid(AppShell):
    launch = "bash --rcfile ./rc_mid -i"  # starts Top's shell, which starts Deep's
    prompt = re.compile(r"mid> \Z")
    starts = Top


async with Mid(session) as mid:
    async with Top(mid) as top:
        async with Deep(top) as deep:
            await deep.cmd("echo in the third shell")
        await top.cmd("echo in the second shell")
    await mid.cmd("echo in the first shell")
```

- The launch is answered by the innermost application's prompt (`deep>`),
  followed through each class's `starts`.
- Entering `Top(mid)` and `Deep(top)` types nothing: those applications
  are already running. An `args=` or `env=` given to them is refused with
  `TypeError`.
- Until `Top` is entered, `mid.cmd()` and any other application inside `mid`
  are refused with {class}`~otto.host.app_shell.AppShellActiveError`, since
  `Deep`'s shell has the line.
- Each block's end types its own class's `quit_cmd` and waits for the prompt
  of the one outside it. Leaving `mid` without entering `Top` or `Deep`
  quits each one still running, innermost first, each with its own
  `quit_cmd`, then `mid` itself.

## Related

- {doc}`sessions`: named sessions, and raw `send`/`expect` for a program
  without a prompt to wait for.
- {doc}`parse-command-output`: every form `parse=` takes.
- {ref}`command-output-contract`: what `output` holds, for `run()` and
  `cmd()` alike.
