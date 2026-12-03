# AppShell: a failing launch fails at once (issue 1571)

Approved 2026-12-03. Issue: #1571.

## The defect

`AppShell._enter` (src/otto/host/app_shell.py) types `launch + "\n"` into the
session's POSIX shell and waits for the app's `prompt`. When the launch
command fails (missing binary, bad arguments, refused credentials) the app
never starts, the shell is back at its own prompt, and `_enter` waits out the
whole timeout before raising `AppShellTimeoutError: prompt ... not seen`.
The real cause (`mysql: command not found`, an exit status) is in what was
read and is never reported, and the error names the wrong suspect (the prompt
pattern).

## Goal, and what stays the same

- A launch that ends before the app's prompt appears raises a distinct error
  at once, naming the launch command, its exit status and its output. The
  shell ran the frame's END echo, so the session is at the POSIX shell and a
  `run()` on it works. This is promised for a foreground launch: a launch
  that backgrounds a job (`app &`) ends at once with status 0, is reported
  the same way, and the job may go on writing to the session.
- A launch that succeeds behaves as today. A later `run()` on a caller-owned
  `attach` session sees no stray output.
- A launch that neither prompts nor ends (the wrong `prompt` pattern, a hung
  app, or a launch line the shell is still reading because it is
  syntactically incomplete) still raises `AppShellTimeoutError` after the
  timeout.
- `cmd()` on an app that has exited (it crashed, or a command ended it)
  raises a distinct error at once instead of waiting out its timeout
  (#1574, a second fix in the same pull request; see its section below).
- Not in scope: a clean `_exit` waiting for the END record instead of
  probing while the app is still quitting; the typed-line length refusal on
  a named session's `run()`; `run(expects=...)` shifting a caller pattern's
  numeric backreferences.

## Approaches considered

1. **Bracket the launch in the session's command frame** (chosen; the issue's
   suggestion). The launch is typed as the frame types a `run`:
   `echo BEGIN; { <launch>\n}; echo END<$?>`. Given intact, syntactically
   valid input, the shell reads that whole compound before it runs any of
   it, so nothing of the frame is left for the app to read as input. The
   session then waits for the app's `prompt` or the frame's END record.
2. Type the launch as today, then a probe line right after it. Rejected: if
   the app did start, it reads the probe as its own input.
3. Wait for the app's prompt or the parent shell's prompt. Rejected: otto does
   not know the parent shell's prompt and never depends on it.

## Design

### One session step, built from `run`'s own parts

The launch stops being `send` + `expect` from app_shell.py. It becomes one
step that goes through the code a `run` on the same session goes through.
Three existing pieces change shape so both can call them; nothing is
restated.

1. **`_run_cmd_inner(..., started=None)`.** The read loop takes an optional
   pattern. With it, the function returns `None` ("started") or the finished
   `CommandResult`:
   - Up to the frame's BEGIN line the loop reads line by line and tests
     `frame.marks_begin`, exactly as now. Nothing is matched before BEGIN.
     On a terminal the shell prints its own `PS1` and a continuation `> `
     before BEGIN; an app prompt such as `r"> "` must not match those.
   - After BEGIN the loop reads with `started | END` only, with no newline
     alternative. The pattern therefore sees everything since the end of
     BEGIN's own line as one text, across reads, which is what `expect`
     gives `cmd()`. A prompt that needs context across a line break
     (`r"\n> \Z"`, `(?s)Welcome.*> \Z`) matches at launch as it does in
     `cmd()`.
   - The alternation is `(?:<started, flags scoped by scoped_source>)|<END>`
     with `started` first and uncaptured, so the user's group numbers and
     backreferences are unchanged. `_build_combined_pattern` builds it,
     behind a parameter, so END's join with a caller's pattern stays in one
     function; `started` does not get the named capturing group that
     function gives answerable expects, and it is never answered.
   - Which one matched: if the text the read returned contains the END
     record, the launch ended (it proves the app is gone, even if a greedy
     prompt pattern matched across it). Otherwise it started. The reader
     returns through the first match and keeps the rest, so this is a rule
     about the returned text only, never about what else arrived in the
     same chunk.
   - On "started" the reader has consumed through the prompt and kept any
     suffix for the next read; the function finishes the line log with the
     unfinished last line (`OutputLog.finish`, so the banner and the prompt
     line are logged as output, as today) and returns `None` without
     parsing a result. The banner is logged when the prompt or END arrives,
     not line by line, which is when today's `expect` relays it.
   - On END it parses as now: terminal mapping undone, `parse_output`,
     `extract_retcode`. An END with no BEGIN before it (the existing
     "never ran" result) is not a finished launch: the frame was typed and
     the app may be starting, so the step stops the session as a timeout
     does and `_enter` raises `AppShellTimeoutError`, never
     `AppShellLaunchError` with recovery unset.

