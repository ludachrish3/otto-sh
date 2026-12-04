# One engine for commands and application shells: design

Issues: #1581, #1582, #1583, #1584, #1572, #1585, #1590, #1586, #1575.
Follows #1571 and #1574 (an AppShell notices when its launch fails or its app
exits). #1580 (an application on a local session never prompts) is a separate
pull request that lands first; it reproduces the fault before choosing a fix.

## Intent

A command on a shell session and a line typed into an application (a database
client, a Python prompt) are the same act: type text, read until something says
the output is done, log it, hand it back, perhaps parsed. They differ in two
ways only:

- what ends the read: a command frame's END record, or the application's prompt;
- whether a return code comes with it: a command has one, an application line
  does not.

Today the two are separate code with separate features. `run()` logs output as
it arrives, answers `expects`, and returns a status; `AppShell.cmd()` is a raw
`send` plus `expect`, logs once with the prompt in it, and is the only place
output can be parsed into pydantic models. The goal is one engine with two
faces, so a feature added to one is a feature of both.

## Goals

- One read loop serves `run`, `exec`, an application's launch and `cmd`.
- `parse=` works on `run`, `exec` and `cmd`.
- `cmd` logs as `run` does: the line once, output as it arrives, no prompt.
- An application's exit status is easy to get and hard to miss.
- An AppShell is built from its class and used in `async with`; one way in.
- The AppShell has its own how-to page with a worked example.

## Non-goals

- `AppShell` does not gain `run()`. An application line has no return code.
- No return code per `cmd()`.
- `value` on results that are not command results (the base `Result`) stays.
- A result typed by its parsed model. `parsed` is `Any` here; typing it is a
  follow-up issue.
- #1589, #1591, #1592 (session naming and log records under pytest): separate
  work after this.

## Anti-goals

- A second read loop for `cmd` built from the same helpers. Two loops deciding
  when to log, when to answer and what a timeout leaves is the patchwork this
  design removes.
- A command frame without a return code. Frames are a registration seam users
  extend; their contract does not change.
- Leaving an `async with` block raising because of an exit status.

## Approaches considered

1. **One loop told how its read ends (chosen).** The loop in
   `ShellSession._run_cmd_inner` is extracted into one function that takes a
   description of its terminator. Costs care in the most delicate code of the
   session; the bed lanes guard it.
2. **A separate loop for `cmd` from shared helpers.** Smaller, and leaves
   `run()` alone, but keeps two loops making the same decisions.
3. **The application as a command frame.** `cmd` would be the session's run
   under a prompt frame. Bends the frame contract (return code, recovery,
   `exec` form) for every custom frame.

Chris chose 1.

## Results

A result of `run`, `exec` or `cmd` (`CommandResult`, `ShellResult`) has:

- `output: str`: the text, always.
- `parsed`: the object `parse=` produced, else `None`.
- `raise_for_status()`: raises when the result is not ok, else returns the
  result, so it chains. On `Results` it raises for the first failure.

`Results`, what `run` returns for its commands, has the same two names as
lists, one entry per command in order: `output` is a `list[str]`, and `parsed`
a list holding each command's parsed object or `None`.

**Parsing.** `parse=` is an argument of `run`, `exec` and `cmd` and a field of
`ShellCommand`; a run-level `parse=` applies to every command of a list that
has none of its own, as `expects` does. The parse rules are today's
(`apply_parse`): one model that matches nothing is a mismatch; `list[Model]`
that matches nothing is an empty list and a success. A mismatch is a failed
result, not an exception: `parsed` is `None`, `output` keeps the text, `msg`
says what did not match. A command's output is parsed whenever the command ran
to its end, whatever its return code; a command that timed out or never ran is
not parsed. One function decides parse-and-fail for both faces, from the first
pull request that adds `parse=` to `run`. The parsing code moves out of
`otto.host.app_shell` to a module both faces import; the old import paths keep
working.

**`raise_for_status()`** is the one place that turns a result that is not ok
into an exception. `otto.host.errors.exec_or_raise` calls it and no longer
tests `is_ok` itself. It raises `HostCommandError` (or the type its caller
names), with the command and `msg`, else the output.

**A dry run.** `NotRunResult.output` and `.parsed` refuse the read with
`CommandNotRunError`, as `.value` does today; `raise_for_status()` raises the
same error. `docs/extend/dry-run-contract.md` says so.

### `value` is deprecated on command results

Reading `value` on a `CommandResult` or `ShellResult` still returns what it
returns today, and warns:

- `run`/`exec`: the text. `cmd`: the parsed object when there is one, `None`
  for a mismatch, else the text.
