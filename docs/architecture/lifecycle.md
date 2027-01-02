# The command lifecycle

Almost every `otto` invocation walks the same path before a first-party
command takes over: compose the process, dispatch one command, prepare the
invocation, run it, tear it down deterministically. This page covers that
shared path; the pages below cover what each command does once it has
control.

The exception is the console script's own front door. `[project.scripts]`
points at `otto._shim:main`, not at `entry()`: a bare `otto --version` is
answered there, off `otto.version` alone, and never enters the path below.
It exists because otto's framework import graph cost thousands of path
syscalls, every one paid at module import — before `entry()` runs a line,
so nothing inside `entry()` could have avoided them — see
{doc}`startup-performance` for the measured budget. Every other
argv, including `python -m otto`, is handed straight to `entry()` unchanged.

```{graphviz}
digraph lifecycle {
    rankdir=TB;
    node [shape=box];

    shim [label="otto._shim:main — console script\n--version answered here, CLI never imported", style=dashed];
    entry [label="entry() — the composition root"];
    completion [label="completion / root help fast path\ncache hit → zero user code", style=dashed];
    discovery [label="bootstrap phase 1: discovery\nOTTO_* env + settings.toml\n(no user code runs)"];
    registration [label="bootstrap phase 2: registration\ninit modules\n(per-file failures contained)"];
    pytest_session [label="pytest session\n(otto test, completion's bounded collection)\nthe only place test files load", style=dashed];
    dispatch [label="dispatch\nresolve only the target command;\nevery other command stays a help stub"];
    preamble [label="invoke preamble\nload + merge labs → OttoContext →\noutput dir + log sinks → reservation gate\n(lab_free commands skip lab and gate)"];
    body [label="command body\n(command-specific — pages below)"];
    teardown [label="teardown\neach loop's last cleanup boundary closes its hosts;\nexit code derived from the Result"];

    shim -> entry [label=" every argv but a bare --version"];
    entry -> completion [label=" completion request"];
    entry -> discovery;
    discovery -> registration;
    registration -> dispatch;
    dispatch -> preamble;
    dispatch -> pytest_session [style=dashed];
    preamble -> body;
    body -> teardown;
}
```

The teardown node's "exit code derived from the Result" is newer than the
rest of that picture: a command's return value became the process exit code
only once the leaf-invoke wrapper took over rendering. The seam is
`render_leaf_value` in `otto/cli/invoke.py`, which runs on the value the
lifecycle bridge awaited. A returned `Result` supplies its own `exit_code`.
`None` — what every side-effect-only first-party leaf returns — renders
**nothing** and exits `0`, unless the leaf installed a `RenderPolicy` with a
`none_message`; a `bool` prints and exits `0`/`1` for `True`/`False`, and any
other value prints as-is and exits `0` ({ref}`cli-return-values`).

The front door looks like this — and every terminal block in these docs is
**captured from the real CLI at build time** (a scaffolded demo project, real
`--help` output, real completion candidates), so what you see here is what
the current code does:

```{raw} html
:file: ../_static/generated/termynal/help-otto.html
```

## Bootstrap: two phases, contained failures

{func}`otto.bootstrap.bootstrap` replaces what used to be import-time side
effects with an explicit composition root:

- **Phase 1 — discovery.** Parse `OTTOPATH`, the `OTTO_*` environment variables and every
  project's `.otto/settings.toml` into an `OttoEnvSettings` plus a list of
  `Project` objects. *No user code runs.* Environment-level failures raise —
  nothing can degrade gracefully if `OTTOPATH` itself is broken — but a
  single project's malformed settings file is framed and skipped.
- **Phase 2 — registration.** Add each project's `libs` to `sys.path` and import
  its `init` modules. Every user-module exec is wrapped: one broken file
  becomes a framed {class}`~otto.bootstrap.BootstrapError` in the returned
  {class}`~otto.bootstrap.BootstrapResult` instead of a traceback that bricks
  the process. The CLI prints one warning line per contained error; actually
  *dispatching* into broken code fails loud.