2. **`run_cmd` splits into its guards and a shared body.** The guards
   (the app-shell lock refusal, the `RawFrame` refusal) stay `run_cmd`'s:
   the launch holds the lock itself. The body is shared: the readiness
   checks (`_ensure_ready`, which recovers a flagged session before
   anything is typed, and `_require_alive`), the sink,
   `ExecOutput`, the line log, the timeout bound, and the timeout,
   credential and cancellation handlers, including the held-cancellation
   stop, so a launch cancelled after the frame was written is stopped like a
   cancelled `run` and never leaves an open bracket on a session that looks
   alive. `run_cmd` keeps converting a lost connection into a result; the
   launch step marks the session dead and re-raises it, as `expect` does.

3. **The handle-level entry goes through `_log_and_run`**, as
   `HostSession.run` does, with the pass-through for `started`. That gives
   the launch what a `run` on this named session gets: `_refuse_untypable`,
   the command log line naming `launch` (never the wrapper), the output log
   without markers, and the session's log mode. `_log_and_run` has no
   dry-run check of its own, so the entry keeps one: under a dry run it
   announces the bare launch line and raises `CommandNotRunError`, as the
   `send` + `expect` pair does today; `_enter` never reads a not-run result
   as a finished launch. `DeclinedSession`, which overrides `send`,
   `expect` and `run`, overrides the new entry the same way.

The step has four outcomes, and `_enter` maps each:

| Outcome | `_enter` does |
|---|---|
| started | attaches (today's success) |
| ended (END before the prompt, any status) | releases the lock, raises `AppShellLaunchError` |
| timed out | releases the lock, raises `AppShellTimeoutError` |
| transport lost, cancelled, refused before typing | releases the lock; the error surfaces unchanged |

### The timeout

A launch that times out is stopped the way a timed-out `run` is stopped, at
once (`_stop_under_bound`: interrupt, then confirm the shell, bounded),
instead of only flagging the session for recovery on its next use. It is the
decision `run` already makes, shared rather than kept as a second policy,
and it holds for both branches below (framed and bare-line), so there is one
timeout policy whatever the frame. The end state per session kind is what
the deferred recovery reaches today (confirmed shell, or dead when the app
survives the interrupt), reached before the error is raised; on ssh without
a terminal the app is now swept instead of leaked.

What it costs, stated in Compatibility: when the app survives the interrupt
the error arrives up to about six seconds later than today, and an interrupt
and recovery probes are typed into a live app that today receives nothing on
that path (a timed-out `cmd()` already does exactly this).

The `AppShellTimeoutError` message gains the last lines read (the banner and
whatever prompt the app really printed), which is what a user with a wrong
`prompt` pattern needs. On a frame that cannot bracket a launch the message
also says that this frame cannot tell a failed launch from a slow one.

### The END record after an accepted launch

The shell holds the rest of the compound and prints the END record when the
app exits. A stale END record would be harmful: the next `run()` would end
on it at its first read as a failed result (`NEVER_RAN`, return code -1),
its own reply would stay unread, and every later result would be one command
behind. So:

**Invariant.** A launch that ended consumed its own END record. A session
whose launch was accepted as started is not reusable until a read has run
through a recovery reply: it is handed back confirmed, or flagged so its
next use recovers first, or dead.

- clean exit: `_exit` sends `quit_cmd`; the shell prints END when the app
  exits, before it reads the recovery probe; `_confirm_recovered` reads
  through the probe's reply and discards what came before it;
- broken shell: `_recover_session` interrupts and confirms through the same
  read (an interactive shell that takes SIGINT may abandon the list and
  print no END at all; either order is safe);
- the app exited on its own while nothing was reading: the lock is still
  held, so the next reader is `cmd()` (which reads the END record and
  raises, see the next section) or `_exit`; both end in a read through a
  recovery reply;
- a confirm that fails leaves the session dead, as today; so does a session
  whose recovery kills the shell instead of confirming it (ssh with no
  terminal);
- **new: an exit that does not complete.** Today a failed or cancelled
  `_exit` leaves only harmless probe replies unread. With a bracket it could
  leave END unread on a session that still looks alive. Every `_exit`
  branch therefore calls one `ShellSession` method that leaves the app. One
  parameter picks what it types before it confirms the shell: the quit line
  (a clean exit), an interrupt (a broken shell), or nothing (the app is
  known to have exited, next section). In all three it sets
  `_needs_recovery` at entry, before anything that can raise or await (the
  quit line's log delivery included), and clears it only when the shell is
  confirmed (the shape `_stop_under_bound` already has). So a cancellation
  or any other exception in the logging, the quit write, the interrupt or
  the confirm leaves the session flagged before `_exit`'s `finally`
  releases the lock, and the original exception surfaces. The quit line
  does not go through `ShellSession.send`, whose readiness check would see
  the flag and interrupt the app before the quit was typed. That check is
  the only thing bypassed. The exit keeps the rest of what `send` gives it
  today, through the existing helpers and not a second spelling: the
  handle-level log line for the quit command in the session's log mode, the
  dry-run handling (announce, write nothing), and the alive check before
  the write.
- **new: a log sink that raises.** Delivering output to the caller's log
  callback can raise. Whenever a read has accepted a launch as started, or
  has consumed an END record, the session's state for it (flagged, or
  exited) is settled before that text is delivered, as the run path already
  settles health before its final logging. A started launch whose log
  delivery raises leaves the session flagged before `_enter` releases the
  lock.

`recover_pattern` is already disjoint from `end_pattern`. No new drain loop.

### `cmd()` on an app that has exited (#1574)

The bracket also tells `cmd()` when the launch command has returned: the
parent shell then prints the launch frame's END record. On a shell whose
launch was bracketed (decided once in `_enter` and kept on the `AppShell`,
never re-read from the active frame), `cmd()` sends its line as today and
then waits for the app's `prompt` or that END record. No frame is written
for a `cmd()`.

**The read.** `cmd()` calls a handle-level entry that is `expect` with one
more outcome, not a copy of it: `ShellSession.expect` and `HostSession.expect`
each keep one body, shared by the plain and the or-END form, so readiness,
the alive check, timeout validation, the dry-run refusal, a lost transport
marking the session dead and a cancellation flagging it stay decided once.
The pattern is the launch pattern (`started | END`, END unnamed, from
`_build_combined_pattern`), and one helper, used by the launch read and by
this one, says whether returned text holds an END record and splits it.
The relay logs the raw text before the END record, never the record; the
error's `output` is reduced from that same raw text once.

- The prompt came first: today's behaviour, unchanged.
- The END record is in the returned text: the launch command has returned
  and the session is at the POSIX shell. The shell records the exit (the
  status from the record) before any log delivery, and `cmd()` raises
  `AppShellExitedError(OttoError, RuntimeError)` with `command` (this
  call's line), `retcode` (the status of the launch command: the app's own
  for a plain launch, 128+N for a signal) and `output`: the text before the
  END record with terminal mapping undone, ANSI sequences and the echoed
  line removed, nothing cut at a prompt match, `parse` not applied. The
  per-call `timeout` bounds the read as today. Status 0 (a deliberate
  quit sent through `cmd()`) raises too.
- Every later `cmd()` on that shell raises a new `AppShellExitedError` at
  once and types nothing: `command` is that call's line, `retcode` the
  recorded status, `output` empty, and the message says the line was not
  sent.
- The exit of a shell recorded as exited types neither `quit_cmd` (the
  parent shell would run it, and the default `exit` would end it) nor an
  interrupt: it confirms the shell and nothing else. Not interrupting keeps
  an ssh session without a terminal, whose recovery after an interrupt is
  to kill the shell. The END record was consumed by the read that saw it
  and the confirm reads through its own reply, so the invariant holds.
- A timeout with neither prompt nor END is `AppShellTimeoutError` and the
  broken exit, as today.

**What this does not promise.**

- `cmd()` types before it reads. When the app exited while nothing was
  reading, the first `cmd()` after it is still typed, and the POSIX shell
  runs that line; the same call then reads the END record and raises. The
  message therefore says the app had exited with status N when the line
  was sent or answered, never that the line ended it. If that stray line
  blocks the shell (it waits for input, or opens a quote), the confirm at
  exit fails and the session is left dead after the exit's bound, which
  the invariant allows. Looking for END before typing would be a new read
  mechanism on every transport and still races the exit; it is not built.
- An unanchored `prompt` can match text the app printed just before it
  exited. That `cmd()` succeeds, the END record stays unread, and the next
  `cmd()` is the one that raises.
- END means the parent shell got control back. A launch written as
  `exec app`, or an app killed by SIGINT, prints no END (today's timeout or
  lost-transport outcome). An app that is stopped, or that forks and lets
  its parent exit, prints END while a process still holds the terminal.
- The END record is recognised by the session's own marker, as everywhere
  else in the frame. The typed frame and its echo hold a literal `$?` and
  cannot match; app output that printed the session's exact marker followed
  by digits would be taken for the record.
- The lock stays held after the error: `run()` inside the block still
  raises `AppShellActiveError`. A caller who wants `run()` leaves the block
  first. Attaching again afterwards is safe.

On a frame that cannot bracket a launch `cmd()` is unchanged.

Tests for this section. Reproduce first, hostless, on a real shell beside
the #1571 one: a Python REPL AppShell, a `cmd()` that exits it, default
timeout, expecting `AppShellExitedError` (it is `AppShellTimeoutError`
today), then two exact `run()`s after the block. On the fake's stream: the
app exiting during a command with status 0 and with a non-zero status; the
error's `output` for an echoed, coloured farewell with a `parse` that must
not run, and for app-written CRLF under `onlcr` (logged once, reduced
once); END already unread before the first `cmd()`, the shell's reply to
the stray line following it, then a confirmed exit and two exact `run()`s;
a stray line that blocks, the next `run()` refused; an unanchored prompt
then END in one chunk (success, then the next `cmd()` raises); the fields
of a later error and nothing typed for it; the exit typing nothing but the
probe; a failure or cancellation in that exit leaving the session flagged
or dead; a log callback that raises on the END text (no quit and no
interrupt typed afterwards, reuse confirmed or refused); a literal `$?`
in the text not taken for the record. The bed test's caller-owned `attach`
gains a command that ends the app.

`AppShellExitedError` is public beside the other two (`__all__`,
api/public.toml, the API snapshot, the error catalogue and its counts) and
the `cmd()` and `AppShellTimeoutError` docstrings say which error means
what. This lands as its own `fix(host)` commit with `Fixes #1574`; the
#1571 commit is complete without it (its snapshot and catalogue counts hold
only `AppShellLaunchError`).