- Category `FutureWarning`, so it shows outside pytest too. Python's default
  filter shows it once per call site and message.
- The message names what to read instead, by what was returned (`.parsed` for
  an object, `.output` for text), and the release that removes the field.
- The property is also marked with `typing_extensions.deprecated`, so a type
  checker and an editor flag a read that no test runs.

Building a command result by hand with `value=` is accepted and warns the same
way: a string is stored as `output` when no `output=` is given; anything else
is stored as `parsed`.

`value` is not part of a command result's `repr`, equality, hash,
`dataclasses.asdict` or `dataclasses.replace`; those use `output` and `parsed`,
so printing or comparing a result never warns. `__otto_summary__` shows
`output=`. Pickles of results from an earlier release are not migrated.

`Results.value` (the list a `run` returns) is deprecated the same way; the
collection is already a sequence, so the replacement is the object itself, or
its `output` and `parsed` lists.

otto's own source, tests, docs and examples move to `output`/`parsed` in the
same pull request. otto's tests turn warnings into errors, and `make typecheck`
reports deprecated reads, so a missed read fails one or the other.

Removal is 0.23.0 (#1595), a clean break: a read of `value` on a command
result or a `Results` then raises `AttributeError` naming the two fields. The
warning names that release.

## AppShell

```python
class MySql(AppShell):
    launch = "mysql"
    args = ["--pager=cat"]
    env = {"LANG": "C"}
    prompt = r"mysql> \Z"
    quit_cmd = "quit"

async with MySql(host, args=["-u", "root"], env={"MYSQL_PWD": secret}) as sql:
    rows = (await sql.cmd("SELECT id FROM users;", parse=list[Row])).parsed

sql.exit_status            # 0
sql.raise_for_status()     # raises if the application ended non-zero
```

### Construction

`MyApp(target, *, args=None, env=None, user=None, timeout=None)`, an async
context manager; nothing happens before entry.

- `target` is a session or a host. A session is borrowed and left open. A host
  gets a dedicated session, opened on entry and closed on exit.
- `AppShell.attach` and `host.app_shell` are removed outright, from the `Host`
  protocol and from `otto.testing.conformance_host` too. The release notes give
  the replacement for each.
- `user` (the argument, else the class's `user`) is honoured for both kinds of
  target. On a borrowed session the switch is scoped: the session is back to
  its user when the block ends. (`attach` ignored the class's `user`; one input
  now behaves one way.)
- Under a dry run, entry announces the launch and raises as today.

### `session.host`

Every session has a public `host`, the host it belongs to, and `app.session`
is public. `SessionManager` takes the host as an optional argument; `BaseHost`
sets it on the manager it uses, so a custom host class that builds its own
manager needs no change. The session-setup bridge (`BridgeSetup`,
`interact.py`) and the dry run's `DeclinedSession` carry it too. A session
whose manager was never given a host raises on `.host` with a message saying
so.

### The launch line

Environment, then `launch`, then arguments.

- `args`: strings, each one argument, quoted by otto. Instance `args` follow
  the class's.
- `env`: instance values are merged over the class's.
- A `SecretStr` value is masked wherever the line is shown or kept: the log,
  the DEBUG record, a dry run's announcement, and `AppShellLaunchError`'s
  message and `launch` attribute. The launch line has one typed rendering and
  one shown rendering; nothing but the write uses the typed one.
- `launch` stays a plain string and may hold arguments, as today.
- On a frame that is not a POSIX shell (the Zephyr shell, a raw frame), `env`
  is refused at entry, and an argument that would need quoting is refused;
  plain arguments are joined with spaces.

### `cmd`

`cmd(text, *, parse=None, expects=None, timeout=None, log=LogMode.NORMAL)`
types the line, reads to the prompt, and returns a result with `output` and
`parsed`. `expects` answers a question the application asks before its prompt
returns, with `run`'s pairs. It is the one command method; raw `send` and
`expect` stay on the session.

- **The prompt is matched in the line in progress.** The read returns at every
  line end so output can be logged as it arrives; a prompt pattern that needs
  text from an earlier line cannot match reliably. A `prompt` whose pattern
  holds a line break is refused when the class is defined. This is a break for
  such a pattern.
- **The echo.** On a session whose shell reads a terminal, a first line equal
  to the typed text is the echo: it is dropped before anything is logged and
  is not in `output`. On a session that reads a pipe nothing echoes and nothing
  is dropped (today a first output line equal to the command is lost there).
- **`output`** follows the command-output contract `run` has (the terminal's
  line endings undone, one trailing line end removed), from the breaking pull
  request. Before it, `cmd`'s text is byte for byte today's. `cmd` and `run`
  get this from one function, not two that agree; a conformance test feeds the
  same raw text through both faces, on each session kind, and requires the
  same `output`, so the two cannot drift.
- **A timeout** behaves as today: `AppShellTimeoutError`, the shell marked
  broken, the leave interrupts. `run`'s interrupt-and-recover is not used
  inside an application, whose reaction to an interrupt is its own.
- **A crash** still raises `AppShellExitedError` from the `cmd` that sees it,
  out through the block, with the status; later `cmd` calls raise at once.

### Exit status

- `app.exit_status` is `None` while the application runs, then the integer it
  ended with: the quit's status on a normal leave, or the status it died with.
- On a frame that reports an application's end, the leave reads the END
  record: before typing `quit_cmd` it takes what is already pending, and an END
  record there means the application has already ended, so nothing is typed
  (today `quit_cmd`, by default `exit`, would go to the shell and could end a
  borrowed session). After typing it, the leave waits for the END record and
  keeps its status. This replaces the present probe on such frames.
- On a frame that cannot report it (Zephyr, raw), `exit_status` stays `None`
  and the leave is today's.
- `app.raise_for_status()` raises for a known non-zero status only. It never
  raises for `None`; the how-to says that on those frames it cannot tell.
  A parse mismatch is the result's `raise_for_status()`, not the app's.
- `session.last_app` is the application most recently started on the session:
  `None` until a launch succeeds, the attached application during its block,
  and that same object afterwards. A failed launch does not change it. Code
  that was given a host has no session afterwards; it returns the app or its
  status.
- Leaving the block never raises for the status.

### Unchanged

`AppShellLaunchError`, `AppShellExitedError`, `AppShellTimeoutError`,
`AppShellActiveError` and when each is raised; no nesting; `run()` on the
session is refused while an application is attached.

## Logging

`cmd` logs through the functions `run` logs through: the line once as a command
line, each output line as it completes, in the output style. The echo and the
prompt are never logged. A prompt has no line end, so a logger of completed
lines holds it back; what precedes it on that last line is logged when the
read ends. `log=` behaves as on `run`.

## The engine

One function owns: the combined pattern (expects, terminator, line end), the
read loop, the line log and its hold-back, the echo rule, answering `expects`,
and what a timeout or cancellation leaves logged. Its caller says how the read
ends and finishes the result:

| Caller | Frame reports an end | Ends at | Then |
|---|---|---|---|
| `run`, `exec` | any | END record | frame parses output, extracts return code |
| launch | yes | prompt or END record | started, or a failed launch |
| launch | no | prompt | started |
| `cmd` | yes | prompt or END record | output, or the application exited |
| `cmd` | no | prompt | output |
| leave | yes | END record | exit status |

## Pull requests

All four land in one release (0.22.0), with no release between them.

1. **#1580**, alone: reproduce, then fix.
2. **Results.** `output`, `parsed`, `parse=` on `run`/`exec`/`ShellCommand`
   (#1582), `raise_for_status()`, the `value` warning, and otto's own code off
   `value` as its own commit. `cmd` gains `parsed` here and still logs the old
   way. Docs: the results reference, the dry-run contract, `parse=` on a
   session's `run`. This design rides here.
3. **Engine.** The extracted loop; `cmd` on it with live logging, `expects=`
   and `log=`; the line-in-progress prompt rule and the echo rule (#1585,
   #1590, #1586). Marked breaking for the prompt rule.
4. **Surface, breaking.** `session.host`, the constructor, `args`/`env`
   (#1584, #1572), exit status and the leave that reads it (#1581, #1575),
   `cmd`'s output contract, removal of `attach` and `host.app_shell` (#1583).
   Docs: the new how-to, `sessions.md` trimmed to raw `send`/`expect` with a
   link, the findability tasks.

## Documentation

- A new how-to page under Extend, "Drive an interactive application", with one
  worked example from class to parsed rows to exit status. The exit status has
  its own section, including what to do when the application ends
  unexpectedly and what `None` means.
- The findability task `drive-interactive-program` answers the new page; a new
  task asks how to get an application's exit status.
- The reference marks `value` deprecated; release notes carry the removals and
  the two smaller breaks.

## Left to the builder

- The name of the error `app.raise_for_status()` raises (an `OttoError`
  carrying the status and the last output).
- The name of the module the parsing code moves to.
- How a command result stops treating `value` as a dataclass field while the
  base `Result` keeps it.