`bootstrap()` is idempotent: the CLI entry point calls it before argv parsing,
{func}`~otto.context.open_context` reaches it only through `declared.compose()`
and the initiator the root installed, and repeated calls return the same result.

Lab loading is deliberately **not** part of bootstrap. `otto --help`,
`--list-*` flags, and shell completion never open `lab.json`, and a missing
or malformed lab file only matters once a command that needs the lab runs.

### Test files load only inside pytest

Test files are not part of bootstrap, and no otto code imports one outside a
pytest session: `otto test`'s collection and run, and the bounded background
collection that seeds and refreshes test-name completion
({doc}`subsystems/completion-cache`).
`--list-tests`, `--list-markers` and `otto -n test` take the run's own
collection path with `--collect-only`. The result is that `otto host … exec` never imports pytest, and a
broken test file cannot block a command that has nothing to do with tests.

A broken test file still fails loudly where it matters, and only there. When
`otto test`'s session reaches a file that fails to collect, it logs an error
naming it and still runs the tests that were asked for; the run exits 1, as
pytest does ({doc}`../cli/test/selection`). Init modules stay in phase 2, and a broken
one still gates every dispatch as described above, because init modules are
where extensions register and every command depends on them.

A test file may register nothing. An instruction, an options class, a
backend or a CLI command registered from a test file would exist for
`otto test` and be missing everywhere else, so while test files load, any
registration from outside the `otto` package is refused with
{class}`~otto.registry.RegistrationRefused`, whose message says to register
it from an init module instead. How the refusal works, including why otto's
own modules may still register when a test file imports them, is in
{doc}`subsystems/registries`.

pytest collects each directory a project lists under `tests` the way it always
does, recursing into subdirectories and loading their conftests; otto adds no
rule of its own about depth.

## The preamble, and who opts out

For CLI commands, the invoke preamble (`otto/cli/invoke.py`) runs just before
the leaf callback: load and merge labs (`--lab` may repeat), build and
install the {class}`~otto.context.OttoContext`, create the per-command output
directory and wire the log sinks ({doc}`utilities/logging`), and run the
reservation gate. Each first-party command declares what it needs on its
{class}`~otto.cli.registry.CommandSpec` ({doc}`subsystems/registries`):

| Command | Needs a lab | Output dir | Reservation gate |
| --- | --- | --- | --- |
| {doc}`run <subsystems/execution>` | yes | yes | yes |
| {doc}`test <subsystems/execution>` | yes | yes | yes |
| {doc}`host <subsystems/hosts>` | yes | yes | yes |
| {doc}`monitor <subsystems/monitoring>` | no (`lab_free`) — `--live` loads the lab itself; reviewing a saved source doesn't | yes | self-gated per branch: `--live` collection gates, reviewing a saved source doesn't |
| {doc}`docker <subsystems/docker-hosts>` | yes | yes | yes, except `use-cases` (it reads configuration); see {doc}`../cli/reservation/index` |
| {doc}`cov <subsystems/coverage/index>` | yes | no — reads existing run dirs | `get` and `clean` yes; `report` and the offline groups no; see {doc}`../cli/reservation/index` |
| {doc}`reservation <subsystems/reservations>` | no (`lab_free`) — `check` loads lab data itself | no | no — it *is* the gate, made inspectable |
| {doc}`schema <subsystems/data-boundary>` | no (`lab_free`) | no | no |
| {doc}`init <subsystems/bootstrap>` | no (`lab_free`) | no | no |

`--lab` itself tab-completes — the lab names come from the `labs` tables the
`lab.json` files declare, read data-only (no host construction, no user code),
and the option is `+`-separated so each segment completes in turn:

```{raw} html
:file: ../_static/generated/termynal/complete-lab-names.html
```

## Dry runs: one seam, no fabrication