### Which frames can do this

The promise is about the frame's own bytes. Input meant for the app is typed
only after the launch was accepted as started (its prompt was read): a shell
reading from a pipe may read ahead (dash does), and would take input written
with the frame for itself.

The bracket works only where the shell reads the whole frame before running
the command. That is true of `BashFrame` and `AshFrame` (the terminal case is
measured on bash and BusyBox ash by the existing transcript and portability
tests). It is false of `ZephyrFrame`, whose frame is four separately typed
lines: a running app would read `retval` and `END` as its input. `RawFrame`
refuses to frame at all.

The frame says so itself: a declared class attribute on `CommandFrame`,
beside `streams_output_live` and `single_client_console`:

```python
reads_frame_before_running: ClassVar[bool] = False
```

`BashFrame` sets it `True`. The session reads it on its active frame (the
frame can change with `enter_frame`) before anything is rendered. Where it
is `False` the step types the bare launch line and waits for the prompt
alone, as today, through the same shared body (so the same timeout and
cancellation handling). There is no BEGIN line on that branch, so two things
that the framed branch gates on BEGIN are stated for it: the output log
begins at the write (the banner is logged, as today), and the text a
timeout reports is the raw read. Default `False` is the safe one: a wrong
`True` feeds the frame's tail to the app.

