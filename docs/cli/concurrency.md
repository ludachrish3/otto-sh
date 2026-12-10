# Running without concurrency

*Reference.*

Make a run do one thing at a time with `--no-concurrency`, so its log reads
top to bottom and a failure is easy to place. To limit how many files one
transfer moves at once, see {ref}`concurrent-transfers`. To read a run that
has already finished one host at a time, without running it again, open its
`synchronous.log` ({ref}`synchronous-log`).

By default otto works on several hosts, files and ports at once wherever the
steps are independent. `--no-concurrency` takes those steps one after
another instead. A check that stops at the first decisive answer can then
leave later hosts untouched. With concurrency on, those hosts may already
have received the check.

```console
$ otto --lab my_lab --no-concurrency run deploy
```

It is a global option, so it goes before the subcommand
({doc}`global-options`).

## Three ways to set it

| Where | Spelling | Scope |
| ----- | -------- | ----- |
| The command line | `--concurrency` / `--no-concurrency` | This invocation |
| The environment | `OTTO_CONCURRENCY=0` (or `false`, `no`, `off`) | Every invocation in that environment |
| The user settings file | `concurrency = false` at the top of `~/.otto/settings.toml` | Every invocation of yours on this machine |

Concurrency is on unless one of them turns it off. When more than one is
given, the command line wins over the environment, and the environment over
the settings file. So `--concurrency` turns it back on for one run on a
machine whose settings file turns it off.

From Python, pass `concurrency=False` to `open_context`. A context opened
without it follows the environment and the settings file, as the command
line does.

## What it covers

Every place otto would otherwise do independent work at once:

- one call per host: `do_for_all_hosts`, `run_on_all_hosts`, product install
  and uninstall waves, install-state checks, the `otto link check` and `otto tunnel check` sweeps,
  tunnel setup and discovery, `--probe`, the monitor's poll of its hosts on
  each tick
- one transfer per file: `put` and `get`, the levels of a recursive
  transfer included
- one dial per port, when otto surveys a host's ports
- `otto.gather` and `Results.gather` in your own instructions and tests,
  which then await their arguments in the order given
  ({ref}`your-own-concurrent-code`)

Hosts are taken in lab order, files in the order you named them.

A few things always run alongside the work, with or without concurrency,
because the work depends on them: the reader of each open session, a
monitor's collection loop and dashboard, progress bars, and the messages
that keep a connection alive. Cleanup when a run ends also closes its hosts
together, so that the one teardown deadline (`OTTO_TEARDOWN_DEADLINE`) still
covers them all.

## File transfers

`otto host <HOST_ID> put` and `get` have no flag of their own for this. The
run's setting is the only one: put `--no-concurrency` before the command, as
for any other.

```console
$ otto --lab my_lab --no-concurrency host dut1 put a.bin b.bin /tmp
```

That moves the two files one at a time. With concurrency on, a transfer
moves up to its protocol's `max_concurrent_transfers` files at once
({ref}`concurrent-transfers`). In a run with concurrency off, several
transfers you start at once on one host take turns too.

## One call in Python

A call that takes `concurrency=` (`do_for_all_hosts`, `run_on_all_hosts`,
`put`, `get`) follows the run's setting when you leave it out. `True` or
`False` there wins for that call, whatever the run's setting is: a
`put(..., concurrency=True)` in a run with concurrency off still moves its
files together. The keyword was called `concurrent=` before; it now has the
setting's name.

(your-own-concurrent-code)=
## Your own concurrent code

The setting reaches code you write only when that code awaits through otto.
Write `otto.gather` where you would write `asyncio.gather`:

```python
import otto

first, second = await otto.gather(host.exec("a"), other.exec("b"))
```

It takes the same arguments and returns the results in the same order. With
concurrency on, the calls run together. With `--no-concurrency`, each one
finishes before the next starts. `concurrency=True` or `concurrency=False`
decides for that one call, whatever the run's setting is.
{meth}`Results.gather <otto.result.Results.gather>` behaves the same way and
combines the results into one ({ref}`results-gather`).

Pass the calls themselves (`host.exec("a")`), not tasks. A task made with
`asyncio.create_task` is already running by the time it is handed over, so
nothing can make it wait for its turn.

A plain `asyncio.gather` or `asyncio.create_task` in your code is not
affected by the setting: it always runs its work at once. Keep those for
work that has to run beside something else, such as a command with a timer
next to it.

## Timeouts

otto's time limits are per step: a command's timeout, a connection's dial
timeout, a transfer's own timers. Each means the same with or without
concurrency, and none is scaled. A run without concurrency takes longer in
total: up to the sum of its steps' times, where a concurrent run takes about
as long as its slowest host.

Two limits cover more than one step. Check them when a run without
concurrency is slow:

- A monitor's interval. Polling the hosts one after another can take longer
  than the interval; the next tick then starts as soon as the poll ends.
- The age at which `otto link check` and `otto tunnel check` remove a
  leftover of an earlier run (65 minutes). A check on a long path, run
  without concurrency, runs a few seconds longer per host. That stays well
  inside the bound.

## When to use it

Use it to read or debug a run: with one step at a time, the log on the
console and in `verbose.log` is in the order things happened on each host,
and a hang is the last line.

Do not use it to make a failing test pass. Taking steps one at a time can
hide a fault that only shows when two of them overlap, so a suite that
passes only without concurrency still has that fault.