The user-facing contract is on {doc}`../cli/dry-run`: a dry run never runs a
command on any device. It is stated that plainly because of what the
alternative looks like. When logic branches on a fact about a device there are
exactly three things a dry run can do: **fabricate the fact**, **decline
loudly**, or **never run the logic**. "Continue gracefully" is not a fourth
option — it is the first one wearing a kinder name. otto used to take it, and a
dry run would report every link clean, print the body of a file it had not
written, and accuse a host it had never contacted of missing `socat`. The
design below is the consequence of removing that option; the result type that
carries a declined command is {class}`~otto.result.NotRunResult`
({doc}`utilities/results`).

**The default stop lives in dispatch, not in each command.** Under `-n` the
dispatch layer validates, prints what would run, and exits before the command
body runs, so a command author who does nothing at all gets a correct dry run
and cannot get it wrong. The alternative, where every author has to keep dry
runs in mind while writing run-parse-branch logic, produces a feature that is
subtly broken in a different way in each command, and a consistently broken
complex feature is worse than a reliable simple one. For `otto -n test` the
options build and validate, pytest collects what the names select
(`--collect-only`, the run's own collection), and no test runs: tests not
running *is* the feature, not a missing preview.

**The stop applies to `lab_free` commands too, with no carve-out.**
`lab_free` means "this command drives its own lifecycle", not "this command
touches no device": `otto monitor --live` is registered lab-free and collects
metrics from every host in the lab, so a carve-out letting lab-free commands
run their bodies under `-n` would exempt precisely the command that can still
reach a device while the user believed nothing would. One rule with no
exceptions is also the only version a third-party author can hold in their
head. A command that genuinely should run under `-n` opts in instead, with
`dry_run_preview=True` ({doc}`../extend/dry-run-contract`).

**`--probe` permits a connection, never a command.** A connection attempt
produces no command result, so it feeds no `if result.is_ok:` and no parser —
the fabrication hazard is untouched. The probe opens *and authenticates*
because it answers "would this run's connect phase succeed?": anything
narrower — a bare TCP connect, or the terminal channel alone — would report a
reachability the real run is not going to get, and calling a host that refuses
the login `reachable` would be the contract's own defect in a smaller font.
Authenticating puts telnet and FTP credentials on the wire, which is why the
flag is opt-in rather than part of `--dry-run`, and it requires `--dry-run`
because dialing is only safe when no command can follow it. `not probed` is a
state of its own because "we could not ask" and "we asked and it said no" are
different facts, and only one of them is about the host.

**A declined result cannot pass for a measurement.** A declined command
carries `Status.NotRun` rather than reusing `Status.Skipped`, because
`Skipped.is_ok` is `True` and must stay that way for genuine skips — a skipped
test step, a folded transfer. Reading a declined result's `.output` or `.parsed` raises, so
the always-wrong case, parsing a non-measurement as data, breaks at the line
that made the mistake. A verb whose return type has nowhere to put "I did not
look" raises rather than fabricate: a `bool` has only `True` and `False`, and
both are lies — `exists` returning `False` reports absent a path that may well
be there, `ls` or `glob` returning `[]` is a fabricated empty directory or
"nothing matched" (the shape a log collector reads as "this host has no
logs"), `toolchain_tools_absent` returning `True` would report clean a host
nobody looked at, and `expect` returning `""` is a fabricated prompt.

**Suppress the payload, never the announcement.** A dry run with no output is
a bug: a preview with no product is useless, and one with an invented product
is dangerous. The announcement is printed from the renderer as well as the
library layer so that a console product is guaranteed even for a host whose
standing log mode is quiet. A verb opts into `dry_run_preview` only when it
has a real plan to show. `otto host exec` does not opt in — running its body
would widen the surface for no gain — and neither does `ls`, because a
directory listing is precisely what a dry run cannot honestly produce.

## Interrupts: two stages, one exit code

Ctrl-C is decided in one place. Every command body reaches the event loop
through {func}`otto.lifecycle.run_command`, and the first SIGINT, SIGTERM or
SIGHUP it sees is **graceful**: the body task is cancelled, a status line goes to
stderr, and releasing the command's cleanup boundary closes remote sessions
properly. The
teardown deadline (`OTTO_TEARDOWN_DEADLINE`, 10 seconds by default) starts
counting at that *first signal*, so it is one budget shared by the body's
cancellation unwind and the sweep that follows it — not an allowance granted
to the sweep alone. A body that is slow to unwind spends the sweep's time.
A further SIGINT or SIGTERM, or that deadline expiring,
**abandons** it: whatever teardown was still awaiting is dropped, the
registered force-exit hooks run once the loop has closed, and the process
raises `SystemExit(128 + signum)` — 130 for SIGINT, 143 for SIGTERM, 129 for SIGHUP (one
forced exit, at the end of this section, leaves with that status without
raising). Both
stages land on the same exit code; only how much cleanup happened differs, so
a supervisor reads the interrupt identically either way.

SIGHUP, the terminal closed, differs in three points. It is taken only while it
has its default effect, so `nohup otto` runs on and an embedding program's own
handler stays. It begins a stop but never forces one: closing one terminal can
send it twice, from the shell and from the kernel. And from then on stdout and
stderr write to `/dev/null` where they were the terminal, so that no print
fails in the cleanup. What can be left running on a host, and when, is listed
in {ref}`when-otto-is-stopped`.

The exit status is decided once, after the loop has closed. An error of the
body keeps its precedence over a signal, with two exceptions that are logged
and give way to it: an error that only says how the run ended (a monitor run
whose collection died), and the `EIO` of a print on a terminal that is gone.

A body that ends on its own terms and then cleans up (a timed
`otto monitor --duration` run that ran out) bounds that cleanup the same way
by calling {func}`otto.lifecycle.arm_stop_deadline`: the teardown deadline
starts then, with no signal recorded and the body left running. If it expires,
the run is abandoned exactly as above, the force-exit hooks run, and the
process exits with status 1. A signal during that cleanup is still the exit
cause, 129, 130 or 143, within the deadline already counting. Outside
`run_command` the call does nothing.

A command that another task still runs when the body ends is stopped as well,
however the body ended: with an error, by a signal, or normally. Closing a host
does not stop its commands, so this comes first, at the end of a command's loop
and of a test runner's loop alike, and the closes get what is left of the one
deadline. No task is cancelled for it: each command gets the stop a timeout
gives it (on the local host its whole shell is ended instead), waits for the
closes, and then fails like one whose connection was lost; the loop cancels its
task right after. A command about to start waits for
the closes too, and fails the same way.

While another task is still inside its own `open_context`, the end of a
command's loop closes no host, so it stops nothing either. The loop then cancels
that task while its host is still open: its command is stopped as by any
cancellation, and leaving the context closes the host. No signal handler is
installed by then, so a `SIGTERM` or `SIGHUP` in that moment ends otto at once.

Not covered by the stop: a raw
`send()`, a line typed to an application on the host, and the commands of a
rollback in another task (anything under {func}`otto.lifecycle.compensate`,
below, and any task it started and left behind), which are neither stopped nor
waited for.

Abandoning drops every host on the command's loop at once, with no I/O
(`otto.invocation.Boundary.force`): each host's transports are aborted rather
than drained or logged out of, and a local host's shells have their process
groups killed, so nothing outlives otto. A warning names the hosts it dropped.
A body's own `await host.close()` that runs after the force then returns at
once. New host work on that loop — a command in a `finally`, a fresh dial —
raises {class}`~otto.host.loop_owner.HostLoopForcedError` before any I/O, and
the run reports it on stderr in one line
(`otto: cleanup abandoned — host work after the forced interrupt refused`)
rather than a shutdown traceback. Only that loop refuses: the same host
object reconnects on another loop.

A cleanup that runs *because* its body was interrupted (an `as_user` undo,
`composed()`'s compose down and `deployed()`'s teardown, a compose or deploy
rollback, a link impair or tunnel add rollback, the tunnel check teardown, a
coverage scan's cleanup, a survey login's close, an nc listener reap, the
stop of an interrupted `exec`) runs under {func}`otto.lifecycle.compensate`
with that interrupt held: a further cancellation of the task does not tear it
(a second Ctrl-C still forces the exit, as above), a failure of the cleanup is
logged and never replaces the interrupt, and the cleanup is abandoned once the
teardown deadline (the 10 seconds, `OTTO_TEARDOWN_DEADLINE`, above) has passed
since it started, whether or not a further SIGINT or SIGTERM comes. An abandoned cleanup
is simply not finished: a `docker compose down` that is abandoned leaves the
stack up, and an `as_user` undo that is abandoned leaves the session as the
switched user. A cleanup made of several steps starts no step once the
deadline has passed: a coverage scan's cleanup names what it did not remove,
which carries its expiry label for the next sweep, and a rollback of several
stacks does not reach the later ones. A cleanup with a tighter bound of its
own (the nc reap's 5 seconds) keeps it.

Registration is the whole opt-in. A leaf never mentions `otto.lifecycle`: the
invoke wrapper detects the coroutine a plain `async def` leaf returned and
bridges it through `run_command()`, so a third-party command gets a cleanup
boundary, the two-stage policy, and the bounded teardown for free — the same
policy the first-party commands run under
([The command lifecycle comes free](../extend/extending-cli-reference.md#the-command-lifecycle-comes-free)).

A phase that owns its *own* event loop cannot be wrapped that way, and
{func}`otto.lifecycle.sync_phase` is its sibling: the same two stages, but
delivered by a real signal handler that raises `KeyboardInterrupt` into the
phase and a watchdog thread that force-exits `128 + signum` if the phase
does not finish inside the deadline. The watchdog is **armed by the first
signal, not by phase entry** — its pre-arm read blocks with no timeout — so
this is not a wall-clock cap on the phase. An uninterrupted `otto test` runs
as long as its tests take; the deadline only bounds how long an
*interrupted* one may keep unwinding. It has exactly one caller — the
in-process pytest session behind `otto test` (`otto/suite/run.py`), where
stage one is pytest's own fixture unwind, which releases the tests' host
connections. That *composes* the primitive rather than escaping it: the exit
contract is identical, only the graceful path belongs to pytest instead of
to the command's cleanup boundary.

Commands nested inside a phase **defer to it**. `run_command()` installs its
handlers with `add_signal_handler`, and asyncio restores
`default_int_handler`/`SIG_DFL` when it removes them — never the handler it
displaced — so an installing nested command would hand the enclosing phase's
signals to asyncio's defaults on its way out and delete both of its stages.
Since a pytest session inside `otto test` reaches `run_command()` from any
test that touches a host, that is the ordinary case, not a corner. So a
command that finds a phase in force leaves the dispositions alone and lets
the phase's own handler deliver the interrupt: a `KeyboardInterrupt` raised
into a live nested command unwinds its loop — which cancels the body exactly
as the loop callback would have — and surfaces in the phase's teardown.

The deadline runs from the arming signal and cannot be pushed out. Foreign
signals ride the same wakeup fd while a phase owns it, so the watchdog counts
them as deliveries it must ignore (a resized terminal must not force-exit a
command) without letting them re-time the bound — otherwise anything periodic,
that recurs — a held-down terminal resize, a test run re-arming SIGALRM once
per retried attempt — would postpone an interrupted phase's only guarantee of
termination for as long as it kept arriving.

A nested command has no separate teardown budget of its own: deferring means
its loop callback never arms one, and the phase's deadline bounds the whole
interrupted unwind, sweep included.

`async def` is necessary but not sufficient. The async handler is installed
with `loop.add_signal_handler`, which makes it a loop callback — so a body
that blocks the loop (a bare `subprocess.run`, a `time.sleep`) is exactly as
uninterruptible as a synchronous one, and neither stage can fire until it
returns. Local blocking work belongs in {func}`asyncio.to_thread`.

A prompt is the one exception, because a thread blocked in `input()` can be
neither cancelled nor joined, and the default executor is joined when the
loop shuts down: an interrupted prompt there would hold the exit until someone
pressed Enter. So `typer.prompt`/`typer.confirm` in an async command is
awaited through {func}`otto.lifecycle.interruptible_prompt`:

```python
name = await interruptible_prompt(typer.prompt, "Product name", default=root.name)
```

It runs the prompt on a daemon thread with the terminal handed over
({func}`~otto.logger.management.direct_terminal`), and the command awaits the
answer. The loop stays free, so a Ctrl-C is the run's ordinary interrupt: the
body is cancelled at that await, and the two stages and the exit code are
exactly the ones above. The signal travels on the loop's own wakeup fd, so a
press is never lost, even one that lands before the read has started. A Ctrl-C
at `otto init`'s questions therefore ends the command before anything is
written (#1003). Nothing joins the abandoned thread; the process exits around
it.

That exit is why the thread does not read through `input()` itself. On a
console, `input()` reads with C stdio, holding the C `stdin` lock while it
waits, and C `exit()` takes every stdio lock to flush, so an abandoned prompt
would hang the exit after Python's own cleanup had finished. For the prompt's
duration, the thread points click's visible-prompt reader at `input()`'s own
non-console branch, a line read from `sys.stdin`. The thread sets that reader
and puts it back itself: click looks the reader up only when it reads, after
echoing the question. `tests/unit/test_no_prompt_blocks_an_async_command.py`
fails on a prompt called directly inside an `async def`.

Two limits follow from the abandoned thread. Only one prompt runs at a time:
a prompt the command gave up on is still the terminal's reader until its
thread returns or parks, so a second call meanwhile raises `RuntimeError`. A hidden
prompt (`hide_input=True`) is refused with `ValueError`, because
{func}`getpass.getpass` restores echo in a `finally` that an abandoned thread
never reaches, and an interrupt would leave the terminal silent.

An interrupted prompt finishes writing before the command goes on, and then it
never writes again. If the interpreter shuts down while a daemon thread is
inside a stdout or stderr write, that thread never gets the GIL back and keeps
the stream's lock. Shutdown's own flush of that stream then aborts the process
(`Fatal Python error: _enter_buffered_busy`, exit -6) instead of exiting
128 + signum (#1026). A thread blocked in its read holds only stdin's lock,
which shutdown never takes.

So the reader marks the thread *quiet* while it reads. A cancelled wait
abandons the prompt and awaits quiet on the loop, so a second press or the
teardown deadline still forces the run as usual, with no timer of its own. An
abandoned thread's next turn to write retires it instead: it gives the reader
and the one-prompt lock back and parks for good. That turn comes when a line
arrives after the command gave up, or when click would re-ask the question. A
prompt that does not read through the swapped reader is quiet from the start:
its writes cannot be seen, so the cancel does not wait for them.

A *forced* run (a second press, or the teardown deadline) stops waiting for
quiet, because it abandons cleanup by design. If the prompt's thread is still
not quiet then, the command does not leave through the interpreter's shutdown:
that would flush the stream the thread is writing to, and wait on its lock for
good when the write is stuck (a full pipe, a paused terminal) or abort on it
when it is only slow (#1048). It runs the force-exit hooks, flushes the log
listener for a bounded time and exits with 128 + signum directly, which is the
exit a forced synchronous phase already takes. `atexit` handlers do not run on
that path. A forced run whose prompt thread is quiet, or that has no prompt,
raises `SystemExit` as described above. A prompt that does not read through
the swapped reader counts as quiet here too, as it does for the cancel: what
it writes cannot be seen.

## OttoContext: the per-invocation runtime

{class}`~otto.context.OttoContext` holds exactly what one invocation needs:
the active `lab`, the run's `policy` (a {class}`~otto.context.RunPolicy`:
dry run, command-output logging, the invocation's output directory, the
product variant and the teardown deadline), and the options bound for the
dispatched verb (read with {meth}`~otto.context.OttoContext.options`). Its
`dry_run`, `log_command_output` and `output_dir` read the policy and are
read-only; change them on `ctx.policy`.
It holds no hosts' connections: those belong to event loops (below). Its
methods are the canonical host accessors:

- {meth}`~otto.context.OttoContext.get_host` — look up one host by id and
  apply per-call option overrides.
- {meth}`~otto.context.OttoContext.all_hosts` — iterate the fleet, narrowed
  by a `filter=` function or a `pattern=` id regex
  ({doc}`/setup/selecting-hosts`). The
  built-in `local` host and Docker container hosts are excluded unless opted
  in (`include_local=True` / `include_containers=True`): deploy, monitor, and
  coverage sweeps must never silently operate on the runner itself. A walk
  scoped to one project (its `ProjectActions` view) also yields the
  containers that project owns a product or dev tool on
  ({ref}`a project's own containers <fleet-owned-containers>`).
- {meth}`~otto.context.OttoContext.do_for_all_hosts` /
  {meth}`~otto.context.OttoContext.run_on_all_hosts` — fan a call out across
  the fleet (concurrently by default) with per-host error isolation: the
  returned dict maps host id to either the result or the exception that host
  raised, so one dead host cannot abort the sweep.

The context is installed in a
{class}`~contextvars.ContextVar` via `set_context()` and read back with
{func}`~otto.context.get_context` (raising) or
{func}`~otto.context.try_get_context` (returning `None`). That variable is the
active-run slot ({class}`~otto.invocation.ActiveRun`) in the `otto.invocation`
leaf, beside the run's policy and peer-host resolver, so a
module below the run layer (the reservation gate) reads the run without
importing `otto.context`; the host layer never reads it. The context-variable
is *plumbing*, not a global: explicit `ctx` passing is first-class, and the
zero-argument convenience accessors
({func}`~otto.fleet.all_hosts`, `get_host`,
`run_on_all_hosts`, …) simply delegate to the active context's
method of the same name. Anything that wants its dependency visible takes a
`ctx` parameter — CLI commands can declare `ctx: OttoContext` and have it
injected.

For a CLI invocation the lab load (`ensure_lab_context`, shared by the preamble and
the lab-free verbs that load a lab, such as `otto lab show`) installs the context, and the root
callback the run's policy (`--field`/`--debug`, `--dry-run` and the teardown
deadline from `OTTO_TEARDOWN_DEADLINE`), which the context then carries; each
registers its reset with Click's `call_on_close` on the invocation's root
context. Click closes that context once, when the invocation
ends, whether it returns, exits or raises, and the same way for the console script,
`app()` and a `CliRunner`. It runs the resets last-in first-out, so the context is
reset before the policy and nothing an invocation installed outlives it: read the
context inside the command, never after `app()` returns.

## Loop registries: deterministic teardown, no `__del__`

Hosts hold real resources — SSH connections, telnet consoles, docker exec
channels. otto deliberately has **no** `__del__`-based cleanup: garbage
collection is non-deterministic, and relying on it caused resource churn.
Instead a host registers with the registry of the event loop that connects
it ({class}`~otto.invocation.HostRegistration`), and registers again, in
place of its earlier record, each time it reconnects or rebuilds its
connections. It does so whether or not a context is installed, because a
connection belongs to the loop that opened it and only that loop can close
it gracefully. A host used from a
different loop that is still running fails fast with
{class}`~otto.host.loop_owner.HostLoopError` instead of hanging; one whose
owning loop has already closed drops its dead connection and reconnects.

When a loop's hosts close is decided by **cleanup boundaries**
({func}`~otto.invocation.acquire_boundary`), a count held on the loop:

- **Who holds one.** `run_command` holds one on the command's loop for the
  body, `open_context` holds one on the running loop for its block, and under
  `otto test` each pytest-asyncio runner holds one on its loop for the
  runner's whole scope.
- **The last release sweeps.** Only the release that brings the count to
  zero closes the loop's hosts, while the loop still runs, logging
  `closed 2 hosts at end of TestRouter's loop: dut1, dut2` at debug level. So
  a nested `open_context`'s exit closes nothing while the outer one holds
  the loop, and a host connected under `run_command` with no context still
  closes when the command ends.
- **The sweep drains.** Hosts close in dependency order (a docker exec
  channel before its parent's connection), bounded by the teardown deadline.
  While a loop drains, an `open_context` entering on it waits for the drain
  to end, then reconnects whatever the drain closed on its next use; a close
  that tries to enter one raises instead of waiting on itself. A host still
  open when the deadline expires, or when a second interrupt cuts the drain
  short, is abandoned before anyone else is let in: its connections are
  dropped with no I/O, so a close still running can no longer touch them,
  and it reconnects on its next use — except on a loop whose run was forced,
  where its next use is refused
  ([Interrupts](#interrupts-two-stages-one-exit-code)).
- **Runner shutdown.** Just before pytest-asyncio closes a runner's loop,
  otto shuts that loop's registry down: every host on it closes whatever the
  count, and the loop refuses new boundaries. So under `otto test` an
  `open_context` inside a test leaves its hosts open until its runner's loop
  shuts down ({doc}`../setup/host-scopes`).
- **An interrupted test unwinds first.** The first interrupt stops the loop
  under the test and leaves the test's task pending; pytest then finalizes
  its fixtures, this shutdown among them, and only the runner's close would
  cancel that task. So `OttoPlugin` cancels every task the test's call
  started on its loop, and runs them to their end under the teardown
  deadline, before the interrupt goes on
  ({func}`~otto.suite.loops.unwound_on_interrupt`). A `deployed()` or
  `composed()` the test holds tears its stack down in that unwind, on hosts
  still open; were the hosts closed first, its teardown would read their
  dead sessions as answers.

A script that drives a loop itself, with none of these around it, holds no
boundary; it closes its hosts with {meth}`~otto.context.OttoContext.sweep_loop`
or `close()`. After `otto test`'s pytest session returns, anything a closed
loop left behind is abandoned as a backstop
({func}`~otto.invocation.abandon_closed_loops`).

That yields three equally valid usage modes, mirroring file descriptors:

```python
# 1. tight, early scoping
async with ctx.get_host("router1") as h:
    await h.run("uptime")

# 2. no ceremony — the command's cleanup boundary closes it at command end
h = ctx.get_host("router1")
await h.run("uptime")

# 3. explicit manual control
await h.close()
```

`close()` is idempotent, so an early per-host close and the boundary's sweep
never collide.

## Library use: `open_context()`

Scripts and notebooks get the same lifecycle without the CLI:

```python
import otto

async with otto.open_context(lab="my_lab") as ctx:
    result = await ctx.run_on_all_hosts("uname -a")
```

{func}`~otto.context.open_context` prepares the run `otto --lab` would, through
the same {doc}`otto.session <../api/session>` functions in the CLI preamble's
order:

1. `bootstrap()` (lazily, idempotently);
2. validate the project switches, and refuse if an active project failed to load;
3. build the lab, or take a `Lab` object as given;
4. build the reservation gate, install the context, then run the dependency
   preflight and the gate;
5. yield, and on exit release its cleanup boundary (the last release closes
   the loop's hosts) and restore the outer context.

See [Bring-your-own-CLI](../extend/python-library.md#bring-your-own-cli-lower-level-primitives)
in the library guide for each step and what it raises. The reservation gate
applies as it does on the CLI; `skip_reservation_check=True` is the `-R`
break-glass.