A custom frame reaches parity by setting it. Setting it promises three
things, which the frame authoring page (docs/extend/extending-embedded.md)
states: the shell consumes all of `frame()`'s payload before the command
starts; the END record is printed by the shell after the command ends, never
typed input; `frame()` leaves the command's stdin as the session's input.
Registration refuses only a value that is not a `bool` (a new attribute,
so the refusal breaks nobody). It does not refuse a class that overrides
`frame()` under an inherited `True`: an existing registered `BashFrame`
subclass must keep working on upgrade. Instead one resolver,
`_launch_is_bracketed`, decides whether a launch is bracketed: `True` only
when the attribute is `True` and the class defining the effective `frame()`
does not come ahead, in the frame class's MRO, of the class that states the
attribute (`_defining_class` finds both). A `frame()` override ahead of the
stating class (a subclass re-spelling `frame`, or a mixin listed first)
resolves to `False` silently: the bare line is typed, as today. Restating
`True` on the overriding class, or on one ahead of it, opts in. The
named session reads the resolver once (`HostSession._brackets_launch`) at
`AppShell._enter` and passes the answer to the launch step, so the shell
and the launch never disagree. Stock frames resolve as stated: `BashFrame`
and `AshFrame` `True`; `ZephyrFrame` and `RawFrame` `False`.

### The error

```python
class AppShellLaunchError(OttoError, RuntimeError):
    launch: str
    retcode: int
    output: str
```

A sibling of `AppShellActiveError`. Not a `TimeoutError`: nothing timed out.
Message: `MySql: launch 'mysql --pager=cat' ended with status 127 before its
prompt: bash: mysql: command not found` (the message quotes the output's last
lines; `.output` carries all of it, terminal mapping undone).

`AppShellTimeoutError` is today outside `otto.host.app_shell.__all__` and
listed on the internals page, although `attach`'s docstring tells users it
is raised. Both errors go into `otto.host.app_shell.__all__` (no new
top-level `otto` export): the API snapshot and api/public.toml move, the
`AppShellTimeoutError` entry leaves docs/api/internals/host/app_shell.rst,
and docs/extend/sessions.md gains the paragraph on what a launch can raise.
The new class gets its entry and counts in the error catalogue
(src/otto/errors.py, tests/unit/test_error_base.py).

### Families

Every session whose active frame sets the attribute (ssh, telnet, console,
local and container sessions on bash or ash) gets the fast failure through
the one step. A Zephyr session, a raw landing and a custom frame that has
not set it keep waiting for the prompt alone; the sessions page says so. The
pipe spelling (`\eval '<launch>'`) runs on bash today (LocalHost). Sessions
without a terminal exist only for local and ssh, and the bed's ash guests
are telnet, so the pipe spelling on another shell is covered by a hostless
test against `sh` where the runner has one that is not bash, and is
otherwise not measured; the sessions page does not claim it.

## Compatibility

- A failed launch used to raise `AppShellTimeoutError` (after the full wait)
  and now raises `AppShellLaunchError`. A handler written as
  `except AppShellTimeoutError` or `except TimeoutError` around `attach` /
  `host.app_shell` to mean "the app is not there" no longer catches that
  case (`except OttoError` still does). The maintainer's ruling: this is a
  bug fix, not a breaking change; the commit is a plain `fix(host)` and the
  body says what a failed launch now raises.
- A launch timeout recovers the session before raising rather than on its
  next use: up to about six seconds later when the app survives the
  interrupt, and the interrupt and probes are typed into that app. The
  `attach` note and the comment in `_enter` that describe the deferred
  behaviour are rewritten.
- The bytes typed for a launch change on bash-family sessions. The command
  log and the dry-run line do not: they still show the bare launch. The
  output log no longer shows the shell's prompt text read before the app's
  banner.
- `cmd()` on an app that has exited used to raise `AppShellTimeoutError`
  after the full wait and now raises `AppShellExitedError` at once, on the
  frames that bracket a launch; status 0 included. This is the only way
  today to end an app through `cmd()`, so a handler written as
  `except AppShellTimeoutError` or `except TimeoutError` around a
  `cmd("exit")`-style call no longer catches it (`except OttoError` and
  `except RuntimeError` do). The exit after it types no `quit_cmd` and no
  interrupt. Treated like the launch error above: a bug fix, a plain
  `fix(host)` whose body says what such a `cmd()` now raises.
- The launch sees the BEGIN echo's status in `$?` (0) rather than the
  previous command's.
- Text left unread before the launch can no longer be taken for the app's
  prompt.

## Tests

- **Reproduce first, on a real shell, hostless**
  (tests/e2e/host/test_app_shell_e2e.py, beside
  `test_run_blocked_while_attached`): an AppShell whose launch is a command
  that does not exist, default timeout, expecting `AppShellLaunchError` with
  return code 127 and the shell's "not found" text, then two `run()`s on the
  same session with exact values (a stale record shows on the second). It
  fails today with `AppShellTimeoutError` after the full wait. A second
  hostless case: a successful caller-owned `attach`, then two exact
  `run()`s.
- **Bed** (one stock family, on a terminal session, which LocalHost is not):
  the failing launch; a successful caller-owned `attach` followed by two
  exact `run()`s. The assertion is on the error type, which only the END
  record can produce; the tests keep the default timeout, so a regression
  surfaces as `AppShellTimeoutError`, and nothing asserts wall-clock time.
- **Unit, on a fake with a real stream.** The fake shell
  (tests/_fixtures/dialect_shell.py) gains a pending launch frame (END only
  when the app exits) over one persistent, consuming stream, and the
  AppShell unit tests stop stubbing recovery: the session's own
  `_confirm_recovered` reads that stream. Cases:
  - the terminal transcript shape `PS1 + "> " + BEGIN ...`, split after
    `"> "`, with a `> ` prompt: no attach before BEGIN;
  - a prompt needing context across a line break (`r"\n> \Z"`), with the
    banner's newline and the prompt in separate reads and in one read;
  - a prompt with a numeric backreference;
  - the first prompt is consumed and a suffix arriving with it is kept for
    the first `cmd()`;
  - END before the prompt: lock released, `_needs_recovery` unset, error
    carries code and output (terminal mapping undone); status 0 likewise;
  - prompt and END both in what was read: ended;
  - each exit path that leaves a usable session, followed by two exact
    `run()`s: clean exit with END and the probe reply split and coalesced;
    broken exit; the app exiting on its own before `_exit`; a log callback
    that raises on a started launch's text and on the quit line (session
    flagged, then recovered or refused). Every outcome
    that leaves the session dead (a failed confirm, a launch timeout whose
    app survives the interrupt, a recovery that kills the shell) has its
    next `run()` refused;
  - the clean exit logs the quit line, announces it without writing under a
    dry run, and refuses on a dead session;
  - a quit write that raises (not a cancellation): the session is flagged
    before the lock is released, and the error surfaces;
  - the started path logs the banner's complete lines and the unfinished
    prompt line;
  - prompt and END in one chunk with an unanchored prompt: the read returns
    through the prompt, the launch started, and END stays for the exit;
  - cancellation during the launch write, during the launch read, and during
    `_exit`'s quit write and confirm: the session ends flagged or stopped,
    never alive and unflagged with an open bracket;
  - launch timeout: the shared stop ran, the session is confirmed or dead,
    the message carries what was read; the same on a frame without the
    attribute, plus the "cannot tell" sentence;
  - a lost transport raises its own error, not `AppShellLaunchError`;
  - dry run: the bare launch is announced and nothing is read as a result;
  - `_refuse_untypable` refuses a launch before typing and the lock is
    released;
  - the pipe spelling; the command log and output log carry no marker; the
    log mode is the session's;
  - a frame with the attribute unset, and `RawFrame`, type the bare line;
    a frame entered with `enter_frame` decides, not the session's first;
  - registration refuses a non-bool value and accepts every bool; an
    overridden `frame()` (subclass or mixin ahead of `BashFrame`) that
    inherits `True` resolves to unbracketed and types the bare line;
    restating `True` on it opts in; an inherited `True` with `frame()`
    untouched (`AshFrame`) stays bracketed; stock frames resolve Bash/Ash
    `True`, Zephyr/Raw `False`; the existing `frame_exec` refusal keeps its
    message.
- **Existing tests that change** (tests/unit/host/test_app_shell.py): the
  roughly twenty tests that script the launch as the first `expect` reply on
  a duck-typed session move to the new fake; the assertions pinning the bare
  `"mysql\n"` bytes and the bare prompt pattern change to the framed form;
  `test_launch_timeout_unlocks_and_marks_session_for_recovery` now asserts
  the stop ran. The plan lists each by name. tests/unit/host/test_dry_run.py
  keeps its bare-launch preview assertion unchanged.

## Docs

docs/extend/sessions.md (the AppShell recipe): what a launch and a `cmd()`
can raise and what each error carries; which sessions detect a failed
launch and an exited app; the foreground-launch scope. docs/extend/extending-embedded.md: the attribute,
its promises and the rule for which classes bracket a launch. The API pages pick the errors
up from their docstrings. sessions.md is a user page, so the pull request
runs the findability step.
